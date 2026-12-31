#!/usr/bin/env python3
"""Pluggable upstream full-set update detector for Miror Content Builder CI.

Implements the **Full-Set Readiness Policy** (no partial spoiler-trickle pack churn):
  - ``ScryfallAdapter`` (``mtg``):
      * Polls ``https://api.scryfall.com/sets`` (``digital == false``, ``card_count > 0``).
      * Only marks a new expansion/supplemental set ready when complete:
        (``released_at <= today`` OR paper-EN scannable cards >= ``printed_size``),
        with 100% image coverage across playable cards (excluding recorded
        ``catalog_only_card_ids`` like ``astx``/``amh2`` and non-EN-only sets).
      * Open-ended year-long promo/token sets without ``printed_size`` coalesce until
        ``>= 14`` days since last publish (or piggyback onto a ready full set), and
        only pull cards with ``released_at <= today`` and available images.
  - ``TcgdexAdapter`` (``pokemon``):
      * Polls ``https://api.tcgdex.net/v2/en/sets`` + set details.
      * Excludes Pocket sets dynamically (``serie.id == "tcgp"`` or ``POCKET_SETS``).
      * Evaluates ``subsumed_sets`` (e.g. ``rc``->``g1``, ``exu``->``ex10``,
        ``cel25cc``->``cel25c``) against their parent sets.
      * **Never auto-mints hyphenated local set IDs**: unknown irregular/hyphenated
        remote set IDs are routed to ``amber_reasons`` for human review.
      * Checks full-set scannable readiness across TCGdex + Scrydex fallback
        (``scannable_cards >= cardCount.official`` OR ``releaseDate <= today`` with
        full main-set images).
      * Coalesces open-ended promo trickles (``svp``, ``mep``) + ``pending_backlog.json``
        retries on a 14-day window (or alongside a ready full set).

Supports ``--offline-fixtures`` and mock transport injection for deterministic tests.
"""

from __future__ import annotations

import abc
import argparse
import datetime as dt
import gzip
import json
import re
import sys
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

import pull_tcgdex_set as tcgdex_puller  # noqa: E402

DEFAULT_REGISTRY_PATH = SCRIPT_DIR / "data" / "pack_identity_registry.json"
DEFAULT_COALESCE_DAYS = 14
USER_AGENT = "MirorContentBuilder/1.0 (+https://github.com/MilkSR/Miror)"

POCKET_SETS = frozenset({
    "a1", "a1a", "a2", "a2a", "a2b", "a3", "a3a", "a3b",
    "a4", "a4a", "a4b", "b1", "b1a", "b2", "b2a", "b2b",
    "p-a", "p-b",
})
POKEMON_OPEN_ENDED_PROMO_SETS = frozenset({"svp", "mep", "swshp", "smp", "xyp", "bwp", "dpp", "hsp", "np", "basep"})
MTG_OPEN_ENDED_SET_TYPES = frozenset({"promo", "token", "memorabilia"})
DEFAULT_CATALOG_ONLY_SETS = frozenset({"astx", "amh2"})

_IRREGULAR_SET_ID_RE = re.compile(r"-")
_ALLOWED_DETECTOR_HOSTS = frozenset({
    "api.scryfall.com",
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


def default_http_get_json(url: str, *, timeout: float = 30.0, retries: int = 4) -> Any:
    global _LAST_SCRYFALL_CALL
    _validate_url(url)
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        if host == "api.scryfall.com":
            with _SCRYFALL_RATE_LOCK:
                wait = (_LAST_SCRYFALL_CALL + 0.115) - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                _LAST_SCRYFALL_CALL = time.monotonic()
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            if exc.code == 429 or 500 <= exc.code < 600:
                if attempt + 1 < retries:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    try:
                        delay = max(1.0, float(retry_after)) if retry_after else 0.75 * (2**attempt)
                    except (TypeError, ValueError):
                        delay = 0.75 * (2**attempt)
                    time.sleep(min(delay, 10.0))
                    continue
            raise last_exc from exc
    if last_exc is not None:
        raise last_exc
    raise DetectorError(f"Request failed for {url}")


def _is_http_404(exc: BaseException) -> bool:
    return (isinstance(exc, DetectorHttpError) and exc.status == 404) or (
        isinstance(exc, urllib.error.HTTPError) and exc.code == 404
    )


@dataclass
class DetectionContext:
    today: dt.date
    existing_sets: Mapping[str, int] = field(default_factory=dict)  # set_id -> current card count
    last_publish_date: dt.date | None = None
    coalesce_days: int = DEFAULT_COALESCE_DAYS
    registry: Mapping[str, Any] = field(default_factory=dict)
    pending_backlog: Mapping[str, Any] = field(default_factory=dict)
    catalog_only_card_ids: frozenset[str] = field(default_factory=frozenset)
    non_en_only_sets: frozenset[str] = field(default_factory=frozenset)
    known_catalog_only_sets: frozenset[str] = field(default_factory=lambda: DEFAULT_CATALOG_ONLY_SETS)
    image_probe: Callable[[str], bool] | None = None

    @property
    def days_since_last_publish(self) -> int:
        if self.last_publish_date is None:
            return self.coalesce_days
        return max(0, (self.today - self.last_publish_date).days)


@dataclass
class DetectionResult:
    game: str
    ready_sets: list[dict[str, Any]] = field(default_factory=list)
    deferred_sets: list[dict[str, Any]] = field(default_factory=list)
    amber_reasons: list[dict[str, Any]] = field(default_factory=list)
    backlog_updates: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": 1,
            "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "game": self.game,
            "ready_sets": self.ready_sets,
            "deferred_sets": self.deferred_sets,
            "amber_reasons": self.amber_reasons,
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


class ScryfallAdapter(UpstreamAdapter):
    game_id = "mtg"
    SETS_URL = "https://api.scryfall.com/sets"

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

    @staticmethod
    def _has_image(card: Mapping[str, Any]) -> bool:
        image_status = str(card.get("image_status") or "").strip().lower()
        if image_status in {"missing", "placeholder"}:
            return False
        uris = card.get("image_uris")
        if isinstance(uris, Mapping):
            url = uris.get("normal") or uris.get("large") or uris.get("small")
            if isinstance(url, str) and url.strip() and "placeholder" not in url.lower():
                return True
        faces = card.get("card_faces")
        if isinstance(faces, list) and faces:
            f0 = faces[0]
            if isinstance(f0, Mapping):
                f_uris = f0.get("image_uris")
                if isinstance(f_uris, Mapping):
                    furl = f_uris.get("normal") or f_uris.get("large") or f_uris.get("small")
                    if isinstance(furl, str) and furl.strip() and "placeholder" not in furl.lower():
                        return True
        return False

    def detect(
        self,
        ctx: DetectionContext,
        fetch_json: Callable[[str], Any],
    ) -> DetectionResult:
        result = DetectionResult(game=self.game_id)
        payload = fetch_json(self.SETS_URL)
        rows = payload.get("data") if isinstance(payload, Mapping) else payload
        if not isinstance(rows, list):
            raise DetectorError("Scryfall /sets response did not contain a list")

        ready_full_sets: list[dict[str, Any]] = []
        open_ended_candidates: list[dict[str, Any]] = []

        for meta in rows:
            if not isinstance(meta, Mapping):
                continue
            code = str(meta.get("code") or "").strip().lower()
            if not code or meta.get("digital"):
                continue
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
            is_open_ended = printed_size is None and set_type in MTG_OPEN_ENDED_SET_TYPES

            # Already complete in local catalog and no growth
            if existing_count is not None and not is_open_ended and existing_count >= card_count:
                continue
            if existing_count is not None and is_open_ended and existing_count >= card_count:
                continue

            # Exclude known catalog-only sets from blocking readiness checks
            if code in ctx.known_catalog_only_sets:
                result.deferred_sets.append({
                    "set_id": code,
                    "reason": "known_catalog_only_set",
                    "card_count": card_count,
                })
                continue

            if is_open_ended:
                open_ended_candidates.append({
                    "set_id": code,
                    "name": str(meta.get("name") or code.upper()),
                    "set_type": set_type,
                    "released_at": meta.get("released_at"),
                    "card_count": card_count,
                    "existing_count": existing_count or 0,
                    "is_open_ended": True,
                })
                continue

            # New or growing expansion/supplemental set: enforce Full-Set Readiness Policy.
            date_ready = released_at is not None and released_at <= ctx.today
            cards = self._playable_cards_for_set(code, fetch_json)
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
                if f"mtg:{code}-{str(c.get('collector_number') or '').strip().lower()}" not in ctx.catalog_only_card_ids
            ]
            missing_imgs = [
                str(c.get("collector_number") or c.get("name") or "?")
                for c in scannable_candidates
                if not self._has_image(c)
            ]
            size_ready = (
                (len(scannable_candidates) >= printed_size)
                if printed_size is not None
                else (len(scannable_candidates) >= card_count)
            )
            images_complete = len(missing_imgs) == 0

            # Require FULL set completeness (never mark a 1/100 partial spoiler set ready even if released_at <= today).
            if size_ready and images_complete:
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

        # Open-ended promo/token sets: coalesce until >= coalesce_days OR piggyback onto a ready full set.
        can_flush_open_ended = bool(ready_full_sets) or (ctx.days_since_last_publish >= ctx.coalesce_days)
        for cand in open_ended_candidates:
            code = cand["set_id"]
            if can_flush_open_ended:
                result.ready_sets.append({
                    **cand,
                    "filter_released_le": ctx.today.isoformat(),
                    "require_images": True,
                    "reason": "piggyback_on_full_set" if ready_full_sets else f"coalesce_window_{ctx.coalesce_days}d",
                })
            else:
                result.deferred_sets.append({
                    **cand,
                    "days_since_last_publish": ctx.days_since_last_publish,
                    "coalesce_days": ctx.coalesce_days,
                    "reason": f"coalescing_open_ended ({ctx.days_since_last_publish}/{ctx.coalesce_days}d)",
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
            if not mapped_locals:
                # Never auto-mint hyphenated local set IDs! Route irregular/unknown codes to AMBER.
                normalized = tcgdex_puller.normalize_local_set_id(remote_id)
                if _IRREGULAR_SET_ID_RE.search(remote_id) or _IRREGULAR_SET_ID_RE.search(normalized):
                    result.amber_reasons.append({
                        "remote_set_id": remote_id,
                        "reason": "unmapped_hyphenated_set_id_requires_human_registry_entry",
                        "name": str(detail.get("name") or remote_id),
                    })
                    continue
                local_id = normalized
                is_mapped = False
            else:
                local_id = mapped_locals[0]
                is_mapped = True

            card_stubs = detail.get("cards") if isinstance(detail.get("cards"), list) else []
            counts = detail.get("cardCount") if isinstance(detail.get("cardCount"), Mapping) else {}
            official_count = int(counts.get("official") or 0)
            total_count = int(counts.get("total") or len(card_stubs))
            release_date = parse_iso_date(detail.get("releaseDate"))
            existing_count = ctx.existing_sets.get(local_id)

            is_open_ended = local_id.lower() in POKEMON_OPEN_ENDED_PROMO_SETS or remote_id.lower() in POKEMON_OPEN_ENDED_PROMO_SETS

            if existing_count is not None and not is_open_ended and existing_count >= max(official_count, total_count, len(card_stubs)):
                continue

            # Count scannable cards via TCGdex image OR Scrydex fallback mapping
            scannable_count = 0
            tcgdex_image_count = 0
            scrydex_fallback_count = 0
            missing_image_cards: list[str] = []

            for cstub in card_stubs:
                if not isinstance(cstub, Mapping):
                    continue
                raw_local = str(cstub.get("localId") or "").strip()
                norm_num = tcgdex_puller.local_number(raw_local)
                cid = f"{local_id}-{norm_num}"
                raw_img = str(cstub.get("image") or "").strip()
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
                    else:
                        missing_image_cards.append(cid)

            if is_open_ended:
                if existing_count is None or scannable_count > existing_count or local_id in prev_pending_set:
                    open_ended_candidates.append({
                        "set_id": local_id,
                        "remote_set_id": remote_id,
                        "name": str(detail.get("name") or local_id),
                        "is_open_ended": True,
                        "scannable_cards": scannable_count,
                        "tcgdex_images": tcgdex_image_count,
                        "scrydex_fallback": scrydex_fallback_count,
                        "existing_count": existing_count or 0,
                    })
                continue

            official_target = official_count if official_count > 0 else len(card_stubs)
            count_ready = official_target > 0 and scannable_count >= official_target
            images_complete = len(missing_image_cards) == 0

            # Require FULL set completeness (never mark a 1/100 partial set ready solely on releaseDate <= today).
            if count_ready and images_complete and len(card_stubs) > 0:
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
                reasons: list[str] = []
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
                    "scannable_cards": scannable_count,
                    "missing_images": missing_image_cards[:20],
                    "reason": "; ".join(reasons),
                })
                backlog_pending_retries.append(local_id)

        result.ready_sets.extend(ready_full_sets)

        can_flush_open_ended = bool(ready_full_sets) or (ctx.days_since_last_publish >= ctx.coalesce_days)
        for cand in open_ended_candidates:
            if can_flush_open_ended:
                result.ready_sets.append({
                    **cand,
                    "reason": "piggyback_on_full_set" if ready_full_sets else f"coalesce_window_{ctx.coalesce_days}d",
                })
            else:
                result.deferred_sets.append({
                    **cand,
                    "days_since_last_publish": ctx.days_since_last_publish,
                    "coalesce_days": ctx.coalesce_days,
                    "reason": f"coalescing_open_ended ({ctx.days_since_last_publish}/{ctx.coalesce_days}d)",
                })
                backlog_pending_retries.append(cand["set_id"])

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


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Detect upstream full-set content updates under the Full-Set Readiness Policy.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--game", required=True, choices=sorted(ADAPTER_REGISTRY), help="Target game pack id")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY_PATH, help="Path to pack_identity_registry.json")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Existing local _cache dir for card counts")
    parser.add_argument("--pending-backlog", type=Path, default=None, help="Path to pending_backlog.json")
    parser.add_argument("--last-publish-date", default=None, help="ISO date YYYY-MM-DD of last published pack")
    parser.add_argument("--today", default=None, help="Override current ISO date YYYY-MM-DD (for deterministic runs)")
    parser.add_argument("--coalesce-days", type=int, default=DEFAULT_COALESCE_DAYS)
    parser.add_argument("--offline-fixtures", type=Path, default=None, help="JSON map of URL -> response for offline testing")
    parser.add_argument("--output", type=Path, default=None, help="Write JSON detection report to path")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        adapter = ADAPTER_REGISTRY[args.game]()
        today = parse_iso_date(args.today) or dt.date.today()
        last_pub = parse_iso_date(args.last_publish_date)
        registry = tcgdex_puller.load_pack_registry(args.registry) if args.registry and args.registry.is_file() else {}
        backlog = (
            json.loads(args.pending_backlog.read_text(encoding="utf-8"))
            if args.pending_backlog and args.pending_backlog.is_file()
            else {}
        )
        ctx = DetectionContext(
            today=today,
            existing_sets=load_existing_set_counts(args.cache_dir),
            last_publish_date=last_pub,
            coalesce_days=max(1, args.coalesce_days),
            registry=registry,
            pending_backlog=backlog,
        )
        fetcher = (
            load_offline_fixture_fetcher(args.offline_fixtures)
            if args.offline_fixtures
            else default_http_get_json
        )
        result = adapter.detect(ctx, fetcher)
        payload = result.to_dict()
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
