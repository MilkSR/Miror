#!/usr/bin/env python3
"""Canonical Magic: The Gathering catalog & image ingester for Content Studio (#5).

Ingests Scryfall bulk (`default-cards` JSONL/JSON) or targeted live Scryfall set pulls
into Content Studio's canonical directory layout (`<data_root>/_cache/<set_code>.json`
and `<data_root>/<set_code>_<SafeSetName>/images/`), compatible with:
  - `content_source_transaction.py` (isolated preview, exact diff review, SHA-256 commit)
  - `build_cards_db_v3.py` (`format_gen = 1` read-only `cards.db` with `camelCase` columns,
    `cards_fts`, `card_reprint_groups`, `master_slots`, and price-stripped rows)
  - `build_v3_global_index.py` (512-D FP16 V3 gallery including playable/token DFC backs)

Key 1.0 contracts enforced:
  - Canonical lowercase IDs: `mtg:<set_code>-<collector_number>` (collision-free with
    Pokemon `me1`-`me4`, preserving collector suffixes like `★`, `†`, `Φ`, `-`).
  - Physical MTG Tokens, Emblems, and Art Series cards are included in catalog & gallery
    with clean `supertype`/`layout` tags and `isNonPriceable` flags so they never inflate
    standard playable `printedTotal` denominators or trigger false unpriced warnings (#35).
  - Separates `oracleId` (with oracle-wide Pauper legality enforcement) from printing `id`,
    alongside `illustrationId`, `flavorName`, `scryfallId`, `tcgplayerProductId`,
    `tcgplayerEtchedProductId`, `cardmarketProductId`, `promoTypes`, `finishes`,
    `frameEffects`, `cardFaces` (including resolved `meld_result` back faces for #37),
    and deterministic in-set `masterSlots` (#52).
  - Static CDN downloads (`cards.scryfall.io` / `data.scryfall.io`) use polite persistent
    keep-alive connections; `api.scryfall.com` calls strictly obey >=110ms spacing (~9 req/s).
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime as dt
import email.utils
import gzip
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import ssl
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
DEFAULT_MTG_DATA_ROOT = Path(r"D:\Selenite TCG Scanner\data\mtg_cache\en")
DEFAULT_BULK_JSONL = REPO_ROOT / "build" / "phase01_eval" / "scryfall_default_cards.jsonl"
DEFAULT_SETS_CACHE = REPO_ROOT / "build" / "phase01_eval" / "scryfall_sets.json"
DEFAULT_PHASE01_IMAGES = REPO_ROOT / "build" / "phase01_eval" / "images"

SCRYFALL_ALLOWED_HOSTS = frozenset({
    "api.scryfall.com",
    "cards.scryfall.io",
    "data.scryfall.io",
})
SCRYFALL_CDN_ALLOWED_HOSTS = frozenset({
    "cards.scryfall.io",
    "data.scryfall.io",
})
MAX_RESPONSE_BYTES = 25 * 1024 * 1024  # 25 MiB
MAX_IMAGE_PIXELS = 4096 * 4096  # ~16.7 MP cap
MIN_IMAGE_WIDTH = 140
MIN_IMAGE_HEIGHT = 190

USER_AGENT = "MirorContentBuilder/1.0 (+https://miror.dog; https://github.com/MilkSR/Miror)"
API_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json;q=0.9,*/*;q=0.8",
    "Accept-Encoding": "gzip",
}
CDN_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "image/*,*/*;q=0.8",
    "Connection": "keep-alive",
}

_SCRYFALL_RATE_LIMIT_MIN_DELAY = 0.125
_SCRYFALL_SEARCH_PATHS = ("/cards/search", "/cards/named", "/cards/random", "/cards/collection")
_SCRYFALL_MANIFEST_PATH = "/cards/manifest"
_SCRYFALL_429_COOLDOWN_SEC = 31.0

MTG_SUPERTYPES = ("Basic", "Legendary", "Snow", "World", "Ongoing", "Host")
MTG_CARD_TYPES = (
    "Creature",
    "Instant",
    "Sorcery",
    "Artifact",
    "Enchantment",
    "Planeswalker",
    "Land",
    "Battle",
    "Kindred",
    "Tribal",
    "Dungeon",
    "Plane",
    "Phenomenon",
    "Scheme",
    "Vanguard",
    "Conspiracy",
)
AUX_NON_DECK_LAYOUTS = frozenset({
    "token",
    "double_faced_token",
    "emblem",
    "art_series",
    "planar",
    "scheme",
    "vanguard",
    "front_card",
})
AUX_SET_TYPES = frozenset({"token", "memorabilia", "minigame", "vanguard", "archenemy", "planechase"})
PLAYABLE_DFC_BACK_LAYOUTS = frozenset({
    "transform",
    "modal_dfc",
    "reversible_card",
    "double_faced_token",
})
THE_LIST_SETS = frozenset({"plst", "plist"})
MYSTERY_BOOSTER_SETS = frozenset({"mb1", "mb2", "cmb1", "cmb2", "fmb1"})

SPECIAL_FOIL_PROMO_LABELS: tuple[tuple[str, str], ...] = (
    ("surgefoil", "Surge Foil"),
    ("textured", "Textured Foil"),
    ("halofoil", "Halo Foil"),
    ("galaxyfoil", "Galaxy Foil"),
    ("confettifoil", "Confetti Foil"),
    ("ripplefoil", "Ripple Foil"),
    ("stepandcompleat", "Step-and-Compleat Foil"),
    ("doublerainbow", "Double Rainbow Foil"),
    ("raisedfoil", "Raised Foil"),
    ("fracturefoil", "Fracture Foil"),
    ("manafoil", "Mana Foil"),
    ("dragonscalefoil", "Dragonscale Foil"),
    ("firstplacefoil", "First-Place Foil"),
    ("gilded", "Gilded Foil"),
)

KEY_LEGALITY_FORMATS = (
    "standard",
    "pioneer",
    "modern",
    "legacy",
    "vintage",
    "commander",
    "pauper",
    "brawl",
    "historic",
    "timeless",
    "oathbreaker",
)

_WINDOWS_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_SET_CODE_RE = re.compile(r"^[a-z0-9]+(?:\.[a-z0-9]+)*$")
_API_LOCK = threading.Lock()
_LAST_API_CALL = 0.0


class MtgPullError(RuntimeError):
    """Fail-closed MTG catalog ingestion error."""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, value: Any) -> None:
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(path, encoded)


def validate_set_code(raw: str) -> str:
    code = str(raw or "").strip().lower()
    if not code or not _SET_CODE_RE.fullmatch(code) or ".." in code:
        raise MtgPullError(f"invalid MTG set code: {raw!r}")
    return code


_FILENAME_ID_ESCAPE_RE = re.compile(r"~u([0-9a-f]{1,6})~", re.IGNORECASE)


def normalize_mtg_collector_number(collector_number: Any) -> str:
    return str(collector_number or "").strip().lower().replace("\u03d5", "\u03c6")


def _encode_disk_id_rest(value: str) -> str:
    out: list[str] = []
    for ch in str(value):
        if ch == "~" or _WINDOWS_ILLEGAL_CHARS_RE.match(ch):
            out.append(f"~u{ord(ch):x}~")
        else:
            out.append(ch)
    return "".join(out)


def _decode_disk_id_rest(value: str) -> str:
    if "~u" not in value.lower():
        return value

    def _replace(match: re.Match[str]) -> str:
        cp = int(match.group(1), 16)
        if cp <= 0 or cp > 0x10FFFF or (0xD800 <= cp <= 0xDFFF):
            raise MtgPullError(f"invalid escaped code point in disk id: {value!r}")
        return chr(cp)

    return _FILENAME_ID_ESCAPE_RE.sub(_replace, value)


def parse_retry_after(
    value: Any,
    *,
    min_floor: float = _SCRYFALL_429_COOLDOWN_SEC,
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


def _parse_iso_date(value: Any) -> dt.date | None:
    text = str(value or "").strip()
    if not text:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text.replace("/", "-"))
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def canonical_mtg_card_id(set_code: str, collector_number: str) -> str:
    norm_set = validate_set_code(set_code)
    norm_num = normalize_mtg_collector_number(collector_number)
    if not norm_num or any(ch in norm_num for ch in ("/", "\\", ":", "\r", "\n")):
        raise MtgPullError(f"invalid MTG collector_number for set {norm_set!r}: {collector_number!r}")
    return f"mtg:{norm_set}-{norm_num}"


def safe_fs_label(raw: str, fallback: str = "Card", max_len: int = 72) -> str:
    cleaned = _WINDOWS_ILLEGAL_CHARS_RE.sub(" ", str(raw or ""))
    cleaned = cleaned.replace("_", " ")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip().strip(".")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or fallback


def set_directory_name(set_code: str, set_name: str) -> str:
    return f"{validate_set_code(set_code)}_{safe_fs_label(set_name, fallback=set_code.upper(), max_len=64)}"


def disk_filename_for_card(
    card_id: str,
    collector_number: str,
    name: str,
    *,
    back_face: bool = False,
    ext: str = ".jpg",
) -> str:
    """Build Windows-safe disk filename (`_mtg__<set>-<num>[__back].jpg`).

    Logical gallery IDs in `master_index_v3_ids.txt` replace `_mtg__` with `_mtg:`.
    """
    if not card_id.startswith("mtg:"):
        raise MtgPullError(f"expected mtg: card_id, got {card_id!r}")
    disk_id = "mtg__" + _encode_disk_id_rest(card_id[len("mtg:") :])
    safe_num = safe_fs_label(collector_number, fallback="0", max_len=24)
    safe_name = safe_fs_label(name, fallback="Card", max_len=56)
    suffix = "__back" if back_face else ""
    return f"{safe_num}_{safe_name}_{disk_id}{suffix}{ext}"


def logical_gallery_id(set_dir_name: str, disk_filename: str) -> str:
    """Convert on-disk filename (`_mtg__...`) to canonical POSIX gallery ID (`_mtg:...`)."""
    marker = "_mtg__"
    idx = disk_filename.rfind(marker)
    if idx >= 0:
        tail = disk_filename[idx + len(marker) :]
        dot = tail.rfind(".")
        if dot > 0:
            decoded_tail = _decode_disk_id_rest(tail[:dot]) + tail[dot:]
        else:
            decoded_tail = _decode_disk_id_rest(tail)
        logical_file = disk_filename[:idx] + "_mtg:" + decoded_tail
    else:
        logical_file = disk_filename
    return f"{set_dir_name}/images/{logical_file}"


def validate_scryfall_https_url(
    url: str,
    allowed_hosts: frozenset[str] = SCRYFALL_ALLOWED_HOSTS,
) -> str:
    """Enforce strict HTTPS scheme and exact Scryfall host allowlist."""
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        raise MtgPullError(f"Refusing non-HTTPS URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise MtgPullError(f"Refusing URL with disallowed host {host!r}: {url!r}")
    if parsed.username or parsed.password:
        raise MtgPullError(f"Refusing URL with embedded credentials: {url!r}")
    return url


class _ScryfallRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_scryfall_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SCRYFALL_OPENER = build_opener(_ScryfallRedirectHandler())


def _read_capped(resp: Any, max_bytes: int = MAX_RESPONSE_BYTES, url: str = "") -> bytes:
    cl = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
    if cl is not None:
        try:
            if int(cl) > max_bytes:
                raise MtgPullError(f"Response exceeds {max_bytes} byte cap ({cl} bytes): {url}")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(min(65536, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise MtgPullError(f"Response exceeds {max_bytes} byte cap: {url}")
        chunks.append(chunk)
    return b"".join(chunks)


def scryfall_min_interval(url: str) -> float:
    """Return required minimum spacing in seconds for a Scryfall API path."""
    path = (urlsplit(url).path or "").lower()
    if any(path == p or path.startswith(p + "/") for p in _SCRYFALL_SEARCH_PATHS):
        return 0.55
    if path == _SCRYFALL_MANIFEST_PATH or path.startswith(_SCRYFALL_MANIFEST_PATH + "/"):
        return 6.2
    return _SCRYFALL_RATE_LIMIT_MIN_DELAY


def scryfall_api_get_json(url: str) -> Any:
    """Endpoint-aware rate-limited GET for `api.scryfall.com` with 429 cooldown."""
    global _LAST_API_CALL
    validate_scryfall_https_url(url)
    min_interval = scryfall_min_interval(url)
    retried_429 = False
    for attempt in range(4):
        with _API_LOCK:
            wait = (_LAST_API_CALL + min_interval) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _LAST_API_CALL = time.monotonic()
        try:
            req = Request(url, headers=API_HEADERS)
            with _SCRYFALL_OPENER.open(req, timeout=45) as resp:
                final_url = resp.geturl() or url
                validate_scryfall_https_url(final_url)
                body = _read_capped(resp, MAX_RESPONSE_BYTES, final_url)
                if resp.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return json.loads(body.decode("utf-8"))
        except MtgPullError:
            raise
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code in (400, 403, 404):
                raise MtgPullError(f"Scryfall API HTTP {code} ({url}): {exc}") from exc
            if code == 429:
                if retried_429:
                    raise MtgPullError(f"Scryfall API 429 persisted after cooldown ({url}): {exc}") from exc
                retried_429 = True
                headers = getattr(exc, "headers", None)
                ra = headers.get("Retry-After") if headers else None
                parsed_ra = parse_retry_after(
                    ra,
                    min_floor=_SCRYFALL_429_COOLDOWN_SEC,
                    max_ceiling=900.0,
                )
                time.sleep(parsed_ra if parsed_ra is not None else _SCRYFALL_429_COOLDOWN_SEC)
                continue
            if attempt == 3:
                raise MtgPullError(f"Scryfall API request failed ({url}): {exc}") from exc
            time.sleep(0.5 * (2**attempt))
    raise AssertionError("unreachable")


def load_or_fetch_sets_metadata(
    sets_cache_path: Path = DEFAULT_SETS_CACHE,
    *,
    offline: bool = False,
    live_only: bool = False,
) -> dict[str, dict[str, Any]]:
    if not live_only and sets_cache_path.is_file():
        payload = json.loads(sets_cache_path.read_text(encoding="utf-8"))
    elif offline:
        return {}
    else:
        payload = scryfall_api_get_json("https://api.scryfall.com/sets")
        if sets_cache_path:
            atomic_write_json(sets_cache_path, payload)
    rows = payload.get("data") if isinstance(payload, Mapping) else payload
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for item in rows:
        if isinstance(item, Mapping) and item.get("code"):
            code = str(item["code"]).strip().lower()
            out[code] = dict(item)
    return out


def _open_bulk_stream(bulk_path: Path):
    with bulk_path.open("rb") as probe:
        is_gz = probe.read(2) == b"\x1f\x8b"
    return gzip.open(bulk_path, "rt", encoding="utf-8") if is_gz else bulk_path.open("r", encoding="utf-8")


def iter_bulk_cards(bulk_path: Path) -> Iterable[dict[str, Any]]:
    if not bulk_path.is_file():
        raise MtgPullError(f"Scryfall bulk file does not exist: {bulk_path}")
    with _open_bulk_stream(bulk_path) as handle:
        first = handle.read(1)
        handle.seek(0)
        if first == "[":
            data = json.load(handle)
            for item in data:
                if isinstance(item, dict):
                    yield item
        else:
            for line in handle:
                stripped = line.strip().rstrip(",")
                if not stripped or stripped in ("[", "]"):
                    continue
                yield json.loads(stripped)


def fetch_live_set_cards(set_code: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    code = validate_set_code(set_code)
    set_meta = scryfall_api_get_json(f"https://api.scryfall.com/sets/{code}")
    query = urlencode({"order": "set", "q": f"e:{code} game:paper lang:en", "unique": "prints"})
    url: str | None = f"https://api.scryfall.com/cards/search?{query}"
    cards: list[dict[str, Any]] = []
    while url:
        page = scryfall_api_get_json(url)
        data = page.get("data")
        if isinstance(data, list):
            cards.extend(item for item in data if isinstance(item, dict))
        url = str(page.get("next_page")) if page.get("has_more") and page.get("next_page") else None
    if not cards:
        raise MtgPullError(f"Scryfall returned 0 paper EN cards for set {code!r}")
    return dict(set_meta), cards


def _parse_type_line(type_line: str, layout: str) -> tuple[str | None, list[str], list[str]]:
    norm_layout = (layout or "").strip().lower()
    primary_line = (type_line or "").split("//", 1)[0].strip()
    if "—" in primary_line:
        left, right = primary_line.split("—", 1)
    elif " - " in primary_line:
        left, right = primary_line.split(" - ", 1)
    else:
        left, right = primary_line, ""

    left_tokens = [tok for tok in left.split() if tok]
    subtypes = [tok for tok in right.split() if tok]

    if norm_layout in {"token", "double_faced_token"} or "Token" in left_tokens:
        supertype: str | None = "Token"
    elif norm_layout == "emblem" or "Emblem" in left_tokens:
        supertype = "Emblem"
    elif norm_layout == "art_series":
        supertype = "Art Series"
    else:
        supertype = next((st for st in MTG_SUPERTYPES if st in left_tokens), None)
        if supertype is None and left_tokens:
            supertype = left_tokens[0]

    types = [ct for ct in MTG_CARD_TYPES if ct in left_tokens]
    return supertype, types, subtypes


def compute_mtg_master_slots(
    finishes: Sequence[str],
    promo_types: Sequence[str],
    frame_effects: Sequence[str],
) -> list[str]:
    """Compute deterministic in-set Master Set variant slots (#5 -> #52)."""
    norm_finishes = [str(f).strip().lower() for f in finishes if str(f).strip()]
    promo_set = {str(p).strip().lower().replace("_", "").replace("-", "") for p in promo_types if str(p).strip()}
    effect_set = {str(e).strip().lower().replace("_", "").replace("-", "") for e in frame_effects if str(e).strip()}

    special_foil_label: str | None = None
    for token, label in SPECIAL_FOIL_PROMO_LABELS:
        clean_tok = token.strip()
        if clean_tok in promo_set or clean_tok in effect_set:
            special_foil_label = label
            break

    slots: list[str] = []
    for fin in norm_finishes:
        if fin == "nonfoil":
            label = "Non-Foil"
        elif fin == "foil":
            label = special_foil_label or "Foil"
        elif fin == "etched":
            label = "Etched"
        else:
            label = fin.replace("_", " ").title()
        if label not in slots:
            slots.append(label)
    if not slots:
        slots.append("Non-Foil")
    return slots


def _resolve_images(raw_card: Mapping[str, Any]) -> tuple[str | None, str | None, str | None, str | None]:
    """Return (front_small, front_large, front_normal_for_embedding, back_normal_for_embedding)."""
    layout = str(raw_card.get("layout") or "normal").strip().lower()
    top_uris = raw_card.get("image_uris") if isinstance(raw_card.get("image_uris"), Mapping) else None
    faces = raw_card.get("card_faces") if isinstance(raw_card.get("card_faces"), list) else []

    front_small: str | None = None
    front_large: str | None = None
    front_normal: str | None = None
    back_normal: str | None = None

    if top_uris:
        front_small = top_uris.get("small") or top_uris.get("normal")
        front_large = top_uris.get("large") or top_uris.get("normal") or top_uris.get("png")
        front_normal = top_uris.get("normal") or top_uris.get("large") or top_uris.get("small")

    if faces:
        f0 = faces[0] if isinstance(faces[0], Mapping) else {}
        u0 = f0.get("image_uris") if isinstance(f0.get("image_uris"), Mapping) else None
        if u0:
            front_small = front_small or u0.get("small") or u0.get("normal")
            front_large = front_large or u0.get("large") or u0.get("normal")
            front_normal = front_normal or u0.get("normal") or u0.get("large") or u0.get("small")
        if len(faces) >= 2 and layout in PLAYABLE_DFC_BACK_LAYOUTS:
            f1 = faces[1] if isinstance(faces[1], Mapping) else {}
            u1 = f1.get("image_uris") if isinstance(f1.get("image_uris"), Mapping) else None
            if u1:
                cand_back = u1.get("normal") or u1.get("large") or u1.get("small")
                if cand_back and cand_back != front_normal:
                    back_normal = cand_back

    return front_small, front_large, front_normal, back_normal


def convert_scryfall_card(
    raw: Mapping[str, Any],
    *,
    printed_total: int | None,
    pauper_oracle_ids: frozenset[str] = frozenset(),
    meld_results_by_scryfall_id: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    set_code = validate_set_code(str(raw.get("set") or ""))
    raw_collector = str(raw.get("collector_number") or "").strip()
    card_id = canonical_mtg_card_id(set_code, raw_collector)
    name = str(raw.get("name") or "").strip()
    if not name:
        raise MtgPullError(f"{card_id}: missing card name")

    layout = str(raw.get("layout") or "normal").strip().lower()
    set_type = str(raw.get("set_type") or "").strip().lower()
    type_line = str(raw.get("type_line") or "").strip()
    faces_raw = raw.get("card_faces") if isinstance(raw.get("card_faces"), list) else []
    if not type_line and faces_raw:
        type_line = " // ".join(
            str(f.get("type_line") or "").strip()
            for f in faces_raw
            if isinstance(f, Mapping) and str(f.get("type_line") or "").strip()
        )
    supertype, types, subtypes = _parse_type_line(type_line, layout)

    oracle_text = raw.get("oracle_text")
    if not oracle_text and faces_raw:
        face_texts = [
            str(f.get("oracle_text") or "").strip()
            for f in faces_raw
            if isinstance(f, Mapping) and str(f.get("oracle_text") or "").strip()
        ]
        oracle_text = "\n//\n".join(face_texts) if face_texts else None

    mana_cost = raw.get("mana_cost")
    if (mana_cost is None or mana_cost == "") and faces_raw:
        face_costs = [
            str(f.get("mana_cost") or "").strip()
            for f in faces_raw
            if isinstance(f, Mapping) and str(f.get("mana_cost") or "").strip()
        ]
        mana_cost = " // ".join(face_costs) if face_costs else None
    if mana_cost == "":
        mana_cost = None

    flavor_text = raw.get("flavor_text")
    if not flavor_text and faces_raw and isinstance(faces_raw[0], Mapping):
        flavor_text = faces_raw[0].get("flavor_text")

    flavor_name = raw.get("flavor_name")
    if not flavor_name and faces_raw and isinstance(faces_raw[0], Mapping):
        flavor_name = faces_raw[0].get("flavor_name")
    flavor_name = str(flavor_name).strip() if flavor_name else None

    oracle_id = raw.get("oracle_id")
    if not oracle_id and faces_raw and isinstance(faces_raw[0], Mapping):
        oracle_id = faces_raw[0].get("oracle_id")
    oracle_id = str(oracle_id).strip().lower() if oracle_id else None

    illustration_id = raw.get("illustration_id")
    if not illustration_id and faces_raw and isinstance(faces_raw[0], Mapping):
        illustration_id = faces_raw[0].get("illustration_id")
    illustration_id = str(illustration_id).strip().lower() if illustration_id else None

    raw_colors = raw.get("colors")
    if raw_colors is None and faces_raw:
        seen_c: list[str] = []
        for f in faces_raw:
            if isinstance(f, Mapping) and isinstance(f.get("colors"), list):
                for col in f["colors"]:
                    c_str = str(col).strip().upper()
                    if c_str and c_str not in seen_c:
                        seen_c.append(c_str)
        colors = seen_c
    elif isinstance(raw_colors, list):
        colors = [str(c).strip().upper() for c in raw_colors if str(c).strip()]
    else:
        colors = []

    raw_ci = raw.get("color_identity")
    color_identity = (
        [str(c).strip().upper() for c in raw_ci if str(c).strip()]
        if isinstance(raw_ci, list)
        else []
    )

    power = raw.get("power")
    toughness = raw.get("toughness")
    loyalty = raw.get("loyalty")
    defense = raw.get("defense")
    if power is None and toughness is None and faces_raw and isinstance(faces_raw[0], Mapping):
        power = faces_raw[0].get("power")
        toughness = faces_raw[0].get("toughness")
        loyalty = loyalty if loyalty is not None else faces_raw[0].get("loyalty")
        defense = defense if defense is not None else faces_raw[0].get("defense")

    if power is not None and toughness is not None:
        hp: str | None = f"{power}/{toughness}"
    elif loyalty is not None:
        hp = str(loyalty)
    elif defense is not None:
        hp = str(defense)
    else:
        hp = None

    finishes = [str(f).strip().lower() for f in (raw.get("finishes") or []) if str(f).strip()]
    if not finishes:
        finishes = ["nonfoil"]

    promo_types: list[str] = []
    for p in (raw.get("promo_types") or []):
        tok = str(p).strip().lower()
        if tok and tok not in promo_types:
            promo_types.append(tok)
    if set_code in THE_LIST_SETS and "the_list" not in promo_types and "thelist" not in promo_types:
        promo_types.append("the_list")
    if set_code in MYSTERY_BOOSTER_SETS and "mystery_booster" not in promo_types and "mysterybooster" not in promo_types:
        promo_types.append("mystery_booster")
    if "etched" in finishes and "etched" not in promo_types:
        promo_types.append("etched")

    border_color = str(raw.get("border_color") or "").strip().lower() or None
    frame_effects = [str(e).strip().lower() for e in (raw.get("frame_effects") or []) if str(e).strip()]
    if border_color == "borderless" and "borderless" not in frame_effects:
        frame_effects.append("borderless")

    frame = str(raw.get("frame") or "").strip() or None
    security_stamp = str(raw.get("security_stamp") or "").strip().lower() or None
    full_art = bool(raw.get("full_art"))

    raw_leg = raw.get("legalities") if isinstance(raw.get("legalities"), Mapping) else {}
    legalities: dict[str, str] = {}
    for fmt in KEY_LEGALITY_FORMATS:
        val = str(raw_leg.get(fmt) or "").strip().lower()
        if val and val != "not_legal":
            legalities[fmt] = val
    if oracle_id and oracle_id in pauper_oracle_ids:
        legalities["pauper"] = "legal"

    front_small, front_large, front_normal, back_normal = _resolve_images(raw)

    card_faces_out: list[dict[str, Any]] | None = None
    if len(faces_raw) >= 2:
        card_faces_out = []
        for face in faces_raw:
            if not isinstance(face, Mapping):
                continue
            f_uris = face.get("image_uris") if isinstance(face.get("image_uris"), Mapping) else {}
            face_entry: dict[str, Any] = {
                "name": face.get("name"),
                "manaCost": face.get("mana_cost") or None,
                "typeLine": face.get("type_line") or None,
                "oracleText": face.get("oracle_text") or None,
            }
            for opt_k, src_k in (
                ("flavorName", "flavor_name"),
                ("power", "power"),
                ("toughness", "toughness"),
                ("loyalty", "loyalty"),
                ("defense", "defense"),
                ("artist", "artist"),
                ("illustrationId", "illustration_id"),
            ):
                if face.get(src_k) is not None:
                    face_entry[opt_k] = face.get(src_k)
            if isinstance(face.get("colors"), list):
                face_entry["colors"] = face.get("colors")
            if f_uris:
                face_entry["smallImage"] = f_uris.get("small") or f_uris.get("normal")
                face_entry["largeImage"] = f_uris.get("large") or f_uris.get("normal")
            card_faces_out.append(face_entry)
    elif layout == "meld" and meld_results_by_scryfall_id:
        parts = raw.get("all_parts") if isinstance(raw.get("all_parts"), list) else []
        meld_target_id = next(
            (
                str(pt.get("id"))
                for pt in parts
                if isinstance(pt, Mapping)
                and pt.get("component") == "meld_result"
                and str(pt.get("id") or "") != str(raw.get("id") or "")
            ),
            None,
        )
        meld_back = meld_results_by_scryfall_id.get(meld_target_id) if meld_target_id else None
        if meld_back is not None:
            b_small, b_large, _, _ = _resolve_images(meld_back)
            card_faces_out = [
                {
                    "name": name,
                    "manaCost": mana_cost,
                    "typeLine": type_line or None,
                    "oracleText": oracle_text,
                    "power": power,
                    "toughness": toughness,
                    "artist": raw.get("artist"),
                    "illustrationId": illustration_id,
                    "smallImage": front_small,
                    "largeImage": front_large,
                },
                {
                    "name": meld_back.get("name"),
                    "manaCost": meld_back.get("mana_cost") or None,
                    "typeLine": meld_back.get("type_line") or None,
                    "oracleText": meld_back.get("oracle_text") or None,
                    "power": meld_back.get("power"),
                    "toughness": meld_back.get("toughness"),
                    "artist": meld_back.get("artist"),
                    "illustrationId": meld_back.get("illustration_id"),
                    "smallImage": b_small,
                    "largeImage": b_large,
                    "meldResultCardId": canonical_mtg_card_id(
                        str(meld_back.get("set") or set_code),
                        str(meld_back.get("collector_number") or ""),
                    ),
                },
            ]

    tcg_id = str(raw["tcgplayer_id"]) if raw.get("tcgplayer_id") is not None else None
    tcg_etched_id = str(raw["tcgplayer_etched_id"]) if raw.get("tcgplayer_etched_id") is not None else None
    cm_id = str(raw["cardmarket_id"]) if raw.get("cardmarket_id") is not None else None
    primary_tcg_id = tcg_id or tcg_etched_id

    is_aux = layout in AUX_NON_DECK_LAYOUTS or set_type in AUX_SET_TYPES or supertype in {"Token", "Emblem", "Art Series"}
    is_non_priceable = bool(is_aux and primary_tcg_id is None and cm_id is None)

    cmc_raw = raw.get("cmc")
    cmc_val = float(cmc_raw) if isinstance(cmc_raw, (int, float)) else None

    rarity_raw = str(raw.get("rarity") or "").strip()
    rarity = rarity_raw.title() if rarity_raw else None

    master_slots = compute_mtg_master_slots(finishes, promo_types, frame_effects)

    keywords = [str(k).strip() for k in (raw.get("keywords") or []) if str(k).strip()]
    produced_mana = [str(m).strip().upper() for m in (raw.get("produced_mana") or []) if str(m).strip()]
    game_changer = bool(raw.get("game_changer"))
    reserved = bool(raw.get("reserved"))
    edhrec_raw = raw.get("edhrec_rank")
    edhrec_rank = int(edhrec_raw) if isinstance(edhrec_raw, int) and edhrec_raw > 0 else None

    record: dict[str, Any] = {
        "id": card_id,
        "gameId": "mtg",
        "name": name,
        "supertype": supertype,
        "subtypes": subtypes,
        "hp": hp,
        "types": types,
        "flavorText": flavor_text,
        "flavorName": flavor_name,
        "typeLine": type_line or None,
        "oracleText": oracle_text,
        "manaCost": mana_cost,
        "cmc": cmc_val,
        "colors": colors,
        "colorIdentity": color_identity,
        "oracleId": oracle_id,
        "illustrationId": illustration_id,
        "layout": layout,
        "finishes": finishes,
        "promoTypes": promo_types,
        "frameEffects": frame_effects,
        "borderColor": border_color,
        "frame": frame,
        "securityStamp": security_stamp,
        "fullArt": full_art,
        "legalities": legalities,
        "cardFaces": card_faces_out,
        "scryfallId": str(raw.get("id") or "").strip() or None,
        "tcgplayerProductId": primary_tcg_id,
        "tcgplayerEtchedProductId": tcg_etched_id,
        "cardmarketProductId": cm_id,
        "isNonPriceable": is_non_priceable,
        "masterSlots": master_slots,
        "keywords": keywords,
        "gameChanger": game_changer,
        "reserved": reserved,
        "edhrecRank": edhrec_rank,
        "producedMana": produced_mana,
        "number": raw_collector,
        "artist": str(raw.get("artist") or "").strip() or None,
        "rarity": rarity,
        "set": {
            "id": set_code,
            "name": str(raw.get("set_name") or set_code.upper()).strip(),
            "printedTotal": printed_total,
            "releaseDate": str(raw.get("released_at") or "").strip() or None,
            "setType": set_type or None,
        },
        "images": {
            "small": front_small,
            "large": front_large,
            "normal": front_normal,
            "backNormal": back_normal,
        },
    }
    return record


def compute_set_printed_total(
    set_code: str,
    raw_cards: Sequence[Mapping[str, Any]],
    sets_meta: Mapping[str, Mapping[str, Any]],
) -> int:
    """Compute set denominator without allowing Tokens/Emblems/Art Series to inflate regular sets."""
    meta = sets_meta.get(set_code)
    if meta is not None:
        printed_size = meta.get("printed_size")
        if isinstance(printed_size, int) and printed_size > 0:
            return printed_size
    playable = [
        c
        for c in raw_cards
        if str(c.get("layout") or "normal").strip().lower() not in AUX_NON_DECK_LAYOUTS
    ]
    if playable:
        return len(playable)
    return len(raw_cards)


def _valid_image_bytes(data: bytes, *, check_pixels: bool = True) -> bool:
    if len(data) < 512 or len(data) > MAX_RESPONSE_BYTES:
        return False
    is_magic_ok = (
        data[:3] == b"\xff\xd8\xff"
        or data[:8] == b"\x89PNG\r\n\x1a\n"
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )
    if not is_magic_ok:
        return False
    if not check_pixels:
        return True
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except ImportError:
        return True
    decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if decoded is None or decoded.ndim != 3:
        return False
    h, w = decoded.shape[:2]
    if w < MIN_IMAGE_WIDTH or h < MIN_IMAGE_HEIGHT:
        return False
    if (w * h) > MAX_IMAGE_PIXELS:
        return False
    return True


class _CdnDownloader:
    """Thread-local HTTP/1.1 keep-alive downloader for `cards.scryfall.io`."""

    def __init__(self, phase01_cache: Path | None = DEFAULT_PHASE01_IMAGES) -> None:
        self._ssl = ssl.create_default_context()
        self._local = threading.local()
        self._phase01_cache = phase01_cache if (phase01_cache and phase01_cache.is_dir()) else None

    def _get_conn(self, host: str) -> http.client.HTTPSConnection:
        conns: dict[str, http.client.HTTPSConnection] | None = getattr(self._local, "conns", None)
        if conns is None:
            conns = {}
            self._local.conns = conns
        conn = conns.get(host)
        if conn is None:
            conn = http.client.HTTPSConnection(host, timeout=30, context=self._ssl)
            conns[host] = conn
        return conn

    def _drop_conn(self, host: str) -> None:
        conns: dict[str, http.client.HTTPSConnection] | None = getattr(self._local, "conns", None)
        if not conns:
            return
        conn = conns.pop(host, None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def ensure_image(self, url: str, dest: Path, scryfall_id: str | None = None, *, is_back: bool = False) -> str:
        if dest.is_file() and dest.stat().st_size >= 512:
            return "cached"
        if self._phase01_cache is not None and scryfall_id:
            p01_name = f"{scryfall_id}{'__back' if is_back else ''}.jpg"
            p01_file = self._phase01_cache / p01_name
            if p01_file.is_file() and p01_file.stat().st_size >= 512:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p01_file, dest)
                return "reused_phase01"

        validate_scryfall_https_url(url, SCRYFALL_CDN_ALLOWED_HOSTS)
        parts = urlsplit(url)
        host = parts.netloc
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        redirects_followed = 0
        for attempt in range(4):
            try:
                conn = self._get_conn(host)
                conn.request("GET", target, headers=CDN_HEADERS)
                resp = conn.getresponse()
                status = resp.status
                if status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location") or ""
                    resp.read()
                    if resp.headers.get("Connection", "").lower() == "close":
                        self._drop_conn(host)
                    redirects_followed += 1
                    if redirects_followed > 3 or not location:
                        raise MtgPullError(f"Invalid redirect chain for {url}")
                    next_url = validate_scryfall_https_url(location, SCRYFALL_CDN_ALLOWED_HOSTS)
                    nparts = urlsplit(next_url)
                    host = nparts.netloc
                    target = nparts.path + (f"?{nparts.query}" if nparts.query else "")
                    continue
                body = _read_capped(resp, MAX_RESPONSE_BYTES, url)
                if resp.headers.get("Connection", "").lower() == "close":
                    self._drop_conn(host)
                if 200 <= status < 300 and _valid_image_bytes(body):
                    atomic_write_bytes(dest, body)
                    return "downloaded"
                self._drop_conn(host)
                if status in (400, 403, 404):
                    raise MtgPullError(f"{status} image request rejected on CDN: {url}")
                if status == 429:
                    ra = resp.headers.get("Retry-After")
                    parsed_ra = parse_retry_after(
                        ra,
                        min_floor=_SCRYFALL_429_COOLDOWN_SEC,
                        max_ceiling=900.0,
                    )
                    if attempt >= 3:
                        raise MtgPullError(f"429 rate limited on CDN: {url}")
                    time.sleep(parsed_ra if parsed_ra is not None else _SCRYFALL_429_COOLDOWN_SEC)
                    continue
            except MtgPullError:
                raise
            except Exception as exc:
                self._drop_conn(host)
                if attempt == 3:
                    raise MtgPullError(f"failed to download {url} -> {dest}: {exc}") from exc
                time.sleep(0.4 * (2**attempt))
        raise MtgPullError(f"invalid image payload from {url}")


def _face_has_ready_image(obj: Mapping[str, Any]) -> bool:
    uris = obj.get("image_uris")
    if not isinstance(uris, Mapping):
        return False
    url = uris.get("normal") or uris.get("large") or uris.get("small")
    return isinstance(url, str) and bool(url.strip()) and "placeholder" not in url.lower()


def has_ready_image(card: Mapping[str, Any]) -> bool:
    image_status = str(card.get("image_status") or "").strip().lower()
    if image_status in {"missing", "placeholder"}:
        return False
    layout = str(card.get("layout") or "").strip().lower()
    faces = card.get("card_faces")
    if layout in PLAYABLE_DFC_BACK_LAYOUTS:
        if not isinstance(faces, list) or len(faces) < 2 or not (isinstance(faces[0], Mapping) and isinstance(faces[1], Mapping)):
            return False
        return _face_has_ready_image(faces[0]) and _face_has_ready_image(faces[1])
    if _face_has_ready_image(card):
        return True
    if isinstance(faces, list) and faces and isinstance(faces[0], Mapping):
        return _face_has_ready_image(faces[0])
    return False


def filter_ready_promos(cards, rule):
    """Pin a promo pull to the detector's complete batch and recheck changing live data."""
    cutoff = _parse_iso_date(rule.get("filter_released_le"))
    if cutoff is None:
        raise MtgPullError(f"Invalid promo cutoff date: {rule.get('filter_released_le')!r}")
    wanted = set(rule["new_card_ids"])
    if not wanted or len(wanted) != rule["new_cards_count"] or not rule["require_images"]:
        raise MtgPullError("Incomplete promo readiness selection")
    ready = []
    for card in cards:
        cid = canonical_mtg_card_id(card["set"], card["collector_number"])
        if cid not in wanted or not has_ready_image(card):
            continue
        released = _parse_iso_date(card.get("released_at"))
        if released is None or released > cutoff:
            continue
        ready.append(card)
    if len(ready) != len(wanted) or {canonical_mtg_card_id(c["set"], c["collector_number"]) for c in ready} != wanted:
        raise MtgPullError("Promo selection changed since detection")
    return ready


def ingest_mtg_catalog(
    *,
    data_root: Path,
    bulk_jsonl: Path | None = DEFAULT_BULK_JSONL,
    sets_cache_path: Path = DEFAULT_SETS_CACHE,
    selected_sets: Sequence[str] = (),
    readiness: Mapping[str, Any] | None = None,
    oracle_tags_json: Path | None = None,
    download_images: bool = True,
    write_per_card_json: bool = False,
    workers: int = 32,
    offline: bool = False,
    live_only: bool = False,
) -> dict[str, Any]:
    """Ingest all paper EN MTG sets (or `selected_sets`) into `data_root`."""
    if live_only and offline:
        raise MtgPullError("--live-only and --offline are mutually exclusive")
    if live_only and not selected_sets:
        raise MtgPullError("--live-only requires at least one --set-code")

    root = data_root.expanduser().resolve()
    cache_dir = root / "_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    wanted_sets = {validate_set_code(s) for s in selected_sets if str(s).strip()}
    sets_meta = load_or_fetch_sets_metadata(sets_cache_path, offline=offline, live_only=live_only)

    raw_by_set: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    pauper_oracles: set[str] = set()
    meld_results: dict[str, dict[str, Any]] = {}

    if not live_only and bulk_jsonl is not None and bulk_jsonl.is_file():
        for card in iter_bulk_cards(bulk_jsonl):
            if card.get("digital") or "paper" not in (card.get("games") or []):
                continue
            if card.get("lang") != "en":
                continue
            oid = str(card.get("oracle_id") or "").strip().lower()
            leg = card.get("legalities")
            if oid and isinstance(leg, Mapping) and str(leg.get("pauper") or "").lower() == "legal":
                pauper_oracles.add(oid)
            if card.get("layout") == "meld":
                for pt in (card.get("all_parts") or []):
                    if isinstance(pt, Mapping) and pt.get("component") == "meld_result" and pt.get("id") == card.get("id"):
                        meld_results[str(card["id"])] = card
            raw_sc = str(card.get("set") or "").strip().lower()
            if wanted_sets and raw_sc not in wanted_sets:
                continue
            sc = validate_set_code(raw_sc)
            raw_by_set[sc].append(card)

    missing_wanted = sorted(wanted_sets - set(raw_by_set))
    if missing_wanted:
        if offline:
            raise MtgPullError(f"requested MTG sets not in local bulk file while --offline: {missing_wanted}")
        for sc in missing_wanted:
            live_meta, live_cards = fetch_live_set_cards(sc)
            sets_meta[sc] = live_meta
            for card in live_cards:
                oid = str(card.get("oracle_id") or "").strip().lower()
                leg = card.get("legalities")
                if oid and isinstance(leg, Mapping) and str(leg.get("pauper") or "").lower() == "legal":
                    pauper_oracles.add(oid)
                if card.get("layout") == "meld":
                    for pt in (card.get("all_parts") or []):
                        if isinstance(pt, Mapping) and pt.get("component") == "meld_result" and pt.get("id") == card.get("id"):
                            meld_results[str(card["id"])] = card
            raw_by_set[sc].extend(live_cards)

    complete_sets = raw_by_set.copy()
    if readiness is not None:
        rules = {item["set_id"]: item for item in readiness["ready_sets"]}
        if readiness["game"] != "mtg" or set(rules) != wanted_sets or set(raw_by_set) != wanted_sets:
            raise MtgPullError("MTG pull does not match detected ready sets")
        for sc, rule in rules.items():
            if rule.get("is_open_ended"):
                raw_by_set[sc] = filter_ready_promos(raw_by_set[sc], rule)

    if oracle_tags_json is not None:
        if not oracle_tags_json.is_file():
            raise MtgPullError(f"oracle_tags JSON file not found: {oracle_tags_json}")
        raw_otags = json.loads(oracle_tags_json.read_text(encoding="utf-8"))
        oracle_tags_by_id: dict[str, list[str]] = {
            str(oid).strip().lower(): sorted({str(t).strip().lower() for t in tags if str(t).strip()})
            for oid, tags in (raw_otags.items() if isinstance(raw_otags, Mapping) else ())
            if isinstance(tags, list)
        }
    else:
        oracle_tags_by_id = {}

    if not raw_by_set:
        raise MtgPullError("no paper EN Magic sets matched selection")

    pauper_frozen = frozenset(pauper_oracles)
    seen_card_ids: dict[str, str] = {}
    image_tasks: list[tuple[str, Path, str | None, bool]] = []
    total_cards = 0
    non_priceable_cards = 0
    dfc_back_images = 0
    missing_front_images: list[str] = []

    pending_caches: list[tuple[Path, list[dict[str, Any]]]] = []
    pending_reports: list[tuple[Path, dict[str, Any]]] = []

    for set_code in sorted(raw_by_set):
        raw_cards = raw_by_set[set_code]
        set_meta = sets_meta.get(set_code) or {}
        has_fixed_printed_size = bool(int(set_meta.get("printed_size") or 0) > 0)
        set_name = str(
            set_meta.get("name")
            or raw_cards[0].get("set_name")
            or set_code.upper()
        ).strip()

        # Reuse existing folder name if already initialized so set directory names remain immutable.
        existing_dirs = sorted(
            child
            for child in root.iterdir()
            if child.is_dir() and child.name.casefold().startswith(f"{set_code}_".casefold())
        )
        if len(existing_dirs) > 1:
            raise MtgPullError(f"multiple folders match set {set_code!r}: {existing_dirs}")
        set_dir = existing_dirs[0] if existing_dirs else (root / set_directory_name(set_code, set_name))
        images_dir = set_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)

        # Load existing aggregate cache if present for monotonic additive merge!
        cache_path = cache_dir / f"{set_code}.json"
        previous_list: list[dict[str, Any]] = []
        existing_by_id: dict[str, dict[str, Any]] = {}
        if cache_path.is_file():
            old_list = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(old_list, list):
                for item in old_list:
                    if isinstance(item, dict) and item.get("id"):
                        previous_list.append(item)
                        existing_by_id[str(item["id"])] = item

        is_open_ended_pull = bool(
            readiness is not None
            and any(
                item.get("set_id") == set_code and item.get("is_open_ended")
                for item in readiness.get("ready_sets", ())
            )
        )

        # Include the whole set before readiness selection (except open-ended sets,
        # where printed_total is computed from filtered ordered_cards below so
        # unreleased spoilers do not leak into printedTotal).
        if is_open_ended_pull:
            all_cards = dict(existing_by_id)
            for rc in raw_cards:
                all_cards[canonical_mtg_card_id(set_code, rc["collector_number"])] = rc
        else:
            all_cards = dict(existing_by_id)
            for rc in complete_sets[set_code]:
                all_cards[canonical_mtg_card_id(set_code, rc["collector_number"])] = rc
        printed_total = compute_set_printed_total(set_code, list(all_cards.values()), sets_meta)

        pulled_records: list[dict[str, Any]] = []
        for raw in raw_cards:
            rec = convert_scryfall_card(
                raw,
                printed_total=printed_total,
                pauper_oracle_ids=pauper_frozen,
                meld_results_by_scryfall_id=meld_results,
            )
            cid = rec["id"]
            prev_set = seen_card_ids.get(cid)
            if prev_set is not None and prev_set != set_code:
                raise MtgPullError(f"duplicate canonical MTG card ID {cid!r} across {prev_set} and {set_code}")
            seen_card_ids[cid] = set_code

            if cid in existing_by_id:
                # Preserve any previously populated image URLs monotonically.
                old_imgs = existing_by_id[cid].get("images") or {}
                new_imgs = dict(rec.get("images") or {})
                for k in ("small", "large", "normal", "backNormal"):
                    if old_imgs.get(k):
                        new_imgs[k] = old_imgs[k]
                rec["images"] = new_imgs
            oid = rec.get("oracleId")
            if oracle_tags_by_id and oid and oid in oracle_tags_by_id:
                rec["oracleTags"] = oracle_tags_by_id[oid]
            elif cid in existing_by_id and existing_by_id[cid].get("oracleTags"):
                rec["oracleTags"] = existing_by_id[cid]["oracleTags"]
            pulled_records.append(rec)

        import pull_tcgdex_set as puller

        merge_audit = puller._new_merge_audit()
        ordered_cards = puller.merge_aggregate_cards(
            previous_list,
            pulled_records,
            audit=merge_audit,
            accept_scalar_corrections=not offline,
        )
        ordered_cards.sort(key=lambda item: str(item["id"]))
        if is_open_ended_pull and not has_fixed_printed_size:
            printed_total = compute_set_printed_total(set_code, ordered_cards, sets_meta)
        if not has_fixed_printed_size:
            for item in ordered_cards:
                if isinstance(item.get("set"), dict):
                    item["set"]["printedTotal"] = printed_total

        pulled_ids = {rec["id"] for rec in pulled_records}
        for rec in ordered_cards:
            cid = rec["id"]
            total_cards += 1
            non_priceable_cards += int(bool(rec.get("isNonPriceable")))
            if is_open_ended_pull and cid not in pulled_ids:
                continue
            imgs = rec.get("images") or {}
            front_url = imgs.get("normal") or imgs.get("large") or imgs.get("small")
            front_file = images_dir / disk_filename_for_card(
                cid, rec["number"], rec["name"], back_face=False, ext=".jpg"
            )
            if front_url:
                image_tasks.append((front_url, front_file, rec.get("scryfallId"), False))
            elif not front_file.is_file():
                missing_front_images.append(cid)

            back_url = imgs.get("backNormal")
            if back_url:
                dfc_back_images += 1
                faces = rec.get("cardFaces") or []
                back_name = (
                    str(faces[1].get("name") or rec["name"])
                    if len(faces) >= 2 and isinstance(faces[1], Mapping)
                    else rec["name"]
                )
                back_file = images_dir / disk_filename_for_card(
                    cid, rec["number"], back_name, back_face=True, ext=".jpg"
                )
                image_tasks.append((back_url, back_file, rec.get("scryfallId"), True))

            if write_per_card_json:
                per_card_json = set_dir / disk_filename_for_card(
                    cid, rec["number"], rec["name"], back_face=False, ext=".json"
                )
                atomic_write_json(per_card_json, rec)

        pending_caches.append((cache_path, ordered_cards))
        report_path = puller.pull_report_path(root, set_code)
        pending_reports.append((
            report_path,
            {
                "schema_version": puller.PULL_REPORT_SCHEMA_VERSION,
                "local_set_id": set_code,
                "remote_set_id": set_code,
                "previous_cards": len(previous_list),
                "pulled_cards": len(pulled_records),
                "output_cards": len(ordered_cards),
                "scalar_correction_policy": "fresh-network-reviewable" if not offline else "cached-fill-only",
                "summary": {
                    "fields_filled": len(merge_audit["fields_filled"]),
                    "values_corrected": len(merge_audit["values_corrected"]),
                    "conflicts": len(merge_audit["conflicts"]),
                },
                **{k: merge_audit[k] for k in puller.MERGE_EVENT_KEYS},
            },
        ))

    dl_stats = collections.Counter()
    if download_images and image_tasks:
        if offline:
            missing_offline = [str(dest) for _, dest, _, _ in image_tasks if not dest.is_file()]
            if missing_offline:
                raise MtgPullError(
                    f"--offline specified but {len(missing_offline)} images are not cached on disk "
                    f"(first: {missing_offline[:3]})"
                )
            dl_stats["cached"] = len(image_tasks)
        else:
            downloader = _CdnDownloader()
            total_imgs = len(image_tasks)
            t0 = time.perf_counter()

            def _run_one(item: tuple[str, Path, str | None, bool]) -> str:
                return downloader.ensure_image(item[0], item[1], item[2], is_back=item[3])

            completed = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                for status in pool.map(_run_one, image_tasks, chunksize=32):
                    dl_stats[status] += 1
                    completed += 1
                    if completed == total_imgs or completed % 5000 == 0:
                        dt_s = max(time.perf_counter() - t0, 1e-6)
                        print(
                            f"  MTG images: {completed:,}/{total_imgs:,} "
                            f"({completed / dt_s:.1f} img/s, {dict(dl_stats)})",
                            flush=True,
                        )

    # Write aggregate `_cache/<set_code>.json` LAST (Content Studio atomic commit marker contract!).
    for report_path, report_payload in pending_reports:
        atomic_write_json(report_path, report_payload)
    for cache_path, ordered_cards in pending_caches:
        atomic_write_json(cache_path, ordered_cards)

    return {
        "sets": len(raw_by_set),
        "cards": total_cards,
        "non_priceable_cards": non_priceable_cards,
        "pauper_oracles": len(pauper_frozen),
        "meld_results": len(meld_results),
        "front_images_scheduled": len(image_tasks) - dfc_back_images,
        "dfc_back_images_scheduled": dfc_back_images,
        "missing_upstream_front_images": missing_front_images,
        "download_stats": dict(dl_stats),
        "data_root": str(root),
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest Scryfall Magic: The Gathering sets & images into Content Studio layout.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--data-root", type=Path, default=DEFAULT_MTG_DATA_ROOT)
    parser.add_argument("--bulk-jsonl", type=Path, default=DEFAULT_BULK_JSONL)
    parser.add_argument("--readiness-json", type=Path, help="MTG detector output with exact open-ended selections")
    parser.add_argument("--sets-cache", type=Path, default=DEFAULT_SETS_CACHE)
    parser.add_argument(
        "--oracle-tags-json",
        type=Path,
        default=None,
        help="optional mapping JSON {oracle_id: [otag slugs]} for mtg-v2 functional gameplay tags",
    )
    parser.add_argument(
        "--set-code",
        action="append",
        default=[],
        help="optional set code(s) to pull; omit to ingest all paper EN sets from --bulk-jsonl",
    )
    parser.add_argument("--skip-images", action="store_true", help="write canonical caches without downloading images")
    parser.add_argument(
        "--write-per-card-json",
        action="store_true",
        help="emit per-card JSON + .pull_reports for single-set Content Studio source transactions",
    )
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument(
        "--live-only",
        action="store_true",
        help="Always fetch requested --set-code(s) live from api.scryfall.com rather than local bulk_jsonl/sets_cache.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        summary = ingest_mtg_catalog(
            data_root=args.data_root,
            bulk_jsonl=(None if args.live_only else (args.bulk_jsonl if args.bulk_jsonl.is_file() else None)),
            sets_cache_path=args.sets_cache,
            oracle_tags_json=args.oracle_tags_json,
            selected_sets=args.set_code,
            readiness=json.loads(args.readiness_json.read_bytes()) if args.readiness_json else None,
            download_images=not args.skip_images,
            write_per_card_json=args.write_per_card_json,
            workers=args.workers,
            offline=args.offline,
            live_only=args.live_only,
        )
    except MtgPullError as exc:
        print(f"MTG PULL BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
