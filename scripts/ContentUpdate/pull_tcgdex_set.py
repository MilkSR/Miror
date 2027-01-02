#!/usr/bin/env python3
"""Pull one TCGdex set into Miror's canonical source/cache layout.

The output deliberately remains compatible with Miror's historical V2 database
inputs:

    <data-root>/<local-id>_<set-name>/*.json
    <data-root>/<local-id>_<set-name>/images/*.png
    <data-root>/_cache/<local-id>.json

Each card retains the legacy ``tcgplayer`` and ``cardmarket`` objects used for
flat prices.  It additionally contains ``pricingJson`` in the normalized shape
stored by current Miror databases, allowing the database builder to preserve
rich pricing without a second network repair pass.

Network responses and published files are written atomically.  A failed pull
never replaces the aggregate cache.  Cached API responses may be used as a
fallback, or exclusively with ``--offline``.
"""

from __future__ import annotations

import argparse
import copy
import concurrent.futures
import datetime as dt
import email.utils
import hashlib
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = Path(
    os.environ.get(
        "MIROR_CARD_DATA_ROOT",
        r"D:\Selenite TCG Scanner\data\originals\en",
    )
)
DEFAULT_SET_MAP = (
    REPO_ROOT
    / "scripts"
    / "ContentUpdate"
    / "data"
    / "pack_identity_registry.json"
)
DEFAULT_API_BASE = "https://api.tcgdex.net/v2/en"
TCGDEX_ALLOWED_HOSTS = frozenset({
    "api.tcgdex.net",
    "assets.tcgdex.net",
    "images.scrydex.com",
})
TCGDEX_ASSET_HOSTS = frozenset({"assets.tcgdex.net"})
SCRYDEX_IMAGE_HOST = "images.scrydex.com"
MAX_RESPONSE_BYTES = 25 * 1024 * 1024  # 25 MiB
MIN_IMAGE_WIDTH = 180
MIN_IMAGE_HEIGHT = 250
PORTRAIT_ASPECT_MIN = 0.58
PORTRAIT_ASPECT_MAX = 0.82
MIN_IMAGE_STDDEV = 8.0
MIN_IMAGE_ENTROPY_BITS = 2.0
USER_AGENT = "MirorContentBuilder/1.0 (+https://github.com/MilkSR/Miror)"
PULL_REPORT_DIR = "_pull_reports"
PULL_REPORT_SCHEMA_VERSION = 1

DEFAULT_CLASSIC_30TH_SCRYDEX_NUMBERS: dict[str, str] = {
    "1": "4", "2": "5", "3": "11", "4": "11g", "5": "18", "6": "19",
    "7": "25", "8": "33", "9": "41", "10": "43", "11": "47", "12": "50",
    "13": "57", "14": "58", "15": "69", "16": "85", "17": "89", "18": "94",
    "19": "99", "20": "100", "21": "101", "22": "106p", "23": "106m",
    "24": "106", "25": "108", "26": "114", "27": "123", "28": "138",
    "29": "149", "30": "203",
}
DEFAULT_REMOTE_SET_ALIASES: dict[str, str] = {
    "lc": "base6", "bog": "bp", "fut2020": "fut20", "hgssp": "hsp", "exu": "ex10",
    "2011bw": "mcd11", "2012bw": "mcd12", "2014xy": "mcd14", "2015xy": "mcd15",
    "2016xy": "mcd16", "2017sm": "mcd17", "2018sm": "mcd18", "2019sm": "mcd19",
    "2021swsh": "mcd21", "2022swsh": "mcd22", "sv10.5w": "rsv10pt5", "sv10.5b": "zsv10pt5",
    "sm3.5": "sm35", "sm7.5": "sm75", "swsh3.5": "swsh35", "swsh4.5": "swsh45",
    "swsh4.5sv": "swsh45sv", "swsh10.5": "pgo", "swsh9.5tg": "swsh9tg",
    "swsh10.5tg": "swsh10tg", "swsh11.5tg": "swsh11tg", "swsh12.5tg": "swsh12tg",
    "tk-ex-latia": "tk1a", "tk-ex-latio": "tk1b", "tk-ex-p": "tk2a", "tk-ex-m": "tk2b",
    "30th-c": "30thc",
}
DEFAULT_LOCAL_TO_SCRYDEX_SET: dict[str, str] = {
    "30th": "me55",
    "30thc": "me55c",
}
DEFAULT_SCRYDEX_CARD_OVERRIDES: dict[str, str] = {
    "basep-54": "miscp-1",
}
_PADDED_SET_RE = re.compile(r"^(sv|me|swsh)0+(?=[0-9])")
_PADDED_NUMBER_RE = re.compile(r"^0+(?=[0-9])")
_SCRYDEX_SET_CODE_RE = re.compile(r"^[a-z0-9]+(?:\.[0-9]+[a-z]*)?$")
_SCRYDEX_CARD_NUM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

MERGE_EVENT_KEYS = (
    "fields_filled",
    "values_corrected",
    "nested_enriched",
    "sparse_ignored",
    "stale_ignored",
    "conflicts",
    "source_reconciled",
    "local_only_cards",
)

STRUCTURED_LIST_KEYS: dict[str, tuple[str, ...]] = {
    "abilities": ("name",),
    "attacks": ("name",),
    "weaknesses": ("type",),
    "variants": ("key",),
    "variantsDetailed": ("variantId",),
}
UNION_SAFE_STRUCTURED_LISTS = {"variants", "variantsDetailed"}

TCGPLAYER_VARIANT_PRIORITY = (
    "normal",
    "holofoil",
    "reverse-holofoil",
    "reverseHolofoil",
    "reverse",
    "1st-edition-holofoil",
    "firstEditionHolofoil",
    "1st-edition",
    "firstEdition",
    "unlimited-holofoil",
    "unlimitedHolofoil",
    "unlimited",
)


class PullError(RuntimeError):
    """A fail-closed content-pull error."""


def default_http_cache_for_data_root(data_root: Path) -> Path:
    """Return the canonical raw-response cache for a Selenite catalog root."""
    try:
        return data_root.resolve().parents[1] / "_tcgdex_http_cache"
    except IndexError:
        return data_root.resolve().parent / "_tcgdex_http_cache"


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False
        ) as handle:
            temp_name = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass


def atomic_write_json(path: Path, value: Any, *, indent: int | None = 2) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"))
    atomic_write_bytes(path, (text + "\n").encode("utf-8"))


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def sanitize_filename(value: str) -> str:
    value = str(value).replace("/", "_").replace("\\", "_").replace(":", "_")
    value = "".join(char for char in value if char.isalnum() or char in " ._-").strip(" .")
    return value or "unnamed"


def encode_filename_id_token(value: str) -> str:
    out: list[str] = []
    for ch in str(value):
        if ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "._-":
            out.append(ch)
        else:
            out.append(f"~u{ord(ch):x}~")
    return "".join(out) or "unnamed"


def _http_cache_filename(raw_id: str) -> str:
    digest = hashlib.sha256(str(raw_id).encode("utf-8")).hexdigest()[:12]
    return f"{sanitize_filename(raw_id)}_{digest}.json"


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


def local_number(value: Any) -> str:
    raw = str(value or "").strip()
    if raw.isdigit():
        return raw.lstrip("0") or "0"
    return raw


# Reviewed exceptions from the published catalog. Never strip padding from
# arbitrary prefixed numbers (TG01, SV001, SWSH001, etc.).
_NUMBER_ALIASES = {
    "ecard2": {f"H0{i}": f"H{i}" for i in range(1, 10)},
    "ecard3": {f"H0{i}": f"H{i}" for i in range(1, 10)},
    "bwp": {"BW04": "BW004", "BW05": "BW005"},
}


def miror_number(set_id: str, value: Any) -> str:
    number = local_number(value)
    return _NUMBER_ALIASES.get(set_id, {}).get(number, number)


def identity_holds(set_id, stubs, existing, existing_names):
    """Return raw local numbers requiring review. Never guess which variant
    inherits a collection ID. Ordinary variants alongside their base are valid.
    """
    numbers = {local_number(row.get("localId")) for row in stubs if isinstance(row, Mapping)}
    padded = {}
    for cid in existing:
        match = re.fullmatch(r"([A-Za-z]+)([0-9]+)", cid.removeprefix(set_id + "-"))
        if match:
            padded[(match[1], local_number(match[2]))] = cid
    holds = {}
    for row in stubs:
        if not isinstance(row, Mapping):
            continue
        raw = local_number(row.get("localId"))
        number = miror_number(set_id, raw)
        cid = f"{set_id}-{number}"
        if number != raw and cid in existing:
            name = existing_names.get(cid)
            if f"{set_id}-{raw}" in existing or not name or name != row.get("name"):
                holds[raw] = ("alias_conflict", cid)
            continue
        if cid in existing:
            continue
        split = re.fullmatch(r"([A-Za-z]*[0-9]+)[A-Za-z]", raw)
        if split:
            base_local = local_number(split[1])
            base_miror = miror_number(set_id, base_local)
            if base_local not in numbers and f"{set_id}-{base_miror}" in existing:
                holds[raw] = ("split_variant", f"{set_id}-{base_miror}")
        prefix = re.fullmatch(r"([A-Za-z]+)([0-9]+)", number)
        if prefix:
            other = padded.get((prefix[1], local_number(prefix[2])))
            if other:
                holds[raw] = ("unreviewed_padding", other)
    return holds


def natural_key(value: Any) -> tuple[tuple[int, Any], ...]:
    parts = re.split(r"(\d+)", str(value or ""))
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold()) for part in parts)


def first_not_none(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def format_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.strftime("%Y/%m/%d")
    except ValueError:
        return text.replace("-", "/")


def get_series_id(value: Mapping[str, Any]) -> str | None:
    series = value.get("serie") or value.get("series")
    if isinstance(series, Mapping):
        result = series.get("id")
    else:
        result = series
    return str(result) if result else None


def get_series_name(value: Mapping[str, Any]) -> str:
    series = value.get("serie") or value.get("series")
    if isinstance(series, Mapping):
        return str(series.get("name") or "")
    return str(series or "")


def normalize_local_set_id(remote_set_id: str) -> str:
    match = re.fullmatch(r"([A-Za-z]+)0+(\d.*)", remote_set_id)
    return f"{match.group(1)}{match.group(2)}" if match else remote_set_id


def validate_local_set_id(value: str) -> str:
    """Return a filesystem-safe canonical local set id.

    The id becomes both a cache filename and part of every card id.  Treat it
    as data, never as a path: accepting separators or dot components here
    would allow a mistyped CLI value to escape ``_cache``.
    """
    candidate = value.strip()
    if (
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", candidate)
        or ".." in candidate
    ):
        raise PullError(
            "local set id must contain only ASCII letters, digits, '-' or an internal '.', "
            f"must start/end with a letter or digit, and may not contain '..': {value!r}"
        )
    return candidate


def load_pack_registry(path: Path) -> dict[str, Any]:
    """Load either a structured pack_identity_registry.json or legacy flat set_id_map.json."""
    empty: dict[str, Any] = {
        "schemaVersion": 1,
        "packId": "pokemon",
        "set_id_map": {},
        "deck_set_abbrev_map": {},
        "scrydex_aliases": {
            "remoteToLocalSet": dict(DEFAULT_REMOTE_SET_ALIASES),
            "localToScrydexSet": dict(DEFAULT_LOCAL_TO_SCRYDEX_SET),
            "cardOverrides": dict(DEFAULT_SCRYDEX_CARD_OVERRIDES),
            "numberMaps": {"30thc": dict(DEFAULT_CLASSIC_30TH_SCRYDEX_NUMBERS)},
        },
        "subsumed_sets": {},
    }
    if not path.exists():
        return empty
    value = load_json(path)
    if not isinstance(value, dict):
        raise PullError(f"Set map / registry must be a JSON object: {path}")
    # Structured registry format
    if "set_id_map" in value and isinstance(value["set_id_map"], dict):
        raw_map = value["set_id_map"]
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in raw_map.items()):
            raise PullError(f"Registry set_id_map must be a string-to-string object: {path}")
        deck_map = value.get("deck_set_abbrev_map")
        deck_map = dict(deck_map) if isinstance(deck_map, dict) else {}
        scrydex_raw = value.get("scrydex_aliases")
        scrydex_aliases = copy.deepcopy(scrydex_raw) if isinstance(scrydex_raw, dict) else copy.deepcopy(empty["scrydex_aliases"])
        subsumed_raw = value.get("subsumed_sets")
        subsumed_sets = copy.deepcopy(subsumed_raw) if isinstance(subsumed_raw, dict) else {}
        return {
            **value,
            "set_id_map": dict(raw_map),
            "deck_set_abbrev_map": deck_map,
            "scrydex_aliases": scrydex_aliases,
            "subsumed_sets": subsumed_sets,
        }
    # Legacy flat dict format
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise PullError(f"Set map must be a string-to-string JSON object: {path}")
    empty["set_id_map"] = dict(value)
    return empty


def load_set_map(path: Path) -> dict[str, str]:
    registry = load_pack_registry(path)
    return dict(registry["set_id_map"])


def resolve_set_ids(requested: str, explicit_local: str | None, set_map: Mapping[str, str]) -> tuple[str, str]:
    requested = requested.strip()
    if not requested:
        raise PullError("--set-id may not be empty")

    if explicit_local:
        local_id = validate_local_set_id(explicit_local)
        mapped = set_map.get(local_id)
        if requested in set_map:
            remote_id = set_map[requested]
        else:
            remote_id = requested
        if mapped and mapped.casefold() != remote_id.casefold():
            raise PullError(
                f"Set-map conflict: local {local_id!r} already maps to {mapped!r}, not {remote_id!r}"
            )
        reverse = sorted(
            candidate
            for candidate, mapped_remote in set_map.items()
            if mapped_remote.casefold() == remote_id.casefold()
        )
        if reverse and local_id not in reverse:
            raise PullError(
                f"Remote set {remote_id!r} already maps to canonical local id(s) {reverse}; "
                "refusing to create a parallel catalog namespace"
            )
        return local_id, remote_id

    if requested in set_map:
        return validate_local_set_id(requested), set_map[requested]

    candidates = sorted(local for local, remote in set_map.items() if remote == requested)
    if len(candidates) == 1:
        return validate_local_set_id(candidates[0]), requested
    if len(candidates) > 1:
        direct = next((candidate for candidate in candidates if candidate == requested), None)
        if direct:
            return validate_local_set_id(direct), requested
        raise PullError(
            f"Remote set {requested!r} maps to multiple local sets {candidates}; pass --local-set-id explicitly"
        )
    return validate_local_set_id(normalize_local_set_id(requested)), requested


class RequestLimiter:
    def __init__(self, interval_seconds: float) -> None:
        self.interval = max(0.0, interval_seconds)
        self._lock = threading.Lock()
        self._last_started = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            remaining = self.interval - (now - self._last_started)
            if remaining > 0:
                time.sleep(remaining)
            self._last_started = time.monotonic()


def validate_https_url(url: str, allowed_hosts: frozenset[str] = TCGDEX_ALLOWED_HOSTS) -> str:
    """Enforce strict HTTPS scheme and exact hostname allowlist."""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        raise PullError(f"Refusing non-HTTPS URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise PullError(f"Refusing URL with disallowed host {host!r}: {url!r}")
    if parsed.username or parsed.password:
        raise PullError(f"Refusing URL with embedded credentials: {url!r}")
    return url


class _AllowlistedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        super().__init__()
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> urllib.request.Request | None:
        validate_https_url(newurl, self.allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_capped_response(response: Any, max_bytes: int = MAX_RESPONSE_BYTES, url: str = "") -> bytes:
    chunks: list[bytes] = []
    total = 0
    content_length = response.headers.get("Content-Length") if getattr(response, "headers", None) else None
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise PullError(f"Response exceeds {max_bytes} byte cap ({content_length} bytes): {url}")
        except ValueError:
            pass
    while True:
        chunk = response.read(min(65536, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PullError(f"Response exceeds {max_bytes} byte cap: {url}")
        chunks.append(chunk)
    return b"".join(chunks)


class CachedHttpClient:
    def __init__(
        self,
        base_url: str,
        cache_root: Path,
        *,
        retries: int,
        timeout_seconds: float,
        request_interval: float,
        offline: bool,
        stale_fallback: bool,
        allowed_hosts: frozenset[str] = TCGDEX_ALLOWED_HOSTS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.cache_root = cache_root
        self.retries = max(1, retries)
        self.timeout_seconds = max(1.0, timeout_seconds)
        self.offline = offline
        self.stale_fallback = stale_fallback
        self.allowed_hosts = allowed_hosts
        self.max_response_bytes = max_response_bytes
        self.limiter = RequestLimiter(request_interval)
        self._opener = urllib.request.build_opener(_AllowlistedRedirectHandler(allowed_hosts))
        self._cache_state_lock = threading.Lock()
        self._used_cached_json = offline

    @property
    def used_cached_json(self) -> bool:
        with self._cache_state_lock:
            return self._used_cached_json

    def _mark_cached_json(self) -> None:
        with self._cache_state_lock:
            self._used_cached_json = True

    def _request(self, url: str) -> tuple[bytes, str]:
        validate_https_url(url, self.allowed_hosts)
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                self.limiter.wait()
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,image/*"})
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    final_url = response.geturl() or url
                    validate_https_url(final_url, self.allowed_hosts)
                    payload = _read_capped_response(response, self.max_response_bytes, final_url)
                    return payload, str(response.headers.get("Content-Type") or "")
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code == 404:
                    break
                if exc.code == 429:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    parsed_delay = parse_retry_after(retry_after, min_floor=1.0, max_ceiling=900.0)
                    delay = parsed_delay if parsed_delay is not None else min(900.0, 2.0 * (attempt + 1))
                elif 500 <= exc.code < 600:
                    delay = min(12.0, 0.75 * (2**attempt))
                else:
                    break
                time.sleep(delay)
            except PullError:
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                time.sleep(min(12.0, 0.75 * (2**attempt)))
        raise PullError(f"Request failed after {self.retries} attempt(s): {url} ({last_error})")

    def get_json(self, relative_path: str, cache_path: Path) -> dict[str, Any]:
        if self.offline:
            self._mark_cached_json()
            if not cache_path.exists():
                raise PullError(f"Offline cache miss: {cache_path}")
            value = load_json(cache_path)
            if not isinstance(value, dict):
                raise PullError(f"Cached response is not a JSON object: {cache_path}")
            return value

        url = f"{self.base_url}/{relative_path.lstrip('/')}"
        try:
            payload, _ = self._request(url)
            value = json.loads(payload.decode("utf-8-sig"))
            if not isinstance(value, dict):
                raise PullError(f"TCGdex returned a non-object for {url}")
            atomic_write_json(cache_path, value)
            return value
        except Exception as exc:
            if self.stale_fallback and cache_path.exists():
                print(f"WARNING: {exc}; using cached response {cache_path}", file=sys.stderr)
                value = load_json(cache_path)
                if isinstance(value, dict):
                    self._mark_cached_json()
                    return value
            raise

    def fetch_verified_image(self, urls: Sequence[str], *, strict_decode: bool = True) -> tuple[bytes, str, str] | None:
        """Probe candidate URLs in order and return (payload, winning_url, format_ext) or None."""
        if self.offline:
            return None
        for url in urls:
            try:
                validate_https_url(url, self.allowed_hosts)
                payload, content_type = self._request(url)
                if content_type and "image" not in content_type.casefold():
                    continue
                ok, reason = validate_card_image(payload, strict_decode=strict_decode)
                if not ok:
                    print(f"WARNING: rejected image from {url}: {reason}", file=sys.stderr)
                    continue
                return payload, url, image_format_from_bytes(payload)
            except PullError:
                continue
        return None

    def get_image(self, urls: Sequence[str], destination: Path) -> bool:
        if self.offline:
            return destination.exists() and valid_image_bytes(destination.read_bytes())
        fetched = self.fetch_verified_image(urls, strict_decode=True)
        if fetched is not None:
            payload, _url, _ext = fetched
            atomic_write_bytes(destination, payload)
            return True
        if destination.exists() and valid_image_bytes(destination.read_bytes()) and self.stale_fallback:
            print(f"WARNING: image refresh failed; retaining {destination}", file=sys.stderr)
            return True
        print(f"WARNING: no image candidate succeeded for {destination.name}", file=sys.stderr)
        return False


def image_format_from_bytes(payload: bytes) -> str:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return ".webp"
    return ".png"


def valid_image_bytes(payload: bytes) -> bool:
    if len(payload) < 256:
        return False
    return (
        payload.startswith(b"\x89PNG\r\n\x1a\n")
        or payload.startswith(b"\xff\xd8\xff")
        or (payload.startswith(b"RIFF") and payload[8:12] == b"WEBP")
    )


def validate_card_image(payload: bytes, *, strict_decode: bool = True) -> tuple[bool, str]:
    """Validate card scan image magic bytes, OpenCV RGB decode, portrait ratio, resolution, and entropy."""
    if len(payload) > MAX_RESPONSE_BYTES:
        return False, f"exceeds {MAX_RESPONSE_BYTES} byte cap"
    if not valid_image_bytes(payload):
        return False, "invalid image header or too small"
    if not strict_decode:
        return True, "ok"
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except ImportError:
        return True, "ok_no_cv2"
    buf = np.frombuffer(payload, dtype=np.uint8)
    decoded = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if decoded is None or decoded.ndim != 3 or decoded.shape[2] != 3:
        return False, "failed OpenCV RGB decode"
    height, width = decoded.shape[:2]
    if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
        return False, f"resolution too small ({width}x{height} < {MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT})"
    aspect = width / float(height)
    if not (PORTRAIT_ASPECT_MIN <= aspect <= PORTRAIT_ASPECT_MAX):
        return False, f"non-portrait aspect ratio ({aspect:.3f} outside {PORTRAIT_ASPECT_MIN}..{PORTRAIT_ASPECT_MAX})"
    gray = cv2.cvtColor(decoded, cv2.COLOR_BGR2GRAY)
    stddev = float(gray.std())
    if stddev < MIN_IMAGE_STDDEV:
        return False, f"low-contrast / blank placeholder image (stddev={stddev:.2f})"
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
    probs = hist[hist > 0] / max(float(gray.size), 1.0)
    entropy = float(-(probs * np.log2(probs)).sum())
    if entropy < MIN_IMAGE_ENTROPY_BITS:
        return False, f"low-entropy / blank placeholder image (entropy={entropy:.2f} bits)"
    return True, "ok"


def variant_label(key: str) -> str:
    labels = {
        "normal": "Non-Holo",
        "market": "Market",
        "holo": "Holo Foil",
        "holofoil": "Holo Foil",
        "reverse": "Reverse Holo",
        "reverse-holofoil": "Reverse Holo",
        "reverseHolofoil": "Reverse Holo",
        "1st-edition-holofoil": "1st Ed Holo",
        "firstEditionHolofoil": "1st Ed Holo",
        "1st-edition": "1st Edition",
        "firstEdition": "1st Edition",
        "unlimited-holofoil": "Unlimited Holo",
        "unlimitedHolofoil": "Unlimited Holo",
        "unlimited": "Unlimited",
    }
    return labels.get(key) or " ".join(part.capitalize() for part in key.replace("_", "-").split("-") if part)


def choose_metric(metrics: Mapping[str, Any], fields: Iterable[str]) -> tuple[str | None, float | None]:
    for field in fields:
        value = safe_float(metrics.get(field))
        if value is not None and value > 0:
            return field, value
    return None, None


def normalized_tcgplayer_variants(source: Mapping[str, Any]) -> list[dict[str, Any]]:
    metadata = {"url", "updated", "updatedAt", "unit"}
    ordered = [key for key in TCGPLAYER_VARIANT_PRIORITY if isinstance(source.get(key), Mapping)]
    ordered.extend(
        sorted(key for key, value in source.items() if key not in metadata and key not in ordered and isinstance(value, Mapping))
    )
    result: list[dict[str, Any]] = []
    display_fields = (
        "marketPrice", "market", "avg", "trend", "midPrice", "mid",
        "lowPrice", "low", "highPrice", "high", "directLowPrice", "directLow",
    )
    for key in ordered:
        raw = source.get(key)
        if not isinstance(raw, Mapping):
            continue
        metrics = {field: number for field, value in raw.items() if (number := safe_float(value)) is not None}
        display_field, display_price = choose_metric(metrics, display_fields)
        if display_price is None:
            continue
        result.append(
            {
                "key": key,
                "label": variant_label(key),
                "displayPrice": display_price,
                "displayField": display_field,
                "metrics": metrics,
            }
        )
    return result


def normalized_cardmarket_variants(source: Mapping[str, Any]) -> list[dict[str, Any]]:
    base_fields = ("avg", "trend", "avg30", "avg7", "avg1", "low")
    base_metrics = {field: number for field in base_fields if (number := safe_float(source.get(field))) is not None}
    result: list[dict[str, Any]] = []
    display_field, display_price = choose_metric(base_metrics, base_fields)
    if display_price is not None:
        result.append(
            {
                "key": "market",
                "label": "Market",
                "displayPrice": display_price,
                "displayField": display_field,
                "metrics": base_metrics,
            }
        )

    suffixes: dict[str, dict[str, float]] = {}
    for key, value in source.items():
        if "-" not in key:
            continue
        metric, suffix = key.split("-", 1)
        number = safe_float(value)
        if metric and suffix and number is not None:
            suffixes.setdefault(suffix, {})[metric] = number
    for suffix, metrics in sorted(suffixes.items()):
        display_field, display_price = choose_metric(metrics, base_fields)
        if display_price is None:
            continue
        result.append(
            {
                "key": suffix,
                "label": variant_label(suffix),
                "displayPrice": display_price,
                "displayField": display_field,
                "metrics": metrics,
            }
        )
    return result


def build_pricing_json(card: Mapping[str, Any], remote_card_id: str) -> dict[str, Any] | None:
    pricing = card.get("pricing")
    if not isinstance(pricing, Mapping):
        return None
    sources: dict[str, Any] = {}
    normalizers: tuple[tuple[str, Callable[[Mapping[str, Any]], list[dict[str, Any]]]], ...] = (
        ("tcgplayer", normalized_tcgplayer_variants),
        ("cardmarket", normalized_cardmarket_variants),
    )
    for source_key, normalizer in normalizers:
        source = pricing.get(source_key)
        if not isinstance(source, Mapping):
            continue
        variants = normalizer(source)
        if not variants:
            # A source shell with only unit/update metadata is not usable price
            # coverage and must not make --require-pricing pass.
            continue
        sources[source_key] = {
            "unit": source.get("unit"),
            "updated": source.get("updated") or source.get("updatedAt"),
            "variants": variants,
        }
    if not sources:
        return None
    result: dict[str, Any] = {
        "schemaVersion": 1,
        "remoteCardId": remote_card_id,
        "sources": sources,
    }
    if isinstance(card.get("variants"), Mapping):
        result["variantFlags"] = card["variants"]
    if card.get("variants_detailed") is not None:
        result["variantsDetailed"] = card["variants_detailed"]
    return result


def legacy_tcgplayer(card: Mapping[str, Any]) -> dict[str, Any]:
    pricing = card.get("pricing")
    source = pricing.get("tcgplayer") if isinstance(pricing, Mapping) else None
    if not isinstance(source, Mapping):
        source = card.get("tcgplayer")
    if not isinstance(source, Mapping):
        return {}

    prices: dict[str, Any] = {}
    product_id: Any = None
    for key, value in source.items():
        if key in {"updated", "updatedAt", "unit", "url"} or not isinstance(value, Mapping):
            continue
        if product_id is None:
            product_id = value.get("productId")
        prices[key] = {
            "low": first_not_none(value.get("lowPrice"), value.get("low")),
            "mid": first_not_none(value.get("midPrice"), value.get("mid")),
            "high": first_not_none(value.get("highPrice"), value.get("high")),
            "market": first_not_none(value.get("marketPrice"), value.get("market")),
            "directLow": first_not_none(value.get("directLowPrice"), value.get("directLow")),
        }
    return {
        "url": source.get("url") or "",
        "updatedAt": format_date(source.get("updated") or source.get("updatedAt")),
        "productId": product_id,
        "prices": prices,
    }


def legacy_cardmarket(card: Mapping[str, Any]) -> dict[str, Any]:
    pricing = card.get("pricing")
    source = pricing.get("cardmarket") if isinstance(pricing, Mapping) else None
    if not isinstance(source, Mapping):
        source = card.get("cardmarket")
    if not isinstance(source, Mapping):
        return {}
    legacy_prices = source.get("prices")
    if not isinstance(legacy_prices, Mapping):
        legacy_prices = {
            "averageSellPrice": source.get("avg"),
            "lowPrice": source.get("low"),
            "trendPrice": source.get("trend"),
            "avg1": source.get("avg1"),
            "avg7": source.get("avg7"),
            "avg30": source.get("avg30"),
        }
    return {
        "url": source.get("url") or "",
        "updatedAt": format_date(source.get("updated") or source.get("updatedAt")),
        "prices": dict(legacy_prices),
    }


def image_base(card: Mapping[str, Any], set_data: Mapping[str, Any], remote_set_id: str) -> str:
    """Return ONLY the API-provided card image base URL (never synthesize unverified URLs)."""
    direct = card.get("image")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    return ""


def probe_tcgdex_image_base(card: Mapping[str, Any], set_data: Mapping[str, Any], remote_set_id: str) -> str:
    """Return card.image if present, otherwise a candidate assets.tcgdex.net base solely for HTTP probing."""
    direct = image_base(card, set_data, remote_set_id)
    if direct:
        return direct
    series_id = get_series_id(card) or get_series_id(set_data)
    card_set = card.get("set")
    set_id = card_set.get("id") if isinstance(card_set, Mapping) else None
    set_id = set_id or remote_set_id
    raw_local_id = card.get("localId")
    if series_id and set_id and raw_local_id:
        return f"https://assets.tcgdex.net/en/{series_id}/{set_id}/{raw_local_id}"
    return ""


def image_candidates(base: str) -> list[str]:
    if not base:
        return []
    base = base.rstrip("/")
    if re.search(r"\.(?:png|jpe?g|webp)(?:\?.*)?$", base, re.IGNORECASE):
        return [base]
    return [f"{base}/high.png", f"{base}/high.jpg", f"{base}/high.webp", f"{base}/low.png", f"{base}/low.jpg"]


def scrydex_id_for_card(
    card_id: str,
    set_id: str | None = None,
    number: str | None = None,
    *,
    scrydex_aliases: Mapping[str, Any] | None = None,
) -> str | None:
    """Port of SeleniteAsyncImage.kt scrydexFallbackUrlForCard ID resolution."""
    raw_id = str(card_id or "").strip()
    if not raw_id:
        return None
    if ":" in raw_id:
        prefix, rest = raw_id.split(":", 1)
        if prefix.casefold() != "pokemon":
            return None
        raw_id = rest

    aliases = scrydex_aliases or {}
    remote_to_local = {
        **DEFAULT_REMOTE_SET_ALIASES,
        **(aliases.get("remoteToLocalSet") if isinstance(aliases.get("remoteToLocalSet"), Mapping) else {}),
    }
    local_to_scrydex = {
        **DEFAULT_LOCAL_TO_SCRYDEX_SET,
        **(aliases.get("localToScrydexSet") if isinstance(aliases.get("localToScrydexSet"), Mapping) else {}),
    }
    card_overrides = {
        **DEFAULT_SCRYDEX_CARD_OVERRIDES,
        **(aliases.get("cardOverrides") if isinstance(aliases.get("cardOverrides"), Mapping) else {}),
    }
    number_maps_raw = aliases.get("numberMaps") if isinstance(aliases.get("numberMaps"), Mapping) else {}
    classic_30th_map = {
        **DEFAULT_CLASSIC_30TH_SCRYDEX_NUMBERS,
        **(number_maps_raw.get("30thc") if isinstance(number_maps_raw.get("30thc"), Mapping) else {}),
    }

    extracted_set = (str(set_id).strip() if set_id else "") or (raw_id.split("-", 1)[0] if "-" in raw_id else raw_id)
    norm_set = _PADDED_SET_RE.sub(r"\1", extracted_set.lower())
    local_set = remote_to_local.get(norm_set, norm_set)
    if not _SCRYDEX_SET_CODE_RE.fullmatch(local_set):
        return None

    suffix = raw_id.split("-", 1)[1] if "-" in raw_id else ""
    if local_set == "cel25c" and "_" in suffix:
        raw_num = suffix
    elif number is not None and str(number).strip():
        raw_num = str(number).strip()
    else:
        raw_num = suffix
    num = _PADDED_NUMBER_RE.sub("", raw_num.strip())
    if not _SCRYDEX_CARD_NUM_RE.fullmatch(num):
        return None

    override_key = f"{local_set}-{num}"
    if override_key in card_overrides:
        return str(card_overrides[override_key])
    # Apply per-set numberMaps generically for any configured set (not just 30thc).
    if local_set in number_maps_raw and isinstance(number_maps_raw[local_set], Mapping):
        set_num_map = (
            {**DEFAULT_CLASSIC_30TH_SCRYDEX_NUMBERS, **number_maps_raw[local_set]}
            if local_set == "30thc"
            else number_maps_raw[local_set]
        )
        mapped_num = set_num_map.get(num)
        if not mapped_num:
            return None
        return f"{local_to_scrydex.get(local_set, local_set.replace('.', 'pt'))}-{mapped_num}"
    if local_set == "30thc":
        mapped_num = classic_30th_map.get(num)
        if not mapped_num:
            return None
        return f"{local_to_scrydex.get('30thc', 'me55c')}-{mapped_num}"
    if local_set in local_to_scrydex:
        return f"{local_to_scrydex[local_set]}-{num}"
    return f"{local_set.replace('.', 'pt')}-{num}"


def scrydex_image_candidates(
    card_id: str,
    set_id: str | None = None,
    number: str | None = None,
    *,
    scrydex_aliases: Mapping[str, Any] | None = None,
) -> tuple[str | None, list[str]]:
    """Return (scrydex_id, [large_url, small_url]) for a Pokemon card."""
    sid = scrydex_id_for_card(card_id, set_id=set_id, number=number, scrydex_aliases=scrydex_aliases)
    if not sid:
        return None, []
    return sid, [
        f"https://{SCRYDEX_IMAGE_HOST}/pokemon/{sid}/large",
        f"https://{SCRYDEX_IMAGE_HOST}/pokemon/{sid}/small",
    ]


def parse_deck_set_abbreviation(
    set_data: Mapping[str, Any],
    local_set_id: str,
    deck_set_abbrev_map: Mapping[str, str] | None = None,
) -> str:
    """Resolve deck abbreviation preserving curated registry overrides first."""
    if deck_set_abbrev_map and local_set_id in deck_set_abbrev_map:
        override = str(deck_set_abbrev_map[local_set_id] or "").strip()
        if override:
            return override
    abbrev = set_data.get("abbreviation")
    if isinstance(abbrev, Mapping):
        for key in ("official", "tcgOnline"):
            val = abbrev.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    elif isinstance(abbrev, str) and abbrev.strip():
        return abbrev.strip()
    abbrevs = set_data.get("abbreviations")
    if isinstance(abbrevs, Mapping):
        for key in ("official", "tcgOnline"):
            val = abbrevs.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _verified_tcgdex_display_urls(winning_url: str) -> tuple[str, str]:
    """Derive verified small/large TCGdex display URLs from the winning probed URL."""
    m = re.match(r"^(https://assets\.tcgdex\.net/.*?)/(high|low)\.(png|jpe?g|webp)(\?.*)?$", winning_url, re.IGNORECASE)
    if m:
        base, quality, ext, qs = m.groups()
        qs = qs or ""
        if quality.lower() == "high":
            return f"{base}/low.{ext}{qs}", f"{base}/high.{ext}{qs}"
        return winning_url, winning_url
    return winning_url, winning_url


def pricing_regression_ids(
    previous_cards: Sequence[Mapping[str, Any]],
    pulled_cards: Sequence[Mapping[str, Any]],
) -> tuple[str, ...]:
    previous_priced_ids = {
        str(card.get("id") or "")
        for card in previous_cards
        if has_normalized_pricing(card.get("pricingJson"))
    }
    pulled_priced_ids = {
        str(card.get("id") or "")
        for card in pulled_cards
        if has_normalized_pricing(card.get("pricingJson"))
    }
    return tuple(sorted(previous_priced_ids - pulled_priced_ids))


def pull_report_path(data_root: Path, local_set_id: str) -> Path:
    return data_root / PULL_REPORT_DIR / f"{local_set_id}.json"


def _is_sparse(value: Any) -> bool:
    return (
        value is None
        or (isinstance(value, str) and not value.strip())
        or (isinstance(value, Mapping) and not value)
        or (isinstance(value, (list, tuple)) and not value)
    )


def _json_token(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _path_child(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _parse_merge_timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
        for pattern in ("%Y/%m/%d %H:%M:%S UTC", "%Y/%m/%d"):
            try:
                parsed = dt.datetime.strptime(text, pattern).replace(tzinfo=dt.timezone.utc)
                break
            except ValueError:
                continue
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _mapping_update_timestamp(value: Mapping[str, Any]) -> dt.datetime | None:
    return _parse_merge_timestamp(value.get("updated") or value.get("updatedAt"))


def _new_merge_audit() -> dict[str, Any]:
    return {
        "schema_version": PULL_REPORT_SCHEMA_VERSION,
        **{key: [] for key in MERGE_EVENT_KEYS},
    }


def _audit_event(
    audit: dict[str, Any] | None,
    category: str,
    *,
    card_id: str,
    path: str,
    before: Any,
    incoming: Any,
    result: Any,
    reason: str,
) -> None:
    if audit is None:
        return
    events = audit.setdefault(category, [])
    if not isinstance(events, list):
        raise PullError(f"Internal merge audit category is not a list: {category}")
    events.append(
        {
            "id": card_id,
            "field": path or "$",
            "before": copy.deepcopy(before),
            "incoming": copy.deepcopy(incoming),
            "result": copy.deepcopy(result),
            "reason": reason,
        }
    )


def _structured_item_key(field: str, item: Any) -> tuple[str, ...] | None:
    if not isinstance(item, Mapping):
        return None
    keys = STRUCTURED_LIST_KEYS.get(field)
    if keys is None:
        return None
    values: list[str] = []
    for key in keys:
        value = item.get(key)
        if not isinstance(value, str) or not value.strip():
            return None
        values.append(value.strip().casefold())
    return tuple(values)


def _sequence_contains_all(existing: Sequence[Any], incoming: Sequence[Any]) -> bool:
    remaining: dict[str, int] = {}
    for item in incoming:
        token = _json_token(item)
        remaining[token] = remaining.get(token, 0) + 1
    for item in existing:
        token = _json_token(item)
        count = remaining.get(token, 0)
        if count <= 0:
            return False
        remaining[token] = count - 1
    return True


def _merge_structured_list(
    existing: list[Any],
    incoming: list[Any],
    *,
    field: str,
    path: str,
    card_id: str,
    audit: dict[str, Any] | None,
    accept_scalar_corrections: bool,
) -> list[Any]:
    existing_by_key: dict[tuple[str, ...], tuple[int, Mapping[str, Any]]] = {}
    incoming_by_key: dict[tuple[str, ...], tuple[int, Mapping[str, Any]]] = {}
    for label, values, destination in (
        ("existing", existing, existing_by_key),
        ("incoming", incoming, incoming_by_key),
    ):
        for index, item in enumerate(values):
            key = _structured_item_key(field, item)
            if key is None or key in destination:
                _audit_event(
                    audit,
                    "conflicts",
                    card_id=card_id,
                    path=path,
                    before=existing,
                    incoming=incoming,
                    result=existing,
                    reason=f"{label} structured list lacks unique stable keys; preserved existing value",
                )
                return copy.deepcopy(existing)
            destination[key] = (index, item)

    missing_existing = set(existing_by_key) - set(incoming_by_key)
    new_incoming = set(incoming_by_key) - set(existing_by_key)
    if (
        field not in UNION_SAFE_STRUCTURED_LISTS
        and missing_existing
        and new_incoming
    ):
        _audit_event(
            audit,
            "conflicts",
            card_id=card_id,
            path=path,
            before=existing,
            incoming=incoming,
            result=existing,
            reason=(
                "incoming semantic list simultaneously removes and adds keyed entries; "
                "preserved existing value for human resolution"
            ),
        )
        return copy.deepcopy(existing)

    output: list[Any] = []
    for item in existing:
        key = _structured_item_key(field, item)
        assert key is not None
        incoming_match = incoming_by_key.get(key)
        if incoming_match is None:
            output.append(copy.deepcopy(item))
            continue
        output.append(
            _merge_value(
                item,
                incoming_match[1],
                path=f"{path}[{_json_token(key)}]",
                card_id=card_id,
                audit=audit,
                accept_scalar_corrections=accept_scalar_corrections,
            )
        )
    for item in incoming:
        key = _structured_item_key(field, item)
        assert key is not None
        if key not in existing_by_key:
            output.append(copy.deepcopy(item))
            _audit_event(
                audit,
                "nested_enriched",
                card_id=card_id,
                path=path,
                before=existing,
                incoming=incoming,
                result=output,
                reason=f"appended new keyed {field} entry without removing existing entries",
            )
    return output


def _merge_list(
    existing: list[Any],
    incoming: list[Any],
    *,
    path: str,
    card_id: str,
    audit: dict[str, Any] | None,
    accept_scalar_corrections: bool,
) -> list[Any]:
    if existing == incoming:
        return copy.deepcopy(existing)
    if not incoming:
        _audit_event(
            audit,
            "sparse_ignored",
            card_id=card_id,
            path=path,
            before=existing,
            incoming=incoming,
            result=existing,
            reason="empty incoming array cannot replace populated existing data",
        )
        return copy.deepcopy(existing)
    if not existing:
        _audit_event(
            audit,
            "fields_filled",
            card_id=card_id,
            path=path,
            before=existing,
            incoming=incoming,
            result=incoming,
            reason="filled an empty array",
        )
        return copy.deepcopy(incoming)

    field = path.rsplit(".", 1)[-1].split("[", 1)[0]
    if field in STRUCTURED_LIST_KEYS:
        return _merge_structured_list(
            existing,
            incoming,
            field=field,
            path=path,
            card_id=card_id,
            audit=audit,
            accept_scalar_corrections=accept_scalar_corrections,
        )

    if _sequence_contains_all(existing, incoming):
        output = copy.deepcopy(existing)
        remaining: dict[str, int] = {}
        for item in existing:
            token = _json_token(item)
            remaining[token] = remaining.get(token, 0) + 1
        for item in incoming:
            token = _json_token(item)
            count = remaining.get(token, 0)
            if count:
                remaining[token] = count - 1
            else:
                output.append(copy.deepcopy(item))
        _audit_event(
            audit,
            "nested_enriched",
            card_id=card_id,
            path=path,
            before=existing,
            incoming=incoming,
            result=output,
            reason="accepted an array expansion while preserving existing order and members",
        )
        return output

    _audit_event(
        audit,
        "conflicts",
        card_id=card_id,
        path=path,
        before=existing,
        incoming=incoming,
        result=existing,
        reason="incoming array would shrink or replace populated members; preserved existing value",
    )
    return copy.deepcopy(existing)


def _merge_value(
    existing: Any,
    incoming: Any,
    *,
    path: str,
    card_id: str,
    audit: dict[str, Any] | None,
    accept_scalar_corrections: bool = False,
    scalar_correction_fields: frozenset[str] | None = None,
) -> Any:
    if existing == incoming:
        return copy.deepcopy(existing)
    if _is_sparse(incoming):
        if not _is_sparse(existing):
            _audit_event(
                audit,
                "sparse_ignored",
                card_id=card_id,
                path=path,
                before=existing,
                incoming=incoming,
                result=existing,
                reason="sparse incoming value cannot erase populated existing data",
            )
        return copy.deepcopy(existing)
    if _is_sparse(existing):
        _audit_event(
            audit,
            "fields_filled",
            card_id=card_id,
            path=path,
            before=existing,
            incoming=incoming,
            result=incoming,
            reason="filled missing or sparse existing data",
        )
        return copy.deepcopy(incoming)

    if isinstance(existing, Mapping) and isinstance(incoming, Mapping):
        existing_updated = _mapping_update_timestamp(existing)
        incoming_updated = _mapping_update_timestamp(incoming)
        if (
            accept_scalar_corrections
            and existing_updated is not None
            and incoming_updated is not None
            and incoming_updated < existing_updated
        ):
            _audit_event(
                audit,
                "stale_ignored",
                card_id=card_id,
                path=path,
                before=existing,
                incoming=incoming,
                result=existing,
                reason=(
                    f"incoming branch timestamp {incoming_updated.isoformat()} predates "
                    f"trusted {existing_updated.isoformat()}; preserved the newer branch"
                ),
            )
            return copy.deepcopy(dict(existing))
        output = copy.deepcopy(dict(existing))
        for key, incoming_value in incoming.items():
            child = _path_child(path, str(key))
            if key not in output:
                if _is_sparse(incoming_value):
                    _audit_event(
                        audit,
                        "sparse_ignored",
                        card_id=card_id,
                        path=child,
                        before=None,
                        incoming=incoming_value,
                        result=None,
                        reason="ignored a sparse field absent from existing data",
                    )
                    continue
                output[key] = copy.deepcopy(incoming_value)
                _audit_event(
                    audit,
                    "nested_enriched",
                    card_id=card_id,
                    path=child,
                    before=None,
                    incoming=incoming_value,
                    result=incoming_value,
                    reason="added a previously absent nested field",
                )
                continue
            output[key] = _merge_value(
                output[key],
                incoming_value,
                path=child,
                card_id=card_id,
                audit=audit,
                accept_scalar_corrections=(
                    accept_scalar_corrections
                    and (scalar_correction_fields is None or key in scalar_correction_fields)
                ),
            )
        return output

    if isinstance(existing, list) and isinstance(incoming, list):
        return _merge_list(
            existing,
            incoming,
            path=path,
            card_id=card_id,
            audit=audit,
            accept_scalar_corrections=accept_scalar_corrections,
        )

    compatible_scalars = (
        not isinstance(existing, (Mapping, list, tuple))
        and not isinstance(incoming, (Mapping, list, tuple))
    )
    if compatible_scalars:
        if not accept_scalar_corrections:
            _audit_event(
                audit,
                "conflicts",
                card_id=card_id,
                path=path,
                before=existing,
                incoming=incoming,
                result=existing,
                reason=(
                    "routine fill-only policy cannot authorize a populated scalar correction; "
                    "preserved the existing value as an explicit review proposal"
                ),
            )
            return copy.deepcopy(existing)
        _audit_event(
            audit,
            "values_corrected",
            card_id=card_id,
            path=path,
            before=existing,
            incoming=incoming,
            result=incoming,
            reason="accepted a populated scalar correction for explicit review",
        )
        return copy.deepcopy(incoming)

    _audit_event(
        audit,
        "conflicts",
        card_id=card_id,
        path=path,
        before=existing,
        incoming=incoming,
        result=existing,
        reason="incoming value changed data type; preserved existing value",
    )
    return copy.deepcopy(existing)


def merge_aggregate_cards(
    previous_cards: Sequence[Mapping[str, Any]],
    pulled_cards: Sequence[Mapping[str, Any]],
    *,
    audit: dict[str, Any] | None = None,
    accept_scalar_corrections: bool = False,
    scalar_correction_fields: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Merge a remote refresh into Miror's append-only card catalog.

    Canonical Miror card IDs are immutable. A pulled row may enrich an existing
    row only when its already-normalized ID matches exactly. Existing rows that
    TCGdex omits are retained byte-for-data, and genuinely new canonical IDs are
    appended. The puller's ``local_number`` normalization happens before this
    function, so a remote numeric localId such as ``007`` matches Miror's
    canonical ``set-7`` without renaming anything in the catalog.
    """

    def index_cards(
        cards: Sequence[Mapping[str, Any]],
        *,
        source: str,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        by_id: dict[str, dict[str, Any]] = {}
        casefold_ids: dict[str, str] = {}
        for position, card in enumerate(cards):
            if not isinstance(card, Mapping):
                raise PullError(f"{source} card at position {position} is not an object")
            card_id = card.get("id")
            if not isinstance(card_id, str) or not card_id.strip() or card_id != card_id.strip():
                raise PullError(
                    f"{source} card at position {position} has a missing or non-canonical id: {card_id!r}"
                )
            if card_id in by_id:
                raise PullError(f"{source} catalog contains duplicate card id {card_id!r}")
            folded = card_id.casefold()
            prior_spelling = casefold_ids.get(folded)
            if prior_spelling is not None and prior_spelling != card_id:
                raise PullError(
                    f"{source} catalog contains case-colliding immutable card ids "
                    f"{prior_spelling!r} and {card_id!r}"
                )
            by_id[card_id] = copy.deepcopy(dict(card))
            casefold_ids[folded] = card_id
        return by_id, casefold_ids

    previous_by_id, previous_casefold = index_cards(previous_cards, source="Existing")
    pulled_by_id, pulled_casefold = index_cards(pulled_cards, source="Pulled")

    for folded, pulled_id in pulled_casefold.items():
        previous_id = previous_casefold.get(folded)
        if previous_id is not None and previous_id != pulled_id:
            raise PullError(
                "Refusing an ambiguous card-ID spelling change: "
                f"existing {previous_id!r}, pulled {pulled_id!r}. "
                "Existing IDs are immutable; correct the upstream set mapping instead."
            )

    if audit is not None:
        template = _new_merge_audit()
        for key, value in template.items():
            audit.setdefault(key, value)

    merged_by_id = previous_by_id
    for card_id, pulled in pulled_by_id.items():
        existing = merged_by_id.get(card_id)
        if existing is None:
            merged_by_id[card_id] = pulled
            continue

        enriched = _merge_value(
            existing,
            pulled,
            path="",
            card_id=card_id,
            audit=audit,
            accept_scalar_corrections=accept_scalar_corrections,
            scalar_correction_fields=scalar_correction_fields,
        )
        if not isinstance(enriched, dict):
            raise PullError(f"Internal merge returned a non-object for {card_id!r}")
        enriched["id"] = card_id
        merged_by_id[card_id] = enriched

    if audit is not None:
        local_only = audit.setdefault("local_only_cards", [])
        for card_id in sorted(set(previous_by_id) - set(pulled_by_id), key=natural_key):
            card = previous_by_id[card_id]
            local_only.append(
                {
                    "id": card_id,
                    "name": str(card.get("name") or ""),
                    "number": str(card.get("number") or ""),
                    "reason": "TCGdex omitted this existing canonical card; retained unchanged",
                }
            )

    return sorted(
        merged_by_id.values(),
        key=lambda card: (natural_key(card.get("number")), str(card.get("id"))),
    )


def has_normalized_pricing(value: Any) -> bool:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return False
    return bool(
        isinstance(value, Mapping)
        and value.get("schemaVersion") == 1
        and isinstance(value.get("sources"), Mapping)
        and value["sources"]
    )


def convert_card(
    card: Mapping[str, Any],
    set_data: Mapping[str, Any],
    *,
    local_set_id: str,
    remote_set_id: str,
    deck_set_abbrev_map: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    remote_card_id = str(card.get("id") or "").strip()
    number = miror_number(local_set_id, card.get("localId"))
    if not remote_card_id or not number:
        raise PullError(f"Card is missing id/localId: {card!r}")
    card_id = f"{local_set_id}-{number}"

    counts = set_data.get("cardCount")
    counts = counts if isinstance(counts, Mapping) else {}
    api_total = int(counts.get("total") or len(set_data.get("cards") or []))
    api_official = int(counts.get("official") or 0)
    official_total = api_official if api_official > 0 else api_total
    actual_total = max(api_total, api_official)

    set_release_date = format_date(set_data.get("releaseDate"))
    logo = set_data.get("logo") or ""
    base_image = image_base(card, set_data, remote_set_id)
    deck_code = parse_deck_set_abbreviation(set_data, local_set_id, deck_set_abbrev_map)

    attacks = []
    for attack in card.get("attacks") or []:
        if not isinstance(attack, Mapping):
            continue
        cost = list(attack.get("cost") or [])
        attacks.append(
            {
                "name": attack.get("name") or "",
                "cost": cost,
                "convertedEnergyCost": len(cost),
                "damage": str(attack.get("damage") or ""),
                "text": attack.get("effect") or "",
            }
        )

    weaknesses = [
        {"type": item.get("type") or "", "value": item.get("value") or ""}
        for item in (card.get("weaknesses") or [])
        if isinstance(item, Mapping)
    ]
    abilities = [
        {"name": item.get("name") or "", "text": item.get("effect") or "", "type": item.get("type") or ""}
        for item in (card.get("abilities") or [])
        if isinstance(item, Mapping)
    ]
    retreat = int(card.get("retreat") or 0)

    result: dict[str, Any] = {
        "id": card_id,
        "name": card.get("name") or "",
        "supertype": card.get("category") or "",
        "subtypes": [card.get("stage")] if card.get("stage") else [],
        "level": card.get("level") or "",
        "hp": str(card.get("hp")) if card.get("hp") is not None else "",
        "types": list(card.get("types") or []),
        "evolvesFrom": card.get("evolveFrom") or "",
        "abilities": abilities,
        "attacks": attacks,
        "weaknesses": weaknesses,
        "retreatCost": ["Colorless"] * retreat,
        "convertedRetreatCost": retreat,
        "set": {
            "id": local_set_id,
            "name": set_data.get("name") or "",
            "series": get_series_name(set_data),
            "printedTotal": official_total,
            "total": actual_total,
            "legalities": {"unlimited": "Legal"},
            "ptcgoCode": deck_code,
            "releaseDate": set_release_date,
            "images": {"symbol": logo, "logo": logo},
        },
        "number": number,
        "artist": card.get("illustrator") or "",
        "rarity": card.get("rarity") or "",
        "flavorText": card.get("description") or "",
        "nationalPokedexNumbers": list(card.get("dexId") or []),
        "legalities": {"unlimited": "Legal"},
        "images": {
            "small": f"{base_image.rstrip('/')}/low.png" if base_image else "",
            "large": f"{base_image.rstrip('/')}/high.png" if base_image else "",
        },
        "tcgplayer": legacy_tcgplayer(card),
        "cardmarket": legacy_cardmarket(card),
        "pricingJson": build_pricing_json(card, remote_card_id),
        "tcgdex": {
            "remoteCardId": remote_card_id,
            "remoteSetId": remote_set_id,
            "rawLocalId": str(card.get("localId") or ""),
        },
    }
    return result


def find_set_directory(data_root: Path, local_set_id: str, set_name: str) -> Path:
    matches = sorted(
        path for path in data_root.iterdir()
        if path.is_dir() and path.name.casefold().startswith(f"{local_set_id}_".casefold())
    ) if data_root.exists() else []
    if len(matches) > 1:
        raise PullError(f"Multiple source folders match {local_set_id!r}: {matches}")
    if matches:
        return matches[0]
    return data_root / sanitize_filename(f"{local_set_id}_{set_name or 'Unknown Set'}")


def existing_card_paths(set_dir: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    if not set_dir.exists():
        return result
    for path in sorted(set_dir.glob("*.json")):
        try:
            value = load_json(path)
        except Exception as exc:
            raise PullError(f"Existing card JSON is unreadable: {path} ({exc})") from exc
        values = value if isinstance(value, list) else [value]
        for card in values:
            card_id = card.get("id") if isinstance(card, Mapping) else None
            if not card_id:
                raise PullError(f"Existing top-level JSON has no card id: {path}")
            if card_id in result and result[card_id] != path:
                raise PullError(f"Duplicate existing card id {card_id!r}: {result[card_id]} and {path}")
            result[str(card_id)] = path
    return result


def card_filename(card: Mapping[str, Any]) -> str:
    prefix = sanitize_filename(f"{card.get('number')}_{card.get('name')}")
    id_token = encode_filename_id_token(str(card.get("id") or ""))
    return f"{prefix}_{id_token}.json"


def matches_gallery_front(row: str, card: Mapping[str, Any]) -> bool:
    """Bind a DB repair to the signed front's set, number, name and exact ID."""
    sid = str(card["id"]).split("-", 1)[0]
    path = Path(row)
    disk_stem = Path(card_filename(card)).stem
    logical_stem = disk_stem.removesuffix(encode_filename_id_token(card["id"])) + card["id"]
    return (len(path.parts) == 3 and path.parts[0].startswith(sid + "_")
            and path.parent.name == "images" and path.stem in (logical_stem, disk_stem))


def image_filename_for_card(card_path: Path) -> str:
    return f"{card_path.stem}.png"


def existing_image_path_for_card(images_dir: Path, card_path: Path) -> Path | None:
    """Resolve an existing card image without assuming the legacy extension.

    Older Miror source sets legitimately contain JPEGs while the current
    downloader's default destination is PNG. Card identity lives in the stem,
    not the extension. Prefer a valid image when multiple historical files
    exist so maintenance pulls do not falsely report an indexed JPEG as
    missing merely because ``<stem>.png`` is absent.
    """
    candidates = [
        images_dir / f"{card_path.stem}{suffix}"
        for suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
    ]
    existing = [candidate for candidate in candidates if candidate.is_file()]
    for candidate in existing:
        try:
            if valid_image_bytes(candidate.read_bytes()):
                return candidate
        except OSError:
            continue
    return existing[0] if existing else None


@dataclass(frozen=True)
class PulledCard:
    position: int
    raw: dict[str, Any]
    legacy: dict[str, Any]
    json_path: Path
    image_path: Path


def _audit_json_reconciliation(
    card_id: str,
    before: Any,
    after: Any,
    audit: dict[str, Any] | None,
    *,
    path: str = "",
    reason: str,
) -> None:
    if before == after:
        return
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        for key in sorted(set(before) | set(after)):
            child = _path_child(path, str(key))
            if key not in before:
                _audit_event(
                    audit,
                    "source_reconciled",
                    card_id=card_id,
                    path=child,
                    before=None,
                    incoming=after[key],
                    result=after[key],
                    reason=reason,
                )
            elif key not in after:
                raise PullError(
                    f"Source reconciliation would remove {card_id}.{child}; refusing destructive repair"
                )
            else:
                _audit_json_reconciliation(
                    card_id,
                    before[key],
                    after[key],
                    audit,
                    path=child,
                    reason=reason,
                )
        return
    if isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before):
                _audit_event(
                    audit,
                    "source_reconciled",
                    card_id=card_id,
                    path=child,
                    before=None,
                    incoming=after[index],
                    result=after[index],
                    reason=reason,
                )
            elif index >= len(after):
                raise PullError(
                    f"Source reconciliation would remove {card_id}.{child}; refusing destructive repair"
                )
            else:
                _audit_json_reconciliation(
                    card_id,
                    before[index],
                    after[index],
                    audit,
                    path=child,
                    reason=reason,
                )
        return
    _audit_event(
        audit,
        "source_reconciled",
        card_id=card_id,
        path=path or "$",
        before=before,
        incoming=after,
        result=after,
        reason=reason,
    )


def reconcile_aggregate_source_copies(
    previous_cards: Sequence[Mapping[str, Any]],
    known_paths: Mapping[str, Path],
    audit: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Fill aggregate gaps from per-card files without trusting stale scalar copies."""

    reconciled: list[dict[str, Any]] = []
    for card in previous_cards:
        card_id = str(card.get("id") or "")
        path = known_paths.get(card_id)
        if path is None:
            raise PullError(
                f"Canonical aggregate card {card_id!r} has no corresponding per-card JSON path"
            )
        payload = load_json(path)
        values = payload if isinstance(payload, list) else [payload]
        matches = [
            value
            for value in values
            if isinstance(value, Mapping) and value.get("id") == card_id
        ]
        if len(matches) != 1:
            raise PullError(
                f"Per-card JSON {path} does not contain exactly one {card_id!r} record"
            )
        merged = _merge_value(
            dict(card),
            matches[0],
            path="",
            card_id=card_id,
            audit=None,
            accept_scalar_corrections=False,
        )
        if not isinstance(merged, dict):
            raise PullError(f"Source reconciliation returned a non-object for {card_id!r}")
        _audit_json_reconciliation(
            card_id,
            card,
            merged,
            audit,
            reason=(
                "carried a field present only in the historical per-card source copy into "
                "the canonical aggregate without overwriting populated aggregate values"
            ),
        )
        reconciled.append(merged)
    return reconciled


def write_merged_card_files(
    pulled: Sequence[PulledCard],
    aggregate_by_id: Mapping[str, Mapping[str, Any]],
    known_paths: Mapping[str, Path],
    audit: dict[str, Any] | None,
) -> None:
    """Publish every final record identically while preserving existing filenames."""

    path_by_id = dict(known_paths)
    for card in pulled:
        card_id = str(card.legacy["id"])
        path_by_id.setdefault(card_id, card.json_path)
    by_path: dict[Path, list[str]] = {}
    for card_id in aggregate_by_id:
        path = path_by_id.get(card_id)
        if path is None:
            raise PullError(
                f"Canonical aggregate card {card_id!r} has no corresponding per-card JSON path"
            )
        by_path.setdefault(path, []).append(card_id)

    for path, card_ids in sorted(by_path.items(), key=lambda item: str(item[0]).casefold()):
        desired = {card_id: copy.deepcopy(dict(aggregate_by_id[card_id])) for card_id in card_ids}
        if not path.exists():
            if len(card_ids) != 1:
                raise PullError(f"New per-card path unexpectedly owns multiple IDs: {path}: {card_ids}")
            payload: Any = desired[card_ids[0]]
        else:
            current = load_json(path)
            if isinstance(current, list):
                output: list[Any] = []
                replaced: set[str] = set()
                for position, item in enumerate(current):
                    if not isinstance(item, Mapping):
                        raise PullError(f"Existing card list contains a non-object at {path}[{position}]")
                    item_id = item.get("id")
                    if not isinstance(item_id, str) or not item_id:
                        raise PullError(f"Existing card list contains a missing id at {path}[{position}]")
                    if item_id in desired:
                        _audit_json_reconciliation(
                            item_id,
                            item,
                            desired[item_id],
                            audit,
                            reason=(
                                "synchronized the stale per-card source copy to the aggregate "
                                "record that currently feeds Miror's database"
                            ),
                        )
                        output.append(desired[item_id])
                        replaced.add(item_id)
                    else:
                        output.append(copy.deepcopy(dict(item)))
                missing = sorted(set(desired) - replaced)
                if missing:
                    raise PullError(f"Existing multi-card JSON does not contain expected IDs {missing}: {path}")
                payload = output
            elif isinstance(current, Mapping):
                current_id = current.get("id")
                if len(card_ids) != 1 or current_id != card_ids[0]:
                    raise PullError(
                        f"Existing per-card JSON identity disagrees with its canonical path: "
                        f"{path}: file={current_id!r}, pulled={card_ids}"
                    )
                _audit_json_reconciliation(
                    card_ids[0],
                    current,
                    desired[card_ids[0]],
                    audit,
                    reason=(
                        "synchronized the stale per-card source copy to the aggregate record "
                        "that currently feeds Miror's database"
                    ),
                )
                payload = desired[card_ids[0]]
            else:
                raise PullError(f"Existing per-card JSON root must be an object or array: {path}")
        atomic_write_json(path, payload)


def validate_aggregate_card_file_parity(
    set_dir: Path,
    aggregate: Sequence[Mapping[str, Any]],
) -> None:
    """Require every aggregate row to equal its per-card source record."""

    records: dict[str, tuple[Path, dict[str, Any]]] = {}
    for path in sorted(set_dir.glob("*.json")):
        payload = load_json(path)
        values = payload if isinstance(payload, list) else [payload]
        for position, value in enumerate(values):
            if not isinstance(value, Mapping):
                raise PullError(f"Per-card JSON contains a non-object at {path}[{position}]")
            card_id = value.get("id")
            if not isinstance(card_id, str) or not card_id:
                raise PullError(f"Per-card JSON contains a missing id at {path}[{position}]")
            if card_id in records:
                raise PullError(
                    f"Duplicate per-card source id {card_id!r}: {records[card_id][0]} and {path}"
                )
            records[card_id] = (path, copy.deepcopy(dict(value)))

    mismatches: list[str] = []
    for card in aggregate:
        card_id = str(card.get("id") or "")
        record = records.get(card_id)
        if record is None or record[1] != dict(card):
            mismatches.append(card_id)
            if len(mismatches) >= 20:
                break
    if mismatches:
        raise PullError(
            "Canonical aggregate/per-card JSON parity failed for: "
            + ", ".join(mismatches)
            + (" (first 20)" if len(mismatches) == 20 else "")
        )


def update_set_map(
    path: Path, set_map: dict[str, str], local_id: str, remote_id: str, deck_code: str = "",
) -> None:
    existing = set_map.get(local_id)
    if existing and existing != remote_id:
        raise PullError(f"Refusing to overwrite set-map entry {local_id!r}: {existing!r} -> {remote_id!r}")
    if existing == remote_id and not deck_code:
        print(f"Set map already contains {local_id!r} -> {remote_id!r}")
        return
    set_map[local_id] = remote_id
    # Preserve full structured registry object if target file is structured.
    if path.exists():
        raw = load_json(path)
        if isinstance(raw, dict) and isinstance(raw.get("set_id_map"), dict):
            updated = copy.deepcopy(raw)
            updated["set_id_map"] = dict(sorted(set_map.items()))
            if deck_code:
                updated.setdefault("deck_set_abbrev_map", {}).setdefault(local_id, deck_code)
            if updated == raw:
                return
            atomic_write_json(path, updated)
            print(f"Recorded app-gated set mapping {local_id!r} -> {remote_id!r} in structured registry {path}")
            return
    atomic_write_json(path, dict(sorted(set_map.items())))
    print(f"Recorded app-gated set mapping {local_id!r} -> {remote_id!r} in {path}")


def guard_partial_cache_replacement(path: Path, prefix: str) -> None:
    """Refuse to replace a full/unknown aggregate with a filtered subset.

    A partial pull is useful for deliberately split local sets, but publishing
    that array over an existing full-set cache would make the DB builder see
    every omitted card as a catalog removal.  Only a cache previously produced
    for the same prefix is safe to replace automatically.
    """
    if not path.exists():
        return
    payload = load_json(path)
    if not isinstance(payload, list) or not payload:
        raise PullError(f"Existing aggregate is not a non-empty card array: {path}")
    mismatches: list[str] = []
    for card in payload:
        tcgdex = card.get("tcgdex") if isinstance(card, Mapping) else None
        raw_local_id = tcgdex.get("rawLocalId") if isinstance(tcgdex, Mapping) else None
        if not isinstance(raw_local_id, str) or not raw_local_id.casefold().startswith(prefix.casefold()):
            card_id = card.get("id") if isinstance(card, Mapping) else "<invalid>"
            mismatches.append(str(card_id))
            if len(mismatches) >= 10:
                break
    if mismatches:
        raise PullError(
            "Refusing to overwrite an existing full/unknown aggregate with "
            f"--include-local-id-prefix {prefix!r}: {path}; incompatible rows: {mismatches}"
        )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pull one TCGdex set into Miror's canonical card/image/cache layout.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--gallery-only", type=Path, help="Signed baseline front rows lacking DB entries (aggregate-only)")
    parser.add_argument("--set-id", required=True, help="TCGdex remote id, or an existing local id from set_id_map.json")
    parser.add_argument("--local-set-id", help="Explicit Miror set id (required when a remote id maps to multiple local subsets)")
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT, help="Folder containing set folders and _cache")
    parser.add_argument("--set-map", type=Path, default=DEFAULT_SET_MAP, help="Miror local-to-TCGdex set mapping")
    parser.add_argument("--api-base", default=DEFAULT_API_BASE, help="TCGdex v2 language API root")
    parser.add_argument("--http-cache", type=Path, help="Raw API response cache (default: beside the originals folder)")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent card/image requests")
    parser.add_argument("--retries", type=int, default=4, help="HTTP attempts per URL")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds")
    parser.add_argument("--min-request-interval", type=float, default=0.10, help="Global delay between request starts")
    parser.add_argument("--offline", action="store_true", help="Use raw API cache and existing images; make no network calls")
    parser.add_argument("--no-stale-fallback", action="store_true", help="Fail instead of using cached API/image data after a network error")
    parser.add_argument(
        "--refresh-images",
        action="store_true",
        help=(
            "Deprecated and rejected. Existing canonical image bytes are immutable."
        ),
    )
    parser.add_argument("--allow-missing-images", action="store_true", help="Publish card cache despite missing source images")
    parser.add_argument(
        "--require-pricing",
        action="store_true",
        help=(
            "Require non-regressing normalized pricing coverage versus the existing cache; "
            "legitimately unpriced new/promo cards remain warnings"
        ),
    )
    parser.add_argument(
        "--require-complete-pricing",
        action="store_true",
        help="Strict audit mode: fail if any pulled card lacks normalized pricingJson",
    )
    parser.add_argument(
        "--accept-scalar-corrections",
        action="store_true",
        help=(
            "Explicitly stage populated scalar changes from a fully fresh network pull. "
            "Default pulls preserve existing scalars and report the remote values as proposals."
        ),
    )
    parser.add_argument("--update-set-map", action="store_true", help="Explicitly record local->remote mapping for a future app release")
    parser.add_argument(
        "--scalar-correction-field", action="append", default=[],
        help="Limit --accept-scalar-corrections to this top-level field; repeat as needed. Other fields remain fill-only.",
    )
    parser.add_argument("--include-local-id-prefix", help="Only pull remote cards whose localId starts with this prefix (manual subset use)")
    parser.add_argument(
        "--include-card-id", action="append", default=[],
        help="Pull only this exact remote card ID; repeat for a reviewed repair. Existing local cards are retained.",
    )
    parser.add_argument(
        "--aggregate-only",
        action="store_true",
        help="Headless CI mode: merge directly against _cache/<set>.json without requiring per-card JSON files on disk.",
    )
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "refresh_images", False):
        raise PullError(
            "--refresh-images is no longer supported by the routine updater because existing "
            "canonical image bytes are immutable. Repair an image through a separately reviewed "
            "migration and rebuild its gallery embedding."
        )
    data_root = args.data_root.resolve()
    set_map_path = args.set_map.resolve()
    registry = load_pack_registry(set_map_path)
    set_map = dict(registry["set_id_map"])
    deck_set_abbrev_map = dict(registry.get("deck_set_abbrev_map") or {})
    scrydex_aliases = dict(registry.get("scrydex_aliases") or {})
    aggregate_only = bool(getattr(args, "aggregate_only", False))
    gallery_only = {}
    if getattr(args, "gallery_only", None):
        if not aggregate_only:
            raise PullError("--gallery-only requires --aggregate-only")
        gallery_only = load_json(args.gallery_only)
    local_set_id, remote_set_id = resolve_set_ids(args.set_id, args.local_set_id, set_map)
    aggregate_path = data_root / "_cache" / f"{local_set_id}.json"
    previous_cards: list[Mapping[str, Any]] = []
    if aggregate_path.is_file():
        previous_value = load_json(aggregate_path)
        if not isinstance(previous_value, list) or any(
            not isinstance(card, Mapping) for card in previous_value
        ):
            raise PullError(f"Existing canonical cache is not a card array: {aggregate_path}")
        previous_cards = list(previous_value)
    previous_cards_by_id = {str(c.get("id") or ""): c for c in previous_cards}
    previous_report_path = pull_report_path(data_root, local_set_id)
    previous_image_provenance: dict[str, dict[str, Any]] = {}
    if previous_report_path.is_file():
        try:
            prev_rep = load_json(previous_report_path)
            if isinstance(prev_rep, Mapping) and isinstance(prev_rep.get("imageProvenance"), Mapping):
                previous_image_provenance = {
                    str(k): dict(v)
                    for k, v in prev_rep["imageProvenance"].items()
                    if isinstance(v, Mapping)
                }
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    if args.include_local_id_prefix and not args.local_set_id:
        raise PullError(
            "--include-local-id-prefix requires an explicit --local-set-id so a "
            "partial remote set cannot replace the canonical full-set cache"
        )

    http_cache = args.http_cache
    if http_cache is None:
        # data/originals/en -> data/_tcgdex_http_cache; deliberately outside
        # originals/en so database/index builders cannot mistake raw responses
        # for card sets.
        http_cache = default_http_cache_for_data_root(data_root)
    http_cache = http_cache.resolve()

    print(f"TCGdex remote set: {remote_set_id}")
    print(f"Miror local set:   {local_set_id}")
    print(f"Card data root:    {data_root}")
    print(f"Raw HTTP cache:    {http_cache}")

    client = CachedHttpClient(
        args.api_base,
        http_cache,
        retries=args.retries,
        timeout_seconds=args.timeout,
        request_interval=args.min_request_interval,
        offline=args.offline,
        stale_fallback=not args.no_stale_fallback,
    )
    quoted_set_id = urllib.parse.quote(remote_set_id, safe="")
    set_cache_path = http_cache / "sets" / _http_cache_filename(remote_set_id)
    set_data = client.get_json(f"sets/{quoted_set_id}", set_cache_path)
    if str(set_data.get("id") or remote_set_id) != remote_set_id:
        raise PullError(f"Set response id mismatch: requested {remote_set_id!r}, received {set_data.get('id')!r}")

    card_stubs = set_data.get("cards")
    if not isinstance(card_stubs, list) or not card_stubs:
        raise PullError(f"Set {remote_set_id!r} contains no card list")
    holds = identity_holds(
        local_set_id, card_stubs, previous_cards_by_id,
        {cid: row.get("name") for cid, row in previous_cards_by_id.items()},
    )
    stub_numbers = {stub.get("id"): local_number(stub.get("localId"))
                    for stub in card_stubs if isinstance(stub, Mapping)}
    prefix = args.include_local_id_prefix
    if prefix:
        card_stubs = [stub for stub in card_stubs if str(stub.get("localId") or "").casefold().startswith(prefix.casefold())]
        if not card_stubs:
            raise PullError(f"No cards matched --include-local-id-prefix {prefix!r}")

    remote_ids = [str(stub.get("id") or "") for stub in card_stubs if isinstance(stub, Mapping)]
    if len(remote_ids) != len(card_stubs) or any(not remote_id for remote_id in remote_ids):
        raise PullError("Set card list contains a missing/invalid remote card id")
    if len(set(remote_ids)) != len(remote_ids):
        raise PullError("Set card list contains duplicate remote card ids")
    selected_ids = set(getattr(args, "include_card_id", ()) or ())
    if selected_ids:
        missing_ids = selected_ids - set(remote_ids)
        if missing_ids:
            raise PullError(f"Requested card IDs are not in this set: {sorted(missing_ids)}")
        remote_ids = [card_id for card_id in remote_ids if card_id in selected_ids]

    set_dir = find_set_directory(data_root, local_set_id, str(set_data.get("name") or ""))
    images_dir = set_dir / "images"
    set_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)
    known_paths = {} if aggregate_only else existing_card_paths(set_dir)
    merge_audit = _new_merge_audit()
    if previous_cards and not aggregate_only:
        previous_cards = reconcile_aggregate_source_copies(
            previous_cards,
            known_paths,
            merge_audit,
        )

    def fetch_card(item: tuple[int, str]) -> tuple[int, dict[str, Any]]:
        position, remote_card_id = item
        quoted_card_id = urllib.parse.quote(remote_card_id, safe="")
        raw_path = http_cache / "cards" / _http_cache_filename(remote_card_id)
        return position, client.get_json(f"cards/{quoted_card_id}", raw_path)

    fetched: list[tuple[int, dict[str, Any]]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = [executor.submit(fetch_card, item) for item in enumerate(remote_ids)]
        for completed, future in enumerate(concurrent.futures.as_completed(futures), 1):
            fetched.append(future.result())
            if completed == len(futures) or completed % 25 == 0:
                print(f"Card payloads: {completed}/{len(futures)}")
    fetched.sort(key=lambda item: item[0])

    pulled: list[PulledCard] = []
    local_ids: set[str] = set()
    for position, raw in fetched:
        expected_remote_id = remote_ids[position]
        if str(raw.get("id") or "") != expected_remote_id:
            raise PullError(
                f"Card response id mismatch: expected {expected_remote_id!r}, received {raw.get('id')!r}"
            )
        raw_number = local_number(raw.get("localId"))
        if raw_number != stub_numbers[expected_remote_id] or raw_number in holds:
            raise PullError(f"Card identity requires manual review: {expected_remote_id!r}")
        canonical = f"{local_set_id}-{miror_number(local_set_id, raw_number)}"
        if (miror_number(local_set_id, raw_number) != raw_number and canonical in previous_cards_by_id
                and previous_cards_by_id[canonical].get("name") != raw.get("name")):
            raise PullError(f"Alias name mismatch for {canonical!r}")
        legacy = convert_card(
            raw,
            set_data,
            local_set_id=local_set_id,
            remote_set_id=remote_set_id,
            deck_set_abbrev_map=deck_set_abbrev_map,
        )
        card_id = str(legacy["id"])
        if card_id in local_ids:
            raise PullError(f"Multiple remote cards collapse to local id {card_id!r}")
        local_ids.add(card_id)
        json_path = known_paths.get(card_id) or (set_dir / card_filename(legacy))
        image_path = (
            existing_image_path_for_card(images_dir, json_path)
            or (images_dir / image_filename_for_card(json_path))
        )
        pulled.append(PulledCard(position, raw, legacy, json_path, image_path))

    aggregate = merge_aggregate_cards(
        previous_cards,
        [card.legacy for card in pulled],
        audit=merge_audit,
        accept_scalar_corrections=(
            bool(getattr(args, "accept_scalar_corrections", False))
            and not client.used_cached_json
        ),
        scalar_correction_fields=frozenset(getattr(args, "scalar_correction_field", ()) or ()) or None,
    )
    merge_audit.update(
        {
            "local_set_id": local_set_id,
            "remote_set_id": remote_set_id,
            "previous_cards": len(previous_cards),
            "pulled_cards": len(pulled),
            "output_cards": len(aggregate),
            "scalar_correction_fields": list(getattr(args, "scalar_correction_field", ()) or ()),
            "scalar_correction_policy": (
                "fresh-network-reviewable"
                if getattr(args, "accept_scalar_corrections", False)
                and not client.used_cached_json
                else "cached-fill-only"
                if client.used_cached_json
                else "safe-fill-only"
            ),
        }
    )

    missing_pricing = [
        str(card.legacy["id"])
        for card in pulled
        if not has_normalized_pricing(card.legacy.get("pricingJson"))
    ]
    if missing_pricing:
        print(f"WARNING: {len(missing_pricing)} cards lack normalized pricing: {', '.join(missing_pricing[:12])}", file=sys.stderr)
        if args.require_complete_pricing:
            raise PullError(
                "--require-complete-pricing was set and at least one card lacks pricing"
            )
    pricing_regressions = pricing_regression_ids(
        previous_cards,
        aggregate,
    )
    if args.require_pricing and pricing_regressions:
        raise PullError(
            "Normalized pricing coverage regressed for existing cache cards: "
            + ", ".join(pricing_regressions[:12])
            + (" (first 12)" if len(pricing_regressions) > 12 else "")
        )

    image_provenance: dict[str, dict[str, Any]] = dict(previous_image_provenance)
    verified_image_urls: dict[str, tuple[str, str]] = {}

    def _strip_pricing_image(card_legacy: dict[str, Any]) -> None:
        pj = card_legacy.get("pricingJson")
        if isinstance(pj, dict) and "image" in pj:
            pj.pop("image", None)

    def ensure_image(card: PulledCard) -> tuple[str, bool, dict[str, Any] | None, tuple[str, str] | None]:
        cid = str(card.legacy["id"])
        if cid in gallery_only:
            if cid in previous_cards_by_id or not matches_gallery_front(gallery_only[cid], card.legacy):
                raise PullError(f"Signed gallery identity conflict: {cid}")
            # Headless append consumes this exact front from its immutable prefix.
            return cid, True, None, None
        prev_card = previous_cards_by_id.get(cid)
        prev_imgs = prev_card.get("images") if isinstance(prev_card, Mapping) else None
        prev_has_url = bool(isinstance(prev_imgs, Mapping) and (prev_imgs.get("large") or prev_imgs.get("small")))
        prev_prov = previous_image_provenance.get(cid)
        was_scrydex = bool(prev_prov and prev_prov.get("source") == "scrydex")

        if card.image_path.exists():
            try:
                if not valid_image_bytes(card.image_path.read_bytes()):
                    raise PullError(
                        f"Existing image is invalid and cannot be overwritten automatically: {card.image_path}"
                    )
            except OSError as exc:
                raise PullError(
                    f"Existing image is unreadable: {card.image_path} ({exc})"
                ) from exc
            # Maintenance backfill: if previously Scrydex-sourced (or missing display URL),
            # probe assets.tcgdex.net to backfill display URLs WITHOUT overwriting local bytes.
            if (was_scrydex or not prev_has_url) and not args.offline:
                probe_base = probe_tcgdex_image_base(card.raw, set_data, remote_set_id)
                if probe_base:
                    probed = client.fetch_verified_image(image_candidates(probe_base), strict_decode=True)
                    if probed is not None:
                        _payload, win_url, win_ext = probed
                        small_url, large_url = _verified_tcgdex_display_urls(win_url)
                        prov = {
                            **(prev_prov or {}),
                            "source": prev_prov.get("source", "local") if prev_prov else "local",
                            "tcgdexBackfillUrl": win_url,
                            "tcgdexBackfillFormat": win_ext.lstrip("."),
                            "localBytesPreserved": True,
                        }
                        return cid, True, prov, (small_url, large_url)
            if was_scrydex:
                # Preserve an already-successful TCGdex backfill URL if a later probe fails.
                if prev_has_url and isinstance(prev_imgs, Mapping):
                    return cid, True, prev_prov, (str(prev_imgs.get("small") or ""), str(prev_imgs.get("large") or ""))
                return cid, True, prev_prov, ("", "")
            return cid, True, prev_prov, None

        # No local image yet: try HTTP-verified assets.tcgdex.net candidates first.
        probe_base = probe_tcgdex_image_base(card.raw, set_data, remote_set_id)
        if probe_base:
            fetched = client.fetch_verified_image(image_candidates(probe_base), strict_decode=True)
            if fetched is not None:
                payload, win_url, win_ext = fetched
                dest = card.image_path.with_suffix(win_ext)
                atomic_write_bytes(dest, payload)
                small_url, large_url = _verified_tcgdex_display_urls(win_url)
                prov = {
                    "source": "tcgdex",
                    "url": win_url,
                    "format": win_ext.lstrip("."),
                    "localFile": dest.name,
                }
                return cid, True, prov, (small_url, large_url)

        # Structured Scrydex fallback (port of SeleniteAsyncImage.kt).
        sid, scrydex_urls = scrydex_image_candidates(
            cid,
            set_id=local_set_id,
            number=str(card.legacy.get("number") or ""),
            scrydex_aliases=scrydex_aliases,
        )
        if scrydex_urls:
            fetched = client.fetch_verified_image(scrydex_urls, strict_decode=True)
            if fetched is not None:
                payload, win_url, win_ext = fetched
                dest = card.image_path.with_suffix(win_ext)
                atomic_write_bytes(dest, payload)
                prov = {
                    "source": "scrydex",
                    "scrydexId": sid,
                    "url": win_url,
                    "format": win_ext.lstrip("."),
                    "localFile": dest.name,
                }
                return cid, True, prov, ("", "")

        return cid, False, None, None

    image_results: list[tuple[str, bool, dict[str, Any] | None, tuple[str, str] | None]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = [executor.submit(ensure_image, card) for card in pulled]
        for completed, future in enumerate(concurrent.futures.as_completed(futures), 1):
            image_results.append(future.result())
            if completed == len(futures) or completed % 25 == 0:
                print(f"Images: {completed}/{len(futures)}")

    missing_images: list[str] = []
    for cid, present, prov, display_urls in image_results:
        if not present:
            missing_images.append(cid)
            continue
        if prov is not None:
            image_provenance[cid] = prov
        if display_urls is not None:
            verified_image_urls[cid] = display_urls
    missing_images.sort()

    # Apply verified display URLs (or blank URLs for Scrydex-sourced cards) to aggregate BEFORE publish.
    pulled_by_id = {str(card.legacy["id"]): card for card in pulled}
    for card in aggregate:
        cid = str(card.get("id") or "")
        if cid in verified_image_urls:
            small_url, large_url = verified_image_urls[cid]
            card["images"] = {"small": small_url, "large": large_url}
            if small_url == "" and large_url == "":
                _strip_pricing_image(card)
        if cid in pulled_by_id and cid in verified_image_urls:
            small_url, large_url = verified_image_urls[cid]
            pulled_by_id[cid].legacy["images"] = {"small": small_url, "large": large_url}
            if small_url == "" and large_url == "":
                _strip_pricing_image(pulled_by_id[cid].legacy)
    merge_audit["imageProvenance"] = {k: image_provenance[k] for k in sorted(image_provenance)}

    if missing_images and not args.allow_missing_images:
        raise PullError(
            f"Refusing to publish aggregate cache: {len(missing_images)} source images are missing "
            f"({', '.join(missing_images[:12])})"
        )

    # Publish per-card files only after every card payload and the required
    # image set has passed.  Publish the aggregate last: database builders see
    # either the previous complete cache or this complete cache, never a prefix.
    aggregate_by_id = {str(card["id"]): card for card in aggregate}
    report_path = pull_report_path(data_root, local_set_id)
    publish_paths = set() if aggregate_only else set(known_paths.values())
    if not aggregate_only:
        publish_paths.update(card.json_path for card in pulled)
    publish_paths.update((report_path, aggregate_path))
    rollback = {
        path: path.read_bytes() if path.is_file() else None
        for path in publish_paths
    }
    try:
        if not aggregate_only:
            write_merged_card_files(pulled, aggregate_by_id, known_paths, merge_audit)
            validate_aggregate_card_file_parity(set_dir, aggregate)

        if prefix:
            guard_partial_cache_replacement(aggregate_path, prefix)
        atomic_write_json(report_path, merge_audit)
        atomic_write_json(aggregate_path, aggregate)
    except Exception:
        restore_failures: list[str] = []
        for path, prior in rollback.items():
            try:
                if prior is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write_bytes(path, prior)
            except OSError as exc:
                restore_failures.append(f"{path}: {exc}")
        if restore_failures:
            raise PullError(
                "source publish failed and rollback was incomplete: "
                + "; ".join(restore_failures)
            )
        raise

    previous_ids = {str(card.get("id") or "") for card in previous_cards}
    retained_local_ids = previous_ids - local_ids
    if retained_local_ids:
        print(
            f"NOTE: retained {len(retained_local_ids)} existing canonical card(s) that TCGdex "
            "did not return. Their IDs and source records remain unchanged: "
            + ", ".join(sorted(retained_local_ids)[:12]),
            file=sys.stderr,
        )

    if not aggregate_only:
        aggregate_ids = {str(card.get("id") or "") for card in aggregate}
        orphan_file_ids = set(known_paths) - aggregate_ids
        if orphan_file_ids:
            print(
                f"WARNING: {len(orphan_file_ids)} per-card JSON file(s) were not referenced by either "
                "the existing canonical aggregate or this pull. They remain on disk but were not "
                "silently promoted into the catalog: "
                + ", ".join(sorted(orphan_file_ids)[:12]),
                file=sys.stderr,
            )

    if args.update_set_map:
        update_set_map(
            set_map_path, set_map, local_set_id, remote_set_id,
            parse_deck_set_abbreviation(set_data, local_set_id, deck_set_abbrev_map),
        )
    elif set_map.get(local_set_id) != remote_set_id:
        print(
            f"NOTE: mapping {local_set_id!r} -> {remote_set_id!r} is not recorded in {set_map_path}. "
            "The OTA DB/index remain usable; pass --update-set-map when preparing the next app release.",
            file=sys.stderr,
        )

    print("Pull complete")
    print(f"  Set folder:       {set_dir}")
    print(f"  Aggregate cache:  {aggregate_path}")
    print(f"  Cards:            {len(aggregate)}")
    rich_pricing_count = sum(
        has_normalized_pricing(card.get("pricingJson"))
        for card in aggregate
    )
    canonical_paths = {} if aggregate_only else existing_card_paths(set_dir)
    valid_image_count = 0
    for card in aggregate:
        if aggregate_only:
            cpath = set_dir / card_filename(card)
        else:
            cpath = canonical_paths.get(str(card.get("id") or ""))
            if cpath is None:
                continue
        image_path = existing_image_path_for_card(images_dir, cpath)
        if image_path is None:
            continue
        try:
            valid_image_count += int(valid_image_bytes(image_path.read_bytes()))
        except OSError:
            pass
    print(f"  Rich pricing:     {rich_pricing_count}/{len(aggregate)}")
    print(f"  Source images:    {valid_image_count}/{len(aggregate)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except (PullError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
