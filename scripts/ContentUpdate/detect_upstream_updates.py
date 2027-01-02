#!/usr/bin/env python3
"""Pluggable upstream full-set update detector for Miror Content Builder CI.

Implements the **Full-Set Readiness Policy** (no partial spoiler-trickle pack churn):
  - ``ScryfallAdapter`` (``mtg``):
      * Polls ``https://api.scryfall.com/sets`` (``digital == false``, ``card_count > 0``).
      * Only marks a new expansion/supplemental set ready when complete:
        released and at target size (bulk data permits >=90% after 14 days),
        with 100% image coverage across playable cards (excluding recorded
        ``catalog_only_card_ids`` like ``astx``/``amh2`` and non-EN-only sets).
      * Open-ended year-long promo/token sets without ``printed_size`` coalesce until
        >=8 new cards AND >=14 days since last publish (or piggyback on a ready full set), and
        only pull cards with ``released_at <= today`` and available images.
  - ``TcgdexAdapter`` (``pokemon``):
      * Polls ``https://api.tcgdex.net/v2/en/sets`` + set details.
      * Excludes Pocket sets dynamically (``serie.id == "tcgp"`` or ``POCKET_SETS``).
      * Evaluates ``subsumed_sets`` (e.g. ``rc``->``g1``, ``exu``->``ex10``,
        ``cel25cc``->``cel25c``) against their parent sets.
      * **Never auto-mints hyphenated local set IDs**: unknown irregular/hyphenated
        remote set IDs are routed to ``amber_reasons`` for human review.
      * Checks full-set scannable readiness across TCGdex + Scrydex fallback
        (official count when available, with images for all listed cards).
      * Coalesces open-ended promo trickles (``svp``, ``mep``) + ``pending_backlog.json``
        retries until >=8 cards and >=14 days since publication (or alongside a full set).

Supports ``--offline-fixtures`` and mock transport injection for deterministic tests.
"""

from __future__ import annotations

import abc
import argparse
import collections
import datetime as dt
import email.utils
import gzip
import http.client
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pull_mtg_scryfall as mtg_puller  # noqa: E402
import pull_tcgdex_set as tcgdex_puller  # noqa: E402

DEFAULT_REGISTRY_PATH = SCRIPT_DIR / "data" / "pack_identity_registry.json"
DEFAULT_COALESCE_DAYS = 14
VOLUME_THRESHOLD = 50
VOLUME_REASON = "volume_50_after_72h"
VOLUME_COOLDOWN = dt.timedelta(hours=72)
DEFAULT_BASELINE_HORIZON = "2026-10-01"
DEFAULT_MIN_FULL_SET_CARDS = 15
DEFAULT_MIN_PROMO_BATCH_CARDS = 8
USER_AGENT = "MirorContentBuilder/1.0 (+https://miror.dog; https://github.com/MilkSR/Miror)"
SCRYFALL_ACCEPT_HEADER = "application/json;q=0.9,*/*;q=0.8"
SCRYFALL_SEARCH_PATHS = ("/cards/search", "/cards/named", "/cards/random", "/cards/collection")
SCRYFALL_MANIFEST_PATH = "/cards/manifest"
SCRYFALL_MIN_DELAY_SEC = 0.125
SCRYFALL_SEARCH_DELAY_SEC = 0.55
SCRYFALL_MANIFEST_DELAY_SEC = 6.2
SCRYFALL_429_COOLDOWN_SEC = 31.0

POCKET_SETS = frozenset({
    "a1", "a1a", "a2", "a2a", "a2b", "a3", "a3a", "a3b",
    "a4", "a4a", "a4b", "b1", "b1a", "b2", "b2a", "b2b",
    "p-a", "p-b",
})
POKEMON_OPEN_ENDED_PROMO_SETS = frozenset({"svp", "mep", "swshp", "smp", "xyp", "bwp", "dpp", "hsp", "np", "basep"})
MTG_OPEN_ENDED_SET_TYPES = frozenset({"promo", "token", "memorabilia"})
MTG_OPEN_ENDED_SETS = frozenset({"sld", "slp", "plst", "plist", "pmei", "psld"})
DEFAULT_CATALOG_ONLY_SETS = frozenset({"astx", "amh2"})

_IMAGE_PROBE_ALLOWED_HOSTS = frozenset({"assets.tcgdex.net", "images.scrydex.com"})
_IMAGE_PROBE_CACHE: dict[str, bool] = {}
_IMAGE_PROBE_LOCK = threading.Lock()

_IRREGULAR_SET_ID_RE = re.compile(r"-")
_CANONICAL_POKEMON_SET_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:\.[0-9]+)?$")
_ALLOWED_DETECTOR_HOSTS = frozenset({
    "api.scryfall.com",
    "data.scryfall.io",
    "api.tcgdex.net",
    "assets.tcgdex.net",
    "images.scrydex.com",
})


class DetectorError(RuntimeError):
    """Fail-closed upstream update detection error."""


class DetectorHttpError(DetectorError):
    """HTTP error carrying the status code and failing URL."""

    def __init__(self, status: int, url: str, message: str | None = None) -> None:
        self.status = int(status)
        self.url = str(url)
        super().__init__(message or f"HTTP {self.status} for {self.url}")


_SCRYFALL_RATE_LOCK = threading.Lock()
_LAST_SCRYFALL_CALL = 0.0


def parse_iso_date(value: Any) -> dt.date | None:
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("/", "-")
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _validate_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        raise DetectorError(f"Refusing non-HTTPS URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_DETECTOR_HOSTS:
        raise DetectorError(f"Refusing disallowed host {host!r}: {url!r}")
    return url


def _validate_image_probe_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        raise DetectorError(f"Refusing non-HTTPS image probe URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in _IMAGE_PROBE_ALLOWED_HOSTS:
        raise DetectorError(f"Refusing disallowed image probe host {host!r}: {url!r}")
    return url


class _DetectorRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _ImageProbeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_image_probe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_DETECTOR_OPENER = urllib.request.build_opener(_DetectorRedirectHandler())
_IMAGE_PROBE_OPENER = urllib.request.build_opener(_ImageProbeRedirectHandler())


def parse_retry_after(
    value: Any,
    *,
    min_floor: float = 1.0,
    max_ceiling: float = 900.0,
) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        seconds = (when - dt.datetime.now(dt.timezone.utc)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(min_floor, min(max_ceiling, seconds))


def scryfall_min_interval(url: str) -> float:
    """Return required minimum spacing in seconds for a Scryfall API path."""
    parsed = urllib.parse.urlsplit(str(url or ""))
    if (parsed.hostname or "").lower() != "api.scryfall.com":
        return 0.0
    path = (parsed.path or "").lower()
    if any(path == p or path.startswith(p + "/") for p in SCRYFALL_SEARCH_PATHS):
        return SCRYFALL_SEARCH_DELAY_SEC
    if path == SCRYFALL_MANIFEST_PATH or path.startswith(SCRYFALL_MANIFEST_PATH + "/"):
        return SCRYFALL_MANIFEST_DELAY_SEC
    return SCRYFALL_MIN_DELAY_SEC


def _atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def stream_download_to_file(url: str, dest: Path, *, timeout: float = 120.0) -> Path:
    """Stream-download an allowlisted HTTPS resource atomically (used for Scryfall bulk data)."""
    _validate_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
        },
    )
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp = Path(tmp_name)
    try:
        with _DETECTOR_OPENER.open(req, timeout=timeout) as resp:
            final_url = resp.geturl() or url
            _validate_url(final_url)
            with os.fdopen(fd, "wb") as handle:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(tmp, dest)
        return dest
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def default_http_get_json(url: str, *, timeout: float = 30.0, retries: int = 4) -> Any:
    global _LAST_SCRYFALL_CALL
    _validate_url(url)
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    min_interval = scryfall_min_interval(url)
    accept = SCRYFALL_ACCEPT_HEADER if host == "api.scryfall.com" else "application/json"
    is_scryfall = host in {"api.scryfall.com", "data.scryfall.io"}
    retried_429 = False
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        if min_interval > 0:
            with _SCRYFALL_RATE_LOCK:
                wait = (_LAST_SCRYFALL_CALL + min_interval) - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                _LAST_SCRYFALL_CALL = time.monotonic()
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": accept,
                "Accept-Encoding": "gzip",
            },
        )
        try:
            with _DETECTOR_OPENER.open(req, timeout=timeout) as resp:
                final_url = resp.geturl() or url
                _validate_url(final_url)
                body = resp.read(25 * 1024 * 1024 + 1)
                if len(body) > 25 * 1024 * 1024:
                    raise DetectorError(f"Response exceeded 25 MiB cap: {url}")
                if resp.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return json.loads(body.decode("utf-8-sig"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise DetectorHttpError(404, url) from exc
            last_exc = DetectorHttpError(exc.code, url)
            if exc.code == 429:
                if is_scryfall:
                    if retried_429:
                        raise last_exc from exc
                    retried_429 = True
                if attempt + 1 < retries:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    min_floor = SCRYFALL_429_COOLDOWN_SEC if is_scryfall else 1.0
                    parsed_ra = parse_retry_after(retry_after, min_floor=min_floor, max_ceiling=900.0)
                    if parsed_ra is not None:
                        delay = parsed_ra
                    else:
                        delay = SCRYFALL_429_COOLDOWN_SEC if is_scryfall else max(1.0, min(900.0, 0.75 * (2**attempt)))
                    time.sleep(delay)
                    continue
            elif 500 <= exc.code < 600 and attempt + 1 < retries:
                time.sleep(min(0.75 * (2**attempt), 10.0))
                continue
            raise last_exc from exc
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
            last_exc = DetectorError(f"Network error for {url}: {exc}")
            if attempt + 1 < retries:
                time.sleep(min(0.75 * (2**attempt), 10.0))
                continue
            raise last_exc from exc
    if last_exc is not None:
        raise last_exc
    raise DetectorError(f"Request failed for {url}")


def _is_http_404(exc: BaseException) -> bool:
    return (isinstance(exc, DetectorHttpError) and exc.status == 404) or (
        isinstance(exc, urllib.error.HTTPError) and exc.code == 404
    )


def default_image_probe(url: str, *, timeout: float = 10.0) -> bool:
    """HTTP probe confirming an allowlisted card image exists (HEAD -> ranged GET fallback)."""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in _IMAGE_PROBE_ALLOWED_HOSTS:
        return False
    with _IMAGE_PROBE_LOCK:
        cached = _IMAGE_PROBE_CACHE.get(url)
    if cached is not None:
        return cached

    ok = False
    cacheable = True
    for method, extra_headers in (("HEAD", {}), ("GET", {"Range": "bytes=0-1023"})):
        req = urllib.request.Request(
            url,
            method=method,
            headers={"User-Agent": USER_AGENT, "Accept": "image/*,*/*;q=0.8", **extra_headers},
        )
        try:
            with _IMAGE_PROBE_OPENER.open(req, timeout=timeout) as resp:
                final_url = resp.geturl() or url
                _validate_image_probe_url(final_url)
                status = getattr(resp, "status", 200)
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                ok = status in (200, 206) and "image" in ctype
                break
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (403, 405):
                continue
            if exc.code == 429 or 500 <= exc.code < 600:
                cacheable = False
            ok = False
            break
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError, DetectorError):
            cacheable = False
            ok = False
            break
    if cacheable:
        with _IMAGE_PROBE_LOCK:
            _IMAGE_PROBE_CACHE[url] = ok
    return ok


@dataclass
class DetectionContext:
    today: dt.date
    existing_sets: Mapping[str, int] = field(default_factory=dict)  # set_id -> current card count
    existing_card_ids: Mapping[str, frozenset[str]] = field(default_factory=dict)  # set_id -> canonical card IDs
    existing_names: Mapping[str, str] = field(default_factory=dict)
    missing_embeddings: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    last_publish_date: dt.date | None = None
    coalesce_days: int = DEFAULT_COALESCE_DAYS
    baseline_horizon: dt.date = field(default_factory=lambda: dt.date.fromisoformat(DEFAULT_BASELINE_HORIZON))
    min_full_set_cards: int = DEFAULT_MIN_FULL_SET_CARDS
    min_promo_cards: int = DEFAULT_MIN_PROMO_BATCH_CARDS
    registry: Mapping[str, Any] = field(default_factory=dict)
    pending_backlog: Mapping[str, Any] = field(default_factory=dict)
    catalog_only_card_ids: frozenset[str] = field(default_factory=frozenset)
    non_en_only_sets: frozenset[str] = field(default_factory=frozenset)
    known_catalog_only_sets: frozenset[str] = field(default_factory=lambda: DEFAULT_CATALOG_ONLY_SETS)
    image_probe: Callable[[str], bool] | None = None
    scryfall_bulk_cache: Path | None = None
    scryfall_sets_cache: Path | None = None
    use_scryfall_bulk: bool = True
    gallery_only: Mapping[str, str] = field(default_factory=dict)
    last_publish_at: dt.datetime | None = None
    now: dt.datetime | None = None

    def batch_reason(self, full: bool, total: int, eligible: int) -> str | None:
        if full:
            return "piggyback_on_full_set"
        if self.days_since_last_publish >= self.coalesce_days and total >= self.min_promo_cards:
            return f"coalesce_window_{self.coalesce_days}d"
        # Never infer 72 elapsed hours from a change of calendar date.
        if (eligible >= max(VOLUME_THRESHOLD, self.min_promo_cards)
                and self.now and self.last_publish_at
                and self.now.tzinfo and self.last_publish_at.tzinfo
                and self.now - self.last_publish_at >= VOLUME_COOLDOWN):
            return VOLUME_REASON
        return None

    @property
    def days_since_last_publish(self) -> int:
        if self.last_publish_date is None:
            # A missing timestamp cannot establish that the cooldown elapsed.
            return 0
        return max(0, (self.today - self.last_publish_date).days)


@dataclass
class DetectionResult:
    game: str
    ready_sets: list[dict[str, Any]] = field(default_factory=list)
    deferred_sets: list[dict[str, Any]] = field(default_factory=list)
    amber_reasons: list[dict[str, Any]] = field(default_factory=list)
    # These rows are excluded before staging. Candidate AMBER flags must not
    # turn unrelated GREEN additions into manual releases.
    identity_reviews: list[dict[str, str]] = field(default_factory=list)
    gallery_repairs: list[str] = field(default_factory=list)
    matched_aliases: dict[str, list[str]] = field(default_factory=dict)
    embedding_retries: dict[str, str] = field(default_factory=dict)
    backlog_updates: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": 1,
            "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "game": self.game,
            "ready_sets": self.ready_sets,
            "deferred_sets": self.deferred_sets,
            "amber_reasons": self.amber_reasons,
            "identity_reviews": self.identity_reviews,
            "matched_aliases": self.matched_aliases,
            "gallery_repairs": self.gallery_repairs,
            "embedding_retries": self.embedding_retries,
            "backlog_updates": self.backlog_updates,
        }


class UpstreamAdapter(abc.ABC):
    game_id: str

    @abc.abstractmethod
    def detect(
        self,
        ctx: DetectionContext,
        fetch_json: Callable[[str], Any],
    ) -> DetectionResult:
        """Inspect upstream metadata and classify sets under Full-Set Readiness Policy."""


def volume_eligible_mtg(card: Mapping[str, Any], set_type: str) -> bool:
    # Missing size/layout data must not accelerate a release.
    layout = str(card.get("layout") or "").lower()
    return (card.get("oversized") is False and bool(layout) and "token" not in layout
            and set_type != "token" and card.get("set_type") != "token"
            and "token" not in str(card.get("type_line") or "").lower().split())


class ScryfallAdapter(UpstreamAdapter):
    game_id = "mtg"
    SETS_URL = "https://api.scryfall.com/sets"
    BULK_DEFAULT_CARDS_URL = "https://api.scryfall.com/bulk-data/default-cards"

    @staticmethod
    def _group_bulk_cards(bulk_path: Path) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for card in mtg_puller.iter_bulk_cards(bulk_path):
            if card.get("digital") or "paper" not in (card.get("games") or []):
                continue
            if card.get("lang") != "en":
                continue
            sc = str(card.get("set") or "").strip().lower()
            if not sc:
                continue
            # Keep only lightweight fields needed for readiness evaluation
            grouped[sc].append({
                "collector_number": card.get("collector_number"),
                "oversized": card.get("oversized"),
                "layout": card.get("layout"),
                "type_line": card.get("type_line"),
                "set_type": card.get("set_type"),
                "name": card.get("name"),
                "released_at": card.get("released_at"),
                "image_status": card.get("image_status"),
                "image_uris": card.get("image_uris"),
                "card_faces": card.get("card_faces"),
            })
        return grouped

    def _load_bulk_cards_by_set(
        self,
        ctx: DetectionContext,
        fetch_json: Callable[[str], Any],
    ) -> dict[str, list[dict[str, Any]]] | None:
        if not ctx.use_scryfall_bulk:
            return None
        cache_path = ctx.scryfall_bulk_cache
        if cache_path is not None and cache_path.is_file() and cache_path.stat().st_size > 0:
            return self._group_bulk_cards(cache_path)
        try:
            bulk_meta = fetch_json(self.BULK_DEFAULT_CARDS_URL)
        except (DetectorError, KeyError):
            # Offline/mock fixtures without bulk-data/default-cards fall back to _playable_cards_for_set.
            return None
        if not isinstance(bulk_meta, Mapping):
            return None
        # Allow inline mock list in unit tests (`{"data": [...]}`) without hitting network.
        inline_data = bulk_meta.get("data")
        if isinstance(inline_data, list):
            grouped: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
            for card in inline_data:
                if not isinstance(card, Mapping):
                    continue
                if card.get("digital") or "paper" not in (card.get("games") or []):
                    continue
                if card.get("lang") != "en":
                    continue
                sc = str(card.get("set") or "").strip().lower()
                if sc:
                    grouped[sc].append({
                        "collector_number": card.get("collector_number"),
                        "oversized": card.get("oversized"),
                        "layout": card.get("layout"),
                        "type_line": card.get("type_line"),
                        "set_type": card.get("set_type"),
                        "name": card.get("name"),
                        "released_at": card.get("released_at"),
                        "image_status": card.get("image_status"),
                        "image_uris": card.get("image_uris"),
                        "card_faces": card.get("card_faces"),
                    })
            return grouped
        download_uri = str(bulk_meta.get("jsonl_download_uri") or bulk_meta.get("download_uri") or "").strip()
        if not download_uri:
            raise DetectorError(
                f"Scryfall bulk-data/default-cards response missing jsonl_download_uri/download_uri: {sorted(bulk_meta.keys())}"
            )
        if cache_path is None:
            cache_path = Path(tempfile.gettempdir()) / "scryfall_default_cards.json.gz"
        stream_download_to_file(download_uri, cache_path)
        return self._group_bulk_cards(cache_path)

    def _playable_cards_for_set(
        self,
        set_code: str,
        fetch_json: Callable[[str], Any],
    ) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({"order": "set", "q": f"e:{set_code} game:paper lang:en", "unique": "prints"})
        url: str | None = f"https://api.scryfall.com/cards/search?{query}"
        cards: list[dict[str, Any]] = []
        while url:
            try:
                page = fetch_json(url)
            except (DetectorHttpError, urllib.error.HTTPError) as exc:
                if _is_http_404(exc):
                    # Scryfall returns HTTP 404 when a /cards/search query matches 0 cards.
                    print(f"WARNING: Scryfall returned 404 (no matching cards) for set {set_code}: {url}", file=sys.stderr)
                    break
                raise
            if not isinstance(page, Mapping):
                break
            data = page.get("data")
            if isinstance(data, list):
                cards.extend(c for c in data if isinstance(c, Mapping))
            url = str(page.get("next_page")) if page.get("has_more") and page.get("next_page") else None
        return cards

    _has_image = staticmethod(mtg_puller.has_ready_image)

    def detect(
        self,
        ctx: DetectionContext,
        fetch_json: Callable[[str], Any],
    ) -> DetectionResult:
        result = DetectionResult(game=self.game_id)
        payload = fetch_json(self.SETS_URL)
        if ctx.scryfall_sets_cache is not None and isinstance(payload, Mapping):
            _atomic_write_json(ctx.scryfall_sets_cache, payload)
        rows = payload.get("data") if isinstance(payload, Mapping) else payload
        if not isinstance(rows, list):
            raise DetectorError("Scryfall /sets response did not contain a list")

        bulk_cards_by_set = self._load_bulk_cards_by_set(ctx, fetch_json)
        volume_ids: set[str] = set()

        ready_full_sets: list[dict[str, Any]] = []
        open_ended_candidates: list[dict[str, Any]] = []

        seen_codes: set[str] = set()
        for meta in rows:
            if not isinstance(meta, Mapping):
                continue
            code = str(meta.get("code") or "").strip().lower()
            if not code or meta.get("digital") or code in seen_codes:
                continue
            seen_codes.add(code)
            card_count = int(meta.get("card_count") or 0)
            if card_count <= 0:
                continue
            if code in ctx.non_en_only_sets:
                continue

            set_type = str(meta.get("set_type") or "").strip().lower()
            printed_size_raw = meta.get("printed_size")
            printed_size = int(printed_size_raw) if isinstance(printed_size_raw, int) and printed_size_raw > 0 else None
            released_at = parse_iso_date(meta.get("released_at"))
            existing_count = ctx.existing_sets.get(code)
            existing_ids = ctx.existing_card_ids.get(code, frozenset())
            is_open_ended = (code in MTG_OPEN_ENDED_SETS) or (
                printed_size is None and (set_type in MTG_OPEN_ENDED_SET_TYPES or code in ctx.existing_sets)
            )

            if bulk_cards_by_set is not None:
                cards = bulk_cards_by_set.get(code, [])
                if not cards:
                    if released_at is not None and released_at <= ctx.today:
                        continue  # Foreign-only or zero paper EN cards in released set
                    result.deferred_sets.append({
                        "set_id": code,
                        "reason": "no_paper_en_cards_yet",
                        "released_at": meta.get("released_at"),
                        "printed_size": printed_size,
                    })
                    continue
            else:
                if existing_count is not None and existing_count >= card_count and not is_open_ended:
                    continue
                cards = []

            # Skip historical pre-horizon sets absent from existing baseline.
            if code not in ctx.existing_sets and not is_open_ended and released_at is not None and released_at < ctx.baseline_horizon:
                continue

            # Exclude known catalog-only sets from blocking readiness checks
            if code in ctx.known_catalog_only_sets:
                result.deferred_sets.append({
                    "set_id": code,
                    "reason": "known_catalog_only_set",
                    "card_count": len(cards) if bulk_cards_by_set is not None else card_count,
                })
                continue

            if bulk_cards_by_set is None:
                if code in ctx.existing_sets and not is_open_ended:
                    continue  # Reconciliation needs a bulk snapshot.
                cards = self._playable_cards_for_set(code, fetch_json)
            # The puller selects by normalized collector number. Ambiguous rows
            # cannot contribute to either a full set or a standalone promo batch.
            numbers = [mtg_puller.normalize_mtg_collector_number(card.get("collector_number")) for card in cards]
            if "" in numbers or len(set(numbers)) != len(numbers):
                result.deferred_sets.append({"set_id": code, "reason": "missing_or_duplicate_collector_number"})
                continue

            # Reconcile late-added cards in already-shipped post-horizon non-promo sets.
            volume_ids.update(
                f"mtg:{code}-{number}" for card, number in zip(cards, numbers)
                if volume_eligible_mtg(card, set_type)
            )
            if code in ctx.existing_sets and not is_open_ended:
                if bulk_cards_by_set is not None and (released_at is None or released_at >= ctx.baseline_horizon):
                    new_ids = sorted(
                        f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}"
                        for c in cards
                        if (
                            f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}" not in existing_ids
                            and f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}" not in ctx.catalog_only_card_ids
                            and self._has_image(c)
                            and (release_day := parse_iso_date(c.get("released_at"))) is not None and release_day <= ctx.today
                        )
                    )
                    if new_ids:
                        open_ended_candidates.append({
                            "set_id": code,
                            "name": str(meta.get("name") or code.upper()),
                            "set_type": set_type,
                            "released_at": meta.get("released_at"),
                            "card_count": len(cards),
                            "existing_count": existing_count or 0,
                            "new_cards_count": len(new_ids),
                            "new_card_ids": new_ids,
                            "is_open_ended": True,
                            "is_reconciliation": True,
                        })
                continue

            if is_open_ended:
                new_ids = sorted(
                    f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}"
                    for c in cards
                    if (
                        f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}" not in existing_ids
                        and self._has_image(c)
                        and (release_day := parse_iso_date(c.get("released_at"))) is not None and release_day <= ctx.today
                    )
                )
                if not new_ids:
                    continue
                open_ended_candidates.append({
                    "set_id": code,
                    "name": str(meta.get("name") or code.upper()),
                    "set_type": set_type,
                    "released_at": meta.get("released_at"),
                    "card_count": len(cards) if bulk_cards_by_set is not None else card_count,
                    "existing_count": existing_count or 0,
                    "new_cards_count": len(new_ids),
                    "new_card_ids": new_ids,
                    "is_open_ended": True,
                })
                continue

            # New or growing expansion/supplemental set: enforce Full-Set Readiness Policy.
            date_ready = released_at is not None and released_at <= ctx.today
            if not cards:
                result.deferred_sets.append({
                    "set_id": code,
                    "reason": "no_paper_en_cards_yet",
                    "released_at": meta.get("released_at"),
                    "printed_size": printed_size,
                })
                continue

            # Exclude known catalog-only card IDs (e.g. astx/amh2) from image coverage check
            scannable_candidates = [
                c for c in cards
                if f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}" not in ctx.catalog_only_card_ids
            ]
            missing_imgs = [
                str(c.get("collector_number") or c.get("name") or "?")
                for c in scannable_candidates
                if not self._has_image(c)
            ]
            target_size = (
                printed_size
                if printed_size is not None and printed_size > 0
                else (card_count if card_count > 0 else None)
            )
            size_ready = target_size is not None and len(scannable_candidates) >= target_size
            # When using bulk data, only treat a released set below target_size as complete after a 14-day
            # grace window AND at least 90% coverage (prevents shipping 20/250 partial sets on release day).
            if target_size is not None and target_size >= ctx.min_full_set_cards:
                min_released_bulk = max(ctx.min_full_set_cards, int((target_size * 90 + 99) // 100))
                released_bulk_ready = (
                    bulk_cards_by_set is not None
                    and date_ready
                    and released_at is not None
                    and (ctx.today - released_at).days >= 14
                    and len(scannable_candidates) >= min_released_bulk
                )
            else:
                released_bulk_ready = False
            images_complete = len(missing_imgs) == 0

            # Require release-date readiness AND full set completeness (never ship 20/250 spoilers or unreleased sets).
            if date_ready and (size_ready or released_bulk_ready) and images_complete:
                if len(scannable_candidates) < ctx.min_full_set_cards:
                    new_ids = sorted(
                        f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}"
                        for c in scannable_candidates
                        if (
                            f"mtg:{code}-{mtg_puller.normalize_mtg_collector_number(c.get('collector_number'))}" not in existing_ids
                            and (release_day := parse_iso_date(c.get("released_at"))) is not None and release_day <= ctx.today
                        )
                    )
                    if new_ids:
                        open_ended_candidates.append({
                            "set_id": code,
                            "name": str(meta.get("name") or code.upper()),
                            "set_type": set_type,
                            "released_at": meta.get("released_at"),
                            "card_count": len(scannable_candidates),
                            "existing_count": existing_count or 0,
                            "new_cards_count": len(new_ids),
                            "new_card_ids": new_ids,
                            "is_open_ended": True,
                        })
                    continue
                entry = {
                    "set_id": code,
                    "name": str(meta.get("name") or code.upper()),
                    "set_type": set_type,
                    "released_at": meta.get("released_at"),
                    "printed_size": printed_size,
                    "scannable_cards": len(scannable_candidates),
                    "reason": "full_set_ready",
                }
                ready_full_sets.append(entry)
            else:
                reasons: list[str] = []
                if not size_ready:
                    reasons.append(f"awaiting_full_set (released_at={meta.get('released_at')}, cards={len(scannable_candidates)}/{printed_size or card_count})")
                if not images_complete:
                    reasons.append(f"missing_images ({len(missing_imgs)}/{len(scannable_candidates)})")
                result.deferred_sets.append({
                    "set_id": code,
                    "name": str(meta.get("name") or code.upper()),
                    "released_at": meta.get("released_at"),
                    "printed_size": printed_size,
                    "scannable_cards": len(scannable_candidates),
                    "missing_images": missing_imgs[:20],
                    "reason": "; ".join(reasons),
                })

        result.ready_sets.extend(ready_full_sets)

        eligible_ids = volume_ids.intersection(
            cid for cand in open_ended_candidates for cid in cand["new_card_ids"]
        )
        eligible = len(eligible_ids)
        total_new_promo_cards = sum(int(c.get("new_cards_count") or 0) for c in open_ended_candidates)
        reason = ctx.batch_reason(bool(ready_full_sets), total_new_promo_cards, eligible)
        for cand in open_ended_candidates:
            cand["volume_eligible_batch"] = eligible
            if reason == VOLUME_REASON:
                cand["volume_eligible_ids"] = sorted(eligible_ids.intersection(cand["new_card_ids"]))
            if reason:
                result.ready_sets.append({
                    **cand,
                    "filter_released_le": ctx.today.isoformat(),
                    "require_images": True,
                    "reason": reason,
                })
            else:
                result.deferred_sets.append({
                    **cand,
                    "days_since_last_publish": ctx.days_since_last_publish,
                    "coalesce_days": ctx.coalesce_days,
                    "min_promo_cards": ctx.min_promo_cards,
                    "reason": (
                        f"coalescing_open_ended (batch={total_new_promo_cards}/{ctx.min_promo_cards}, "
                        f"days={ctx.days_since_last_publish}/{ctx.coalesce_days}d)"
                    ),
                })

        result.backlog_updates = {
            "game": self.game_id,
            "checkedAt": ctx.today.isoformat(),
            "deferredCount": len(result.deferred_sets),
            "pendingSets": sorted(d["set_id"] for d in result.deferred_sets),
        }
        return result


class TcgdexAdapter(UpstreamAdapter):
    game_id = "pokemon"
    SETS_URL = "https://api.tcgdex.net/v2/en/sets"

    def detect(
        self,
        ctx: DetectionContext,
        fetch_json: Callable[[str], Any],
    ) -> DetectionResult:
        result = DetectionResult(game=self.game_id)
        set_id_map = dict(ctx.registry.get("set_id_map") or {}) if isinstance(ctx.registry, Mapping) else {}
        subsumed_sets = dict(ctx.registry.get("subsumed_sets") or {}) if isinstance(ctx.registry, Mapping) else {}
        scrydex_aliases = dict(ctx.registry.get("scrydex_aliases") or {}) if isinstance(ctx.registry, Mapping) else {}
        reverse_map: dict[str, list[str]] = {}
        for local_id, remote_id in set_id_map.items():
            reverse_map.setdefault(str(remote_id), []).append(str(local_id))

        set_stubs = fetch_json(self.SETS_URL)
        if not isinstance(set_stubs, list):
            raise DetectorError("TCGdex /sets response did not contain a list")

        ready_full_sets: list[dict[str, Any]] = []
        open_ended_candidates: list[dict[str, Any]] = []
        backlog_pending_retries: list[str] = []

        # Pull previous backlog pending entries for retry evaluation
        prev_pending = ctx.pending_backlog.get("pendingSets") if isinstance(ctx.pending_backlog, Mapping) else None
        prev_pending_set = {str(s) for s in (prev_pending or [])}

        seen_local_ids: set[str] = set()
        for stub in set_stubs:
            if not isinstance(stub, Mapping):
                continue
            remote_id = str(stub.get("id") or "").strip()
            if not remote_id:
                continue

            # Quick Pocket exclusion on stub
            if remote_id.lower() in POCKET_SETS:
                continue

            detail_url = f"{self.SETS_URL}/{urllib.parse.quote(remote_id, safe='')}"
            try:
                detail = fetch_json(detail_url)
            except (DetectorHttpError, urllib.error.HTTPError) as exc:
                if _is_http_404(exc):
                    print(f"WARNING: TCGdex returned 404 for set {remote_id}: {detail_url}", file=sys.stderr)
                    result.deferred_sets.append({
                        "remote_set_id": remote_id,
                        "reason": "upstream_404_not_found",
                        "url": detail_url,
                    })
                    continue
                raise
            if not isinstance(detail, Mapping):
                continue

            # Dynamic Pocket exclusion via serie.id == "tcgp"
            series_id = (tcgdex_puller.get_series_id(detail) or "").lower()
            if series_id == "tcgp":
                continue

            # Subsumed set evaluation against its parent set (e.g. exu -> ex10, cel25cc -> cel25c, rc -> g1)
            subsumed_entry = subsumed_sets.get(remote_id)
            if subsumed_entry is not None:
                parent_id = (
                    subsumed_entry.get("parent")
                    if isinstance(subsumed_entry, Mapping)
                    else str(subsumed_entry)
                )
                result.deferred_sets.append({
                    "remote_set_id": remote_id,
                    "parent_set_id": parent_id,
                    "reason": f"subsumed_into_{parent_id}",
                })
                continue

            mapped_locals = sorted(reverse_map.get(remote_id, []))
            if mapped_locals:
                local_id = mapped_locals[0]
                is_mapped = True
            else:
                normalized = tcgdex_puller.normalize_local_set_id(remote_id)
                local_id = normalized
                is_mapped = False

            card_stubs = detail.get("cards") if isinstance(detail.get("cards"), list) else []
            counts = detail.get("cardCount") if isinstance(detail.get("cardCount"), Mapping) else {}
            official_count = int(counts.get("official") or 0)
            total_count = int(counts.get("total") or 0)
            release_date = parse_iso_date(detail.get("releaseDate"))
            existing_count = ctx.existing_sets.get(local_id)
            existing_ids = ctx.existing_card_ids.get(local_id, frozenset())

            is_open_ended = local_id.lower() in POKEMON_OPEN_ENDED_PROMO_SETS or remote_id.lower() in POKEMON_OPEN_ENDED_PROMO_SETS
            is_reconciling_existing = False

            # Check already-shipped non-promo sets for newly added cards (e.g. secret rares added late in TCGdex).
            if local_id in ctx.existing_sets and not is_open_ended:
                has_unseen_stub = any(
                    isinstance(cs, Mapping)
                    and f"{local_id}-{tcgdex_puller.local_number(str(cs.get('localId') or '').strip())}" not in existing_ids
                    for cs in card_stubs
                )
                if not has_unseen_stub and existing_ids.isdisjoint(ctx.missing_embeddings):
                    continue
                is_open_ended = True
                is_reconciling_existing = True

            # Skip historical pre-horizon sets absent from existing baseline (before amber check / image probing).
            # Always re-check sets explicitly tracked in the previous pending backlog.
            if (
                not is_mapped
                and local_id not in ctx.existing_sets
                and local_id not in prev_pending_set
                and remote_id not in prev_pending_set
                and not is_open_ended
                and release_date is not None
                and release_date < ctx.baseline_horizon
            ):
                continue

            # Never auto-mint hyphenated or non-canonical local set IDs for post-horizon / undated unknown sets!
            has_hyphen = bool(_IRREGULAR_SET_ID_RE.search(remote_id) or _IRREGULAR_SET_ID_RE.search(local_id))
            if not is_mapped and (has_hyphen or not _CANONICAL_POKEMON_SET_ID_RE.fullmatch(local_id)):
                result.amber_reasons.append({
                    "remote_set_id": remote_id,
                    "set_id": local_id,
                    "excluded_from_candidate": True,
                    "reason": (
                        "unmapped_hyphenated_set_id_requires_human_registry_entry"
                        if has_hyphen
                        else "unmapped_irregular_set_id_requires_human_registry_entry"
                    ),
                    "name": str(detail.get("name") or remote_id),
                })
                backlog_pending_retries.append(local_id)
                continue

            # Match the puller's remote IDs and the database's normalized local IDs.
            if local_id in seen_local_ids:
                continue
            seen_local_ids.add(local_id)
            remote_ids = {str(row.get("id") or "").strip() for row in card_stubs if isinstance(row, Mapping)}
            local_numbers = {tcgdex_puller.local_number(row.get("localId"))
                             for row in card_stubs if isinstance(row, Mapping)}
            if ("" in remote_ids or "" in local_numbers or len(remote_ids) != len(card_stubs)
                    or len(local_numbers) != len(card_stubs)):
                result.deferred_sets.append({"set_id": local_id, "reason": "missing_or_duplicate_card_id"})
                backlog_pending_retries.append(local_id)
                continue

            holds = tcgdex_puller.identity_holds(local_id, card_stubs, existing_ids, ctx.existing_names)
            canonical_numbers = [tcgdex_puller.miror_number(local_id, n) for n in local_numbers]
            if len(set(canonical_numbers)) != len(canonical_numbers):
                result.identity_reviews.append({"set_id": local_id, "remote_set_id": remote_id,
                                                "reason": "canonical_collision",
                                                "number": "*", "existing_id": ""})
                backlog_pending_retries.append(local_id)
                continue
            for number, (reason, target) in sorted(holds.items()):
                result.identity_reviews.append({"set_id": local_id, "remote_set_id": remote_id,
                                                "reason": reason,
                                                "number": number, "existing_id": target})
            if holds:
                backlog_pending_retries.append(local_id)
            if holds and not is_open_ended:
                continue

            # Count scannable cards via TCGdex image OR Scrydex fallback mapping.
            # Only probe images for new post-horizon non-promo sets OR new card IDs in open-ended/reconciling sets.
            scannable_count = 0
            tcgdex_image_count = 0
            scrydex_fallback_count = 0
            missing_image_cards: list[str] = []
            new_promo_ids: list[str] = []
            new_remote_ids: list[str] = []

            for cstub in card_stubs:
                if not isinstance(cstub, Mapping):
                    continue
                raw_local = str(cstub.get("localId") or "").strip()
                original = tcgdex_puller.local_number(raw_local)
                if original in holds:
                    continue
                norm_num = tcgdex_puller.miror_number(local_id, raw_local)
                cid = f"{local_id}-{norm_num}"
                remote_cid = str(cstub.get("id") or "").strip()
                raw_img = str(cstub.get("image") or "").strip()
                if is_open_ended and cid in existing_ids:
                    if original != norm_num:
                        result.matched_aliases.setdefault(local_id, []).append(cid)
                    # Already published: retry missing fronts independently of card batching.
                    gap = ctx.missing_embeddings.get(cid)
                    if gap and gap["set_id"] == local_id and gap["name"] == cstub.get("name"):
                        _, fallback = tcgdex_puller.scrydex_image_candidates(
                            cid, local_id, norm_num, scrydex_aliases=scrydex_aliases,
                        )
                        urls = tcgdex_puller.image_candidates(raw_img) + fallback
                        if urls and (ctx.image_probe is None or any(ctx.image_probe(url) for url in urls)):
                            result.embedding_retries[cid] = raw_img
                    scannable_count += 1
                    continue
                if cid in ctx.gallery_only and is_open_ended:
                    identity = {"id": cid, "number": norm_num, "name": cstub.get("name")}
                    if not tcgdex_puller.matches_gallery_front(ctx.gallery_only[cid], identity):
                        result.identity_reviews.append({"set_id": local_id, "remote_set_id": remote_id,
                                                        "number": norm_num,
                                                        "reason": "gallery_name_conflict", "existing_id": cid})
                        backlog_pending_retries.append(local_id)
                        continue
                    result.gallery_repairs.append(cid)
                    new_promo_ids.append(cid)
                    new_remote_ids.append(remote_cid)
                    scannable_count += 1
                    continue
                has_tcgdex_img = bool(
                    raw_img
                    and (
                        ctx.image_probe is None
                        or any(ctx.image_probe(u) for u in tcgdex_puller.image_candidates(raw_img))
                    )
                )
                if has_tcgdex_img:
                    tcgdex_image_count += 1
                    scannable_count += 1
                    if is_open_ended:
                        new_promo_ids.append(cid)
                        if remote_cid:
                            new_remote_ids.append(remote_cid)
                else:
                    sid, scrydex_urls = tcgdex_puller.scrydex_image_candidates(
                        cid,
                        set_id=local_id,
                        number=norm_num,
                        scrydex_aliases=scrydex_aliases,
                    )
                    if sid and scrydex_urls and (ctx.image_probe is None or any(ctx.image_probe(u) for u in scrydex_urls)):
                        scrydex_fallback_count += 1
                        scannable_count += 1
                        if is_open_ended:
                            new_promo_ids.append(cid)
                            if remote_cid:
                                new_remote_ids.append(remote_cid)
                    else:
                        missing_image_cards.append(cid)

            if is_open_ended:
                new_promo_ids.sort()
                new_remote_ids.sort()
                if not new_promo_ids:
                    continue
                cand_entry: dict[str, Any] = {
                    "set_id": local_id,
                    "remote_set_id": remote_id,
                    "name": str(detail.get("name") or local_id),
                    "is_open_ended": True,
                    "scannable_cards": scannable_count,
                    "tcgdex_images": tcgdex_image_count,
                    "scrydex_fallback": scrydex_fallback_count,
                    "existing_count": existing_count or 0,
                    "new_cards_count": len(new_promo_ids),
                    "new_card_ids": new_promo_ids,
                    "new_remote_card_ids": new_remote_ids,
                }
                if is_reconciling_existing:
                    cand_entry["is_reconciliation"] = True
                open_ended_candidates.append(cand_entry)
                continue

            release_ready = release_date is not None and release_date <= ctx.today
            images_complete = len(missing_image_cards) == 0

            if official_count <= 0:
                if (
                    release_ready
                    and len(card_stubs) > 0
                    and total_count > 0
                    and scannable_count >= max(total_count, len(card_stubs))
                    and images_complete
                ):
                    result.amber_reasons.append({
                        "remote_set_id": remote_id,
                        "set_id": local_id,
                        "name": str(detail.get("name") or local_id),
                        "excluded_from_candidate": True,
                        "reason": "zero_official_count_set_requires_review",
                    })
                    backlog_pending_retries.append(local_id)
                    continue
                reasons: list[str] = []
                if not release_ready:
                    reasons.append(f"not_yet_released (releaseDate={detail.get('releaseDate')})")
                reasons.append(
                    f"missing_official_count (official=0, total={total_count}, scannable={scannable_count})"
                )
                if not images_complete:
                    reasons.append(f"missing_images ({len(missing_image_cards)}/{len(card_stubs)})")
                result.deferred_sets.append({
                    "set_id": local_id,
                    "remote_set_id": remote_id,
                    "name": str(detail.get("name") or local_id),
                    "release_date": detail.get("releaseDate"),
                    "official_count": official_count,
                    "total_count": total_count,
                    "scannable_cards": scannable_count,
                    "missing_images": missing_image_cards[:20],
                    "reason": "; ".join(reasons),
                })
                backlog_pending_retries.append(local_id)
                continue

            official_target = max(official_count, total_count, len(card_stubs))
            count_ready = official_target > 0 and scannable_count >= official_target

            # Require release-date readiness AND FULL set completeness (never mark a partial or pre-release spoiler set ready).
            if release_ready and count_ready and images_complete and len(card_stubs) > 0:
                if scannable_count < ctx.min_full_set_cards:
                    new_ids = sorted(
                        f"{local_id}-{tcgdex_puller.miror_number(local_id, cstub.get('localId'))}"
                        for cstub in card_stubs
                        if isinstance(cstub, Mapping)
                    )
                    new_ids = [cid for cid in new_ids if cid not in existing_ids]
                    small_remote_ids = sorted(
                        str(cstub.get("id") or "").strip()
                        for cstub in card_stubs
                        if isinstance(cstub, Mapping)
                        and str(cstub.get("id") or "").strip()
                        and f"{local_id}-{tcgdex_puller.miror_number(local_id, cstub.get('localId'))}" not in existing_ids
                    )
                    if new_ids:
                        open_ended_candidates.append({
                            "set_id": local_id,
                            "remote_set_id": remote_id,
                            "name": str(detail.get("name") or local_id),
                            "is_open_ended": True,
                            "scannable_cards": scannable_count,
                            "tcgdex_images": tcgdex_image_count,
                            "scrydex_fallback": scrydex_fallback_count,
                            "existing_count": existing_count or 0,
                            "new_cards_count": len(new_ids),
                            "new_card_ids": new_ids,
                            "new_remote_card_ids": small_remote_ids,
                        })
                    continue
                ready_full_sets.append({
                    "set_id": local_id,
                    "remote_set_id": remote_id,
                    "name": str(detail.get("name") or local_id),
                    "release_date": detail.get("releaseDate"),
                    "official_count": official_count,
                    "scannable_cards": scannable_count,
                    "tcgdex_images": tcgdex_image_count,
                    "scrydex_fallback": scrydex_fallback_count,
                    "mapped_in_registry": is_mapped,
                    "reason": "full_set_ready",
                })
            else:
                reasons = []
                if not release_ready:
                    reasons.append(f"not_yet_released (releaseDate={detail.get('releaseDate')})")
                if not count_ready:
                    reasons.append(f"awaiting_full_set (releaseDate={detail.get('releaseDate')}, scannable={scannable_count}/{official_target})")
                if not images_complete:
                    reasons.append(f"missing_images ({len(missing_image_cards)}/{len(card_stubs)})")
                result.deferred_sets.append({
                    "set_id": local_id,
                    "remote_set_id": remote_id,
                    "name": str(detail.get("name") or local_id),
                    "release_date": detail.get("releaseDate"),
                    "official_count": official_count,
                    "total_count": total_count,
                    "scannable_cards": scannable_count,
                    "missing_images": missing_image_cards[:20],
                    "reason": "; ".join(reasons),
                })
                backlog_pending_retries.append(local_id)

        result.ready_sets.extend(ready_full_sets)

        eligible_ids = {cid for cand in open_ended_candidates for cid in cand["new_card_ids"]}
        eligible = len(eligible_ids)
        total_new_promo_cards = sum(int(c.get("new_cards_count") or 0) for c in open_ended_candidates)
        reason = ctx.batch_reason(bool(ready_full_sets), total_new_promo_cards, eligible)
        for cand in open_ended_candidates:
            cand["volume_eligible_batch"] = eligible
            if reason == VOLUME_REASON:
                cand["volume_eligible_ids"] = sorted(eligible_ids.intersection(cand["new_card_ids"]))
            if reason:
                result.ready_sets.append({
                    **cand,
                    "reason": reason,
                })
            else:
                result.deferred_sets.append({
                    **cand,
                    "days_since_last_publish": ctx.days_since_last_publish,
                    "coalesce_days": ctx.coalesce_days,
                    "min_promo_cards": ctx.min_promo_cards,
                    "reason": (
                        f"coalescing_open_ended (batch={total_new_promo_cards}/{ctx.min_promo_cards}, "
                        f"days={ctx.days_since_last_publish}/{ctx.coalesce_days}d)"
                    ),
                })
                backlog_pending_retries.append(cand["set_id"])

        for review in result.identity_reviews:
            if isinstance(review, Mapping) and review.get("set_id"):
                backlog_pending_retries.append(str(review["set_id"]))

        result.backlog_updates = {
            "game": self.game_id,
            "checkedAt": ctx.today.isoformat(),
            "deferredCount": len(result.deferred_sets),
            "pendingSets": sorted(set(backlog_pending_retries)),
        }
        return result


ADAPTER_REGISTRY: dict[str, type[UpstreamAdapter]] = {
    "mtg": ScryfallAdapter,
    "pokemon": TcgdexAdapter,
}


def register_adapter(adapter_cls: type[UpstreamAdapter]) -> None:
    """Register a custom UpstreamAdapter for a future <pack_id> game."""
    ADAPTER_REGISTRY[adapter_cls.game_id] = adapter_cls


def load_offline_fixture_fetcher(fixtures_path: Path) -> Callable[[str], Any]:
    """Build a deterministic mock JSON fetcher from a JSON file mapping URL -> payload."""
    data = json.loads(fixtures_path.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise DetectorError(f"Offline fixtures file must be a JSON object mapping URL -> payload: {fixtures_path}")

    def _fetch(url: str) -> Any:
        if url in data:
            return data[url]
        raise DetectorError(f"Offline fixture miss for URL: {url}")

    return _fetch


def load_existing_set_counts(cache_dir: Path | None) -> dict[str, int]:
    if cache_dir is None or not cache_dir.is_dir():
        return {}
    counts: dict[str, int] = {}
    for path in sorted(cache_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                counts[path.stem] = len(payload)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    return counts


def load_existing_set_card_ids(cache_dir: Path | None, names: dict[str, str] | None = None) -> dict[str, frozenset[str]]:
    if cache_dir is None or not cache_dir.is_dir():
        return {}
    out: dict[str, frozenset[str]] = {}
    for path in sorted(cache_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                ids = frozenset(
                    str(item["id"]).strip()
                    for item in payload
                    if isinstance(item, Mapping) and item.get("id")
                )
                if names is not None:
                    names.update({str(row["id"]).strip(): row["name"] for row in payload
                                  if isinstance(row, Mapping) and row.get("id") and row.get("name")})
                out[path.stem] = ids
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    return out


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Detect upstream full-set content updates under the Full-Set Readiness Policy.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--game", required=True, choices=sorted(ADAPTER_REGISTRY), help="Target game pack id")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY_PATH, help="Path to pack_identity_registry.json")
    parser.add_argument("--gallery-only", type=Path)
    parser.add_argument("--missing-embeddings", type=Path)
    parser.add_argument("--cache-dir", type=Path, default=None, help="Existing local _cache dir for card counts")
    parser.add_argument("--pending-backlog", type=Path, default=None, help="Path to pending_backlog.json")
    clock = parser.add_mutually_exclusive_group()
    clock.add_argument("--release-clock", type=Path, nargs=2, metavar=("MANIFEST", "RELEASE"),
                       help="Live pack manifest and GitHub release metadata for its verified version")
    clock.add_argument("--last-publish-date", default=None, help="Last publication ISO timestamp (timezone required for expedited batches)")
    parser.add_argument("--today", default=None, help="Override current ISO date YYYY-MM-DD (for deterministic runs)")
    parser.add_argument("--coalesce-days", type=int, default=DEFAULT_COALESCE_DAYS)
    parser.add_argument("--baseline-horizon", default=DEFAULT_BASELINE_HORIZON, help="Skip unshipped non-promo sets released before YYYY-MM-DD")
    parser.add_argument("--min-full-set-cards", type=int, default=DEFAULT_MIN_FULL_SET_CARDS)
    parser.add_argument("--min-promo-cards", type=int, default=DEFAULT_MIN_PROMO_BATCH_CARDS)
    parser.add_argument("--offline-fixtures", type=Path, default=None, help="JSON map of URL -> response for offline testing")
    parser.add_argument("--scryfall-bulk-cache", type=Path, default=None, help="Local cache path for Scryfall default-cards bulk JSON/JSON.gz")
    parser.add_argument("--scryfall-sets-cache", type=Path, default=None, help="Local cache path to write Scryfall /sets metadata JSON")
    parser.add_argument("--summary", type=Path, help="Append the detection summary to a Markdown file")
    parser.add_argument("--output", type=Path, default=None, help="Write JSON detection report to path")
    parser.add_argument("--write-backlog", type=Path, default=None, help="Write updated pending_backlog.json to path")
    return parser.parse_args(argv)


def publication_clock(game: str, manifest: Path, release: Path, now: dt.datetime) -> tuple[str, dt.datetime | None]:
    """Time the current game version only. Builder maintenance never resets this clock."""
    entry = json.loads(manifest.read_bytes())["packs"][game]
    tag = f"{game}-v{entry['version']}"
    if entry["packId"] != game or entry["tag"] != tag:
        raise DetectorError(f"Unexpected live pack identity for {game}")
    try:
        data = json.loads(release.read_bytes())
        if (not isinstance(data, dict) or data.get("tag_name") != tag
                or data.get("draft") is not False):
            return tag, None
        stamp = dt.datetime.fromisoformat(data["published_at"])
        if not stamp.tzinfo or stamp > now:
            return tag, None
        return tag, stamp.astimezone(dt.timezone.utc)
    except (OSError, KeyError, ValueError, TypeError):
        # Do not suppress complete expansions when release metadata is unavailable.
        return tag, None


def detection_summary(report: Mapping[str, Any]) -> str:
    """Keep batch thresholds distinct from individual set counts in Actions."""
    ready, deferred = report["ready_sets"], report["deferred_sets"]
    reviews = report.get("identity_reviews", [])
    aliases = report.get("matched_aliases", {})
    lines = [
        f"### Upstream Detection: `{report['game']}`",
        f"Ready: {len(ready)} | Deferred: {len(deferred)} | Candidate AMBER flags: {len(report['amber_reasons'])}",
        f"Existing cards with recoverable artwork: {len(report.get('embedding_retries', {}))}",
        f"Numbering aliases matched: {sum(map(len, aliases.values()))} | AMBER identity holds (excluded): {len(reviews)}",
    ]
    if "live_tag" in report:
        tag = report["live_tag"]
        if report["published_at"]:
            lines.append(f"Published `{tag}` at {report['published_at']} · "
                         f"72h cooldown {report['cooldown_status']} (UTC)")
        else:
            lines.append(f"Publication time unavailable for `{tag}`. Timed batches are on hold.")
    repairs = report.get("gallery_repairs", [])
    if repairs:
        lines.append("DB repairs reusing existing gallery rows: " + ", ".join(repairs))
    batch = next((e for e in ready + deferred if "volume_eligible_batch" in e), None)
    if batch:
        lines.append(f"Expedited batch: {batch['volume_eligible_batch']}/{VOLUME_THRESHOLD} eligible "
                     f"({VOLUME_COOLDOWN // dt.timedelta(hours=1)}h cooldown)")
    for sid, ids in sorted(aliases.items()):
        lines.append(f"- `{sid}` — existing numbering aliases: {len(ids)}")
    for item in reviews:
        lines.append(f"- AMBER identity review `{item['set_id']}-{item['number']}` "
                     f"({item['reason']}, {item['existing_id'] or 'set held'})")
    for item in report["amber_reasons"]:
        lines.append(f"- AMBER `{item.get('remote_set_id', '?')}` {item['reason']}")
    for status, entries in (("READY", ready), ("DEFERRED", deferred)):
        for entry in entries:
            sid = entry.get("set_id", entry.get("remote_set_id", "?"))
            count = entry.get("new_cards_count")
            if count is None and status == "READY":
                count = entry.get("scannable_cards", entry.get("card_count"))
            additions = f" — {count} new" if count is not None else ""
            lines.append(f"- {status} `{sid}`{additions} {entry.get('reason', '')}")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        adapter = ADAPTER_REGISTRY[args.game]()
        now = dt.datetime.now(dt.timezone.utc)
        if args.today:
            now = dt.datetime.fromisoformat(args.today)
            if not now.tzinfo:
                now = now.replace(tzinfo=dt.timezone.utc)
        now = now.astimezone(dt.timezone.utc)
        today = now.date()
        last_pub = parse_iso_date(args.last_publish_date)
        published = dt.datetime.fromisoformat(args.last_publish_date) if args.last_publish_date else None
        if args.release_clock:
            live_tag, published = publication_clock(args.game, *args.release_clock, now)
        if published and published.tzinfo:
            published = published.astimezone(dt.timezone.utc)
            last_pub = published.date()
        baseline_horizon = parse_iso_date(args.baseline_horizon) or dt.date.fromisoformat(DEFAULT_BASELINE_HORIZON)
        registry = tcgdex_puller.load_pack_registry(args.registry) if args.registry and args.registry.is_file() else {}
        backlog = (
            json.loads(args.pending_backlog.read_text(encoding="utf-8"))
            if args.pending_backlog and args.pending_backlog.is_file()
            else {}
        )
        existing_names: dict[str, str] = {}
        ctx = DetectionContext(
            today=today,
            missing_embeddings=json.loads(args.missing_embeddings.read_bytes()) if args.missing_embeddings else {},
            existing_sets=load_existing_set_counts(args.cache_dir),
            existing_card_ids=load_existing_set_card_ids(args.cache_dir, existing_names if args.game == "pokemon" else None),
            existing_names=existing_names,
            last_publish_date=last_pub, last_publish_at=published, now=now,
            gallery_only=json.loads(args.gallery_only.read_bytes()) if args.gallery_only else {},
            coalesce_days=max(1, args.coalesce_days),
            baseline_horizon=baseline_horizon,
            min_full_set_cards=max(1, args.min_full_set_cards),
            min_promo_cards=max(1, args.min_promo_cards),
            registry=registry,
            pending_backlog=backlog,
            image_probe=None if args.offline_fixtures else default_image_probe,
            scryfall_bulk_cache=args.scryfall_bulk_cache,
            scryfall_sets_cache=args.scryfall_sets_cache,
        )
        fetcher = (
            load_offline_fixture_fetcher(args.offline_fixtures)
            if args.offline_fixtures
            else default_http_get_json
        )
        result = adapter.detect(ctx, fetcher)
        if args.write_backlog is not None:
            args.write_backlog.parent.mkdir(parents=True, exist_ok=True)
            args.write_backlog.write_text(
                json.dumps(result.backlog_updates, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        payload = result.to_dict()
        if args.release_clock:
            payload["live_tag"] = live_tag
            payload["published_at"] = published.isoformat() if published else None
            if published:
                expires = published + VOLUME_COOLDOWN
                payload["cooldown_status"] = "elapsed" if expires <= now else f"ends {expires.isoformat()}"
        if args.summary:
            with args.summary.open("a", encoding="utf-8") as summary:
                print(detection_summary(payload), file=summary)
        encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        return 0
    except (DetectorError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"DETECTOR BLOCKED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
