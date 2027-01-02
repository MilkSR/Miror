#!/usr/bin/env python3
"""Build a staged, price-preserving Miror ``cards.db`` from TCGdex caches.

This is the canonical database producer for the V3 OTA content pipeline.  It is
deliberately conservative:

* the previous shipped database is opened read-only and is never modified;
* all four pricing columns are preserved by card id for existing cards by
  default, while explicit set-scoped maintenance modes can fill missing values
  or refresh them without ever replacing a known value with null;
* fresh cards accept the normalized top-level ``pricingJson`` emitted by the
  TCGdex puller, while legacy source fields provide only flat prices;
* malformed cache data, duplicate ids, schema drift, card removals, pricing
  regressions, and invalid rich-pricing payloads fail the build closed;
* the database is built and validated in a temporary file, then atomically
  moved to the requested staging output.

The default output intentionally lives outside the packaged Android assets.
Installing/publishing the staged database is a separate pipeline step, after
the database and embedding-index release bundle pass their shared gate.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import content_signature  # noqa: E402
import reprint_groups  # noqa: E402


REPO = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR = Path(r"D:\Selenite TCG Scanner\data\originals\en\_cache")
DEFAULT_OUTPUT_DB = Path(__file__).resolve().parent / "build" / "cards.db"

SCHEMA_VERSION = 6
APPLICATION_ID = 0x4D49524F  # ASCII "MIRO"
BUILDER_VERSION = "content-db-v3.3"
PRICING_SCHEMA_VERSION = 1
PRICING_MODES = ("preserve", "fill-missing", "refresh", "strip")

CARD_COLUMNS = (
    "id",
    "name",
    "supertype",
    "subtypes",
    "hp",
    "types",
    "flavorText",
    "smallImage",
    "largeImage",
    "priceMarket",
    "priceLow",
    "priceHigh",
    "pricingJson",
    "number",
    "setId",
    "setName",
    "artist",
    "rarity",
    "printedTotal",
    "releaseDate",
)
EXTENDED_EXTRA_CARD_COLUMNS = (
    "gameId",
    "flavorName",
    "typeLine",
    "oracleText",
    "manaCost",
    "cmc",
    "colors",
    "colorIdentity",
    "oracleId",
    "illustrationId",
    "layout",
    "finishes",
    "promoTypes",
    "frameEffects",
    "borderColor",
    "frame",
    "securityStamp",
    "fullArt",
    "legalitiesJson",
    "cardFacesJson",
    "scryfallId",
    "tcgplayerProductId",
    "tcgplayerEtchedProductId",
    "cardmarketProductId",
    "isNonPriceable",
    "masterSlots",
    "keywords",
    "oracleTags",
    "gameChanger",
    "reserved",
    "edhrecRank",
    "producedMana",
)
EXTENDED_V1_EXTRA_CARD_COLUMNS = EXTENDED_EXTRA_CARD_COLUMNS[:-6]
EXTENDED_V1_CARD_COLUMNS = CARD_COLUMNS + EXTENDED_V1_EXTRA_CARD_COLUMNS
EXTENDED_CARD_COLUMNS = CARD_COLUMNS + EXTENDED_EXTRA_CARD_COLUMNS
PRICE_COLUMNS = frozenset(("priceMarket", "priceLow", "priceHigh", "pricingJson"))
IMAGE_COLUMNS = frozenset(("smallImage", "largeImage"))
METADATA_COLUMNS = tuple(
    column for column in CARD_COLUMNS if column != "id" and column not in PRICE_COLUMNS
)

EXPECTED_CARD_SCHEMA = (
    ("id", "TEXT", 1, 1),
    ("name", "TEXT", 1, 0),
    ("supertype", "TEXT", 0, 0),
    ("subtypes", "TEXT", 0, 0),
    ("hp", "TEXT", 0, 0),
    ("types", "TEXT", 0, 0),
    ("flavorText", "TEXT", 0, 0),
    ("smallImage", "TEXT", 0, 0),
    ("largeImage", "TEXT", 0, 0),
    ("priceMarket", "REAL", 0, 0),
    ("priceLow", "REAL", 0, 0),
    ("priceHigh", "REAL", 0, 0),
    ("pricingJson", "TEXT", 0, 0),
    ("number", "TEXT", 0, 0),
    ("setId", "TEXT", 0, 0),
    ("setName", "TEXT", 0, 0),
    ("artist", "TEXT", 0, 0),
    ("rarity", "TEXT", 0, 0),
    ("printedTotal", "INTEGER", 0, 0),
    ("releaseDate", "TEXT", 0, 0),
)
EXPECTED_EXTENDED_EXTRA_CARD_SCHEMA = (
    ("gameId", "TEXT", 0, 0),
    ("flavorName", "TEXT", 0, 0),
    ("typeLine", "TEXT", 0, 0),
    ("oracleText", "TEXT", 0, 0),
    ("manaCost", "TEXT", 0, 0),
    ("cmc", "REAL", 0, 0),
    ("colors", "TEXT", 0, 0),
    ("colorIdentity", "TEXT", 0, 0),
    ("oracleId", "TEXT", 0, 0),
    ("illustrationId", "TEXT", 0, 0),
    ("layout", "TEXT", 0, 0),
    ("finishes", "TEXT", 0, 0),
    ("promoTypes", "TEXT", 0, 0),
    ("frameEffects", "TEXT", 0, 0),
    ("borderColor", "TEXT", 0, 0),
    ("frame", "TEXT", 0, 0),
    ("securityStamp", "TEXT", 0, 0),
    ("fullArt", "INTEGER", 0, 0),
    ("legalitiesJson", "TEXT", 0, 0),
    ("cardFacesJson", "TEXT", 0, 0),
    ("scryfallId", "TEXT", 0, 0),
    ("tcgplayerProductId", "TEXT", 0, 0),
    ("tcgplayerEtchedProductId", "TEXT", 0, 0),
    ("cardmarketProductId", "TEXT", 0, 0),
    ("isNonPriceable", "INTEGER", 0, 0),
    ("masterSlots", "TEXT", 0, 0),
    ("keywords", "TEXT", 0, 0),
    ("oracleTags", "TEXT", 0, 0),
    ("gameChanger", "INTEGER", 0, 0),
    ("reserved", "INTEGER", 0, 0),
    ("edhrecRank", "INTEGER", 0, 0),
    ("producedMana", "TEXT", 0, 0),
)
EXPECTED_EXTENDED_CARD_SCHEMA = EXPECTED_CARD_SCHEMA + EXPECTED_EXTENDED_EXTRA_CARD_SCHEMA
EXPECTED_EXTENDED_V1_CARD_SCHEMA = EXPECTED_EXTENDED_CARD_SCHEMA[:-6]

EXPECTED_COLLECTION_SCHEMA = (
    ("id", "INTEGER", 1, 1),
    ("cardId", "TEXT", 1, 0),
    ("dateAdded", "INTEGER", 1, 0),
    ("userNotes", "TEXT", 0, 0),
    ("localImagePath", "TEXT", 0, 0),
    ("printingType", "TEXT", 1, 0),
    ("isFirstEdition", "INTEGER", 1, 0),
    ("isGraded", "INTEGER", 1, 0),
    ("gradeScore", "REAL", 0, 0),
    ("rawCondition", "TEXT", 0, 0),
    ("marketPrice", "REAL", 0, 0),
    ("marketPriceSource", "TEXT", 0, 0),
    ("marketPriceUpdatedAt", "INTEGER", 0, 0),
    ("tags", "TEXT", 0, 0),
)

TCGPLAYER_VARIANT_PRIORITY = (
    "normal",
    "holofoil",
    "reverse-holofoil",
    "reverseholofoil",
    "reverse",
    "1st-edition-holofoil",
    "firsteditionholofoil",
    "1st-edition",
    "firstedition",
    "unlimited-holofoil",
    "unlimitedholofoil",
    "unlimited",
)


class BuildError(RuntimeError):
    """A release-blocking producer-contract violation."""


@dataclass(frozen=True)
class Pricing:
    market: float | None
    low: float | None
    high: float | None
    rich_json: str | None


@dataclass(frozen=True)
class CachedCard:
    payload: Mapping[str, Any]
    source: Path


@dataclass(frozen=True)
class CardIdentity:
    name_key: str
    set_id: str
    number_key: str
    remote_card_id: str | None


@dataclass(frozen=True)
class BuildSummary:
    card_count: int
    set_count: int
    previous_card_count: int
    new_card_count: int
    removed_card_count: int
    pricing_json_count: int
    market_count: int
    low_count: int
    high_count: int
    sanitized_previous_pricing_rows: int
    cache_manifest_sha256: str
    catalog_id_sha256: str
    previous_db_sha256: str
    pricing_mode: str
    pricing_update_sets: tuple[str, ...]
    changed_existing_price_count: int
    metadata_update_sets: tuple[str, ...]
    changed_existing_metadata_count: int
    corrected_existing_metadata_count: int


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant {value!r}")


def _load_json_strict(text: str, context: str) -> Any:
    try:
        return json.loads(text, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise BuildError(f"{context}: invalid JSON: {exc}") from exc


def _name_key(value: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "")).casefold().replace("&", "and")
    return "".join(char for char in normalized if char.isalnum())


def _number_key(value: Any) -> str:
    token = re.sub(r"[^a-z0-9%]", "", str(value or "").casefold())
    match = re.fullmatch(r"([a-z%]*?)0*([0-9]+)([a-z0-9]*)", token)
    if match:
        return f"{match.group(1)}{int(match.group(2))}{match.group(3)}"
    return token


def _finite_number(value: Any, context: str, *, null_on_blank: bool = True) -> float | None:
    if value is None or (null_on_blank and isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise BuildError(f"{context}: boolean is not a price")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise BuildError(f"{context}: expected a numeric value, got {value!r}") from exc
    if not math.isfinite(number):
        raise BuildError(f"{context}: price must be finite, got {value!r}")
    if number < 0:
        raise BuildError(f"{context}: price must not be negative, got {value!r}")
    return number


def _positive_number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _first_positive(mapping: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for key in keys:
        value = _positive_number(mapping.get(key))
        if value is not None:
            return value
    return None


def _variant_token(value: str) -> str:
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _ordered_variants(variants: Mapping[str, Any]) -> Iterable[tuple[str, Mapping[str, Any]]]:
    by_token: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for key, value in variants.items():
        if isinstance(key, str) and isinstance(value, Mapping):
            by_token.setdefault(_variant_token(key), (key, value))

    yielded: set[str] = set()
    for preferred in TCGPLAYER_VARIANT_PRIORITY:
        token = _variant_token(preferred)
        match = by_token.get(token)
        if match is not None and token not in yielded:
            yielded.add(token)
            yield match
    for token in sorted(by_token):
        if token not in yielded:
            yield by_token[token]


def _tcgplayer_flat(source: Any) -> tuple[float | None, float | None, float | None] | None:
    if not isinstance(source, Mapping):
        return None
    candidate = source.get("prices")
    variants = candidate if isinstance(candidate, Mapping) else source
    for _key, metrics in _ordered_variants(variants):
        market = _first_positive(
            metrics,
            ("market", "marketPrice", "avg", "trend", "mid", "midPrice", "low", "lowPrice"),
        )
        low = _first_positive(metrics, ("low", "lowPrice", "directLow", "directLowPrice"))
        high = _first_positive(metrics, ("high", "highPrice"))
        if market is not None or low is not None or high is not None:
            return market, low, high
    return None


def _cardmarket_flat(source: Any) -> tuple[float | None, float | None, float | None] | None:
    if not isinstance(source, Mapping):
        return None
    candidate = source.get("prices")
    metrics = candidate if isinstance(candidate, Mapping) else source
    market = _first_positive(
        metrics,
        ("averageSellPrice", "avg", "trendPrice", "trend", "avg30", "avg7", "avg1", "lowPrice", "low"),
    )
    low = _first_positive(metrics, ("lowPrice", "low"))
    high = _first_positive(metrics, ("highPrice", "high"))
    if market is None and low is None and high is None:
        return None
    return market, low, high


def _normalized_source_flat(
    pricing_root: Mapping[str, Any] | None,
) -> tuple[float | None, float | None, float | None] | None:
    """Use real normalized metrics for flat fields; never synthesize rich JSON."""
    if not isinstance(pricing_root, Mapping):
        return None
    sources = pricing_root.get("sources")
    if not isinstance(sources, Mapping):
        return None

    tcg = sources.get("tcgplayer")
    if isinstance(tcg, Mapping) and isinstance(tcg.get("variants"), list):
        variants = {
            str(item.get("key")): item.get("metrics")
            for item in tcg["variants"]
            if isinstance(item, Mapping) and isinstance(item.get("metrics"), Mapping)
        }
        selected = _tcgplayer_flat(variants)
        if selected is not None:
            return selected

    market = sources.get("cardmarket")
    if isinstance(market, Mapping) and isinstance(market.get("variants"), list):
        variants = [
            item for item in market["variants"]
            if isinstance(item, Mapping) and isinstance(item.get("metrics"), Mapping)
        ]
        preferred = next((item for item in variants if item.get("key") == "market"), None)
        chosen = preferred or (variants[0] if variants else None)
        if chosen is not None:
            return _cardmarket_flat(chosen["metrics"])
    return None


def _validate_normalized_source(source_name: str, source: Any, context: str) -> None:
    if not isinstance(source, Mapping):
        raise BuildError(f"{context}: sources.{source_name} must be an object")
    if "raw" in source:
        raise BuildError(f"{context}: sources.{source_name}.raw must be stripped")
    variants = source.get("variants")
    if not isinstance(variants, list):
        raise BuildError(f"{context}: sources.{source_name}.variants must be an array")
    for index, variant in enumerate(variants):
        item_context = f"{context}: sources.{source_name}.variants[{index}]"
        if not isinstance(variant, Mapping):
            raise BuildError(f"{item_context} must be an object")
        if not isinstance(variant.get("key"), str) or not variant["key"].strip():
            raise BuildError(f"{item_context}.key must be a non-empty string")
        if "label" in variant and not isinstance(variant["label"], str):
            raise BuildError(f"{item_context}.label must be a string")
        if "displayField" in variant and not isinstance(variant["displayField"], str):
            raise BuildError(f"{item_context}.displayField must be a string")
        if "displayPrice" in variant:
            display = _finite_number(variant["displayPrice"], f"{item_context}.displayPrice")
            if display is None or display <= 0:
                raise BuildError(f"{item_context}.displayPrice must be positive")
        metrics = variant.get("metrics")
        if not isinstance(metrics, Mapping):
            raise BuildError(f"{item_context}.metrics must be an object")
        for metric, value in metrics.items():
            if not isinstance(metric, str):
                raise BuildError(f"{item_context}.metrics keys must be strings")
            _finite_number(value, f"{item_context}.metrics.{metric}", null_on_blank=False)


def _normalize_rich_pricing(
    raw: Any,
    context: str,
    *,
    preserve_original_string: bool,
) -> tuple[str | None, Mapping[str, Any] | None, bool]:
    """Return normalized JSON, parsed root, and whether deprecated raw data was removed."""
    if raw is None or raw == "":
        return None, None, False
    original = raw if isinstance(raw, str) else None
    root = _load_json_strict(raw, context) if isinstance(raw, str) else raw
    if not isinstance(root, dict):
        raise BuildError(f"{context}: pricingJson must be an object or an encoded object")

    # Work on a JSON-only deep copy so the cache payload remains untouched and
    # non-serializable Python objects cannot sneak into SQLite.
    root = _load_json_strict(
        json.dumps(root, ensure_ascii=False, allow_nan=False),
        context,
    )
    removed_raw = False
    sources = root.get("sources")
    if isinstance(sources, dict):
        for source in sources.values():
            if isinstance(source, dict) and "raw" in source:
                source.pop("raw", None)
                removed_raw = True

    if root.get("schemaVersion") != PRICING_SCHEMA_VERSION:
        raise BuildError(
            f"{context}: pricingJson.schemaVersion must be {PRICING_SCHEMA_VERSION}, "
            f"got {root.get('schemaVersion')!r}"
        )
    if not isinstance(root.get("remoteCardId"), str) or not root["remoteCardId"].strip():
        raise BuildError(f"{context}: pricingJson.remoteCardId must be a non-empty string")
    if not isinstance(sources, dict) or not sources:
        raise BuildError(f"{context}: pricingJson.sources must be a non-empty object")
    for source_name, source in sources.items():
        if not isinstance(source_name, str) or not source_name:
            raise BuildError(f"{context}: pricingJson source names must be non-empty strings")
        _validate_normalized_source(source_name, source, context)
    if "variantFlags" in root and not isinstance(root["variantFlags"], dict):
        raise BuildError(f"{context}: pricingJson.variantFlags must be an object")
    if "variantsDetailed" in root and not isinstance(root["variantsDetailed"], list):
        raise BuildError(f"{context}: pricingJson.variantsDetailed must be an array")

    if preserve_original_string and original is not None and not removed_raw:
        return original, root, False
    normalized = json.dumps(root, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return normalized, root, removed_raw


def _strip_structural_pricing_json(
    raw: Any,
    card: Mapping[str, Any] | None,
    context: str,
    *,
    pack_id: str,
) -> tuple[str | None, Mapping[str, Any] | None]:
    """Strip baked-in dollar quotes while retaining non-price structural variant metadata (#17)."""
    if pack_id != "pokemon":
        return None, None
    root: dict[str, Any] = {}
    if raw is not None and raw != "":
        loaded = _load_json_strict(raw, context) if isinstance(raw, str) else raw
        if not isinstance(loaded, Mapping):
            raise BuildError(f"{context}: pricingJson must be an object or encoded object")
        root = _load_json_strict(json.dumps(dict(loaded), ensure_ascii=False, allow_nan=False), context)

    remote_id = root.get("remoteCardId")
    if not isinstance(remote_id, str) or not remote_id.strip():
        tcgdex = card.get("tcgdex") if isinstance(card, Mapping) else None
        if isinstance(tcgdex, Mapping) and isinstance(tcgdex.get("remoteCardId"), str) and tcgdex["remoteCardId"].strip():
            remote_id = tcgdex["remoteCardId"].strip()
        else:
            remote_id = None

    vf_raw = root.get("variantFlags")
    if not isinstance(vf_raw, Mapping) and isinstance(card, Mapping) and isinstance(card.get("variants"), Mapping):
        vf_raw = card.get("variants")
    vf_clean = (
        {str(k): True for k, v in vf_raw.items() if isinstance(k, str) and v is True}
        if isinstance(vf_raw, Mapping)
        else {}
    )

    vd_raw = root.get("variantsDetailed")
    if not isinstance(vd_raw, list) and isinstance(card, Mapping) and isinstance(card.get("variants_detailed"), list):
        vd_raw = card.get("variants_detailed")
    vd_clean: list[dict[str, Any]] = []
    if isinstance(vd_raw, list):
        for item in vd_raw:
            if not isinstance(item, Mapping):
                continue
            cleaned = {
                str(k): v
                for k, v in item.items()
                if k != "pricing" and v is not None and v != [] and v != {}
            }
            if cleaned:
                vd_clean.append(cleaned)

    out: dict[str, Any] = {"schemaVersion": PRICING_SCHEMA_VERSION}
    if remote_id:
        out["remoteCardId"] = remote_id
    if vf_clean:
        out["variantFlags"] = vf_clean
    if vd_clean:
        out["variantsDetailed"] = vd_clean
    for extra_key in ("cardInfo", "localized"):
        if isinstance(root.get(extra_key), Mapping) and root[extra_key]:
            out[extra_key] = root[extra_key]

    if set(out.keys()) <= {"schemaVersion", "remoteCardId"} and not vf_clean and not vd_clean:
        return None, None
    encoded = json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return encoded, out


def _price_from_cache(card: Mapping[str, Any], context: str, *, strip_prices: bool = False, pack_id: str = "pokemon") -> Pricing:
    if strip_prices:
        stripped_json, _ = _strip_structural_pricing_json(
            card.get("pricingJson"),
            card,
            f"{context}.pricingJson",
            pack_id=pack_id,
        )
        return Pricing(market=None, low=None, high=None, rich_json=stripped_json)

    rich_json, rich_root, _ = _normalize_rich_pricing(
        card.get("pricingJson"),
        f"{context}.pricingJson",
        preserve_original_string=False,
    )

    selected = _tcgplayer_flat(card.get("tcgplayer"))
    if selected is None:
        native = card.get("pricing")
        if isinstance(native, Mapping):
            selected = _tcgplayer_flat(native.get("tcgplayer"))
    if selected is None:
        selected = _normalized_source_flat(rich_root)
    if selected is None:
        selected = _cardmarket_flat(card.get("cardmarket"))
    if selected is None:
        native = card.get("pricing")
        if isinstance(native, Mapping):
            selected = _cardmarket_flat(native.get("cardmarket"))
    market, low, high = selected or (None, None, None)
    return Pricing(market=market, low=low, high=high, rich_json=rich_json)


def _table_contract(conn: sqlite3.Connection, table: str) -> tuple[tuple[str, str, int, int], ...]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return tuple((str(row[1]), str(row[2]).upper(), int(row[3]), int(row[5])) for row in rows)


def _validate_required_schema(
    conn: sqlite3.Connection,
    context: str,
    *,
    expected_extended: bool | None = None,
) -> bool:
    """Validate Room-compatible schema and return True if extended columns are present."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version != SCHEMA_VERSION:
        raise BuildError(f"{context}: PRAGMA user_version={version}; expected {SCHEMA_VERSION}")
    actual_cards = _table_contract(conn, "cards")
    if expected_extended is True:
        if actual_cards not in (EXPECTED_EXTENDED_CARD_SCHEMA, EXPECTED_EXTENDED_V1_CARD_SCHEMA):
            raise BuildError(f"{context}: cards table does not match the extended format_gen=1 schema-{SCHEMA_VERSION} contract")
        is_extended = True
    elif expected_extended is False:
        if actual_cards != EXPECTED_CARD_SCHEMA:
            raise BuildError(f"{context}: cards table does not match the schema-{SCHEMA_VERSION} app contract")
        is_extended = False
    else:
        if actual_cards == EXPECTED_CARD_SCHEMA:
            is_extended = False
        elif actual_cards in (EXPECTED_EXTENDED_CARD_SCHEMA, EXPECTED_EXTENDED_V1_CARD_SCHEMA):
            is_extended = True
        else:
            raise BuildError(f"{context}: cards table does not match the schema-{SCHEMA_VERSION} app contract")
    if _table_contract(conn, "user_collections") != EXPECTED_COLLECTION_SCHEMA:
        raise BuildError(
            f"{context}: user_collections table does not match the schema-{SCHEMA_VERSION} app contract"
        )
    return is_extended


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_previous_prices(
    path: Path,
) -> tuple[
    dict[str, Pricing],
    dict[str, CardIdentity],
    dict[str, tuple[Any, ...]],
    str,
    int,
    int | None,
]:
    if not path.is_file():
        raise BuildError(f"previous database does not exist: {path}")
    uri = f"file:{path.resolve().as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    sanitized = 0
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise BuildError(f"previous database integrity_check failed: {integrity}")
        _validate_required_schema(conn, "previous database")
        application_id = int(conn.execute("PRAGMA application_id").fetchone()[0])
        if application_id not in (0, APPLICATION_ID):
            raise BuildError(
                f"previous database application_id={application_id:#x}; expected legacy 0 or {APPLICATION_ID:#x}"
            )
        collection_count = int(conn.execute("SELECT COUNT(*) FROM user_collections").fetchone()[0])
        if collection_count:
            raise BuildError(
                f"previous database has {collection_count} user_collections rows; "
                "use the clean packaged catalog, not a user's database"
            )

        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_meta'"
        ).fetchone()
        prev_pricing_mode: str | None = None
        if has_meta:
            mode_row = conn.execute(
                "SELECT value FROM content_meta WHERE key='pricing_update_mode'"
            ).fetchone()
            if mode_row is not None:
                prev_pricing_mode = str(mode_row[0])

        result: dict[str, Pricing] = {}
        identities: dict[str, CardIdentity] = {}
        previous_rows: dict[str, tuple[Any, ...]] = {}
        existing_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(cards)")}
        has_prev_extended_v2 = all(col in existing_cols for col in EXTENDED_EXTRA_CARD_COLUMNS)
        has_prev_extended_v1 = (
            not has_prev_extended_v2
            and all(col in existing_cols for col in EXTENDED_V1_EXTRA_CARD_COLUMNS)
        )
        read_cols = (
            EXTENDED_CARD_COLUMNS
            if has_prev_extended_v2
            else EXTENDED_V1_CARD_COLUMNS
            if has_prev_extended_v1
            else CARD_COLUMNS
        )
        v2_pad = (
            (None,) * (len(EXTENDED_CARD_COLUMNS) - len(EXTENDED_V1_CARD_COLUMNS))
            if has_prev_extended_v1
            else ()
        )
        query = f"SELECT {','.join(read_cols)} FROM cards ORDER BY id"
        for row in conn.execute(query):
            card_id = str(row["id"])
            if prev_pricing_mode == "strip":
                rich_raw = row["pricingJson"]
                rich_root = (
                    _load_json_strict(rich_raw, f"previous cards[{card_id}].pricingJson")
                    if isinstance(rich_raw, str) and rich_raw
                    else None
                )
                rich = rich_raw if isinstance(rich_raw, str) and rich_raw else None
                raw_removed = False
            else:
                rich, rich_root, raw_removed = _normalize_rich_pricing(
                    row["pricingJson"],
                    f"previous cards[{card_id}].pricingJson",
                    preserve_original_string=True,
                )
            sanitized += int(raw_removed)
            result[card_id] = Pricing(
                market=_finite_number(row["priceMarket"], f"previous cards[{card_id}].priceMarket"),
                low=_finite_number(row["priceLow"], f"previous cards[{card_id}].priceLow"),
                high=_finite_number(row["priceHigh"], f"previous cards[{card_id}].priceHigh"),
                rich_json=rich,
            )
            identities[card_id] = CardIdentity(
                name_key=_name_key(row["name"]),
                set_id=str(row["setId"] or "").casefold(),
                number_key=_number_key(row["number"]),
                remote_card_id=(
                    str(rich_root.get("remoteCardId"))
                    if isinstance(rich_root, Mapping) and rich_root.get("remoteCardId")
                    else None
                ),
            )
            previous_rows[card_id] = tuple(row[column] for column in read_cols) + v2_pad
        if not result:
            raise BuildError("previous database contains no cards")
        previous_version: int | None = None
        if has_meta:
            version_row = conn.execute(
                "SELECT value FROM content_meta WHERE key='content_version'"
            ).fetchone()
            if version_row is not None:
                try:
                    previous_version = int(version_row[0])
                except (TypeError, ValueError) as exc:
                    raise BuildError(
                        f"previous database has invalid content_version {version_row[0]!r}"
                    ) from exc
        return (
            result,
            identities,
            previous_rows,
            _sha256_file(path),
            sanitized,
            previous_version,
        )
    finally:
        conn.close()


def _load_cache(cache_dir: Path) -> tuple[dict[str, CachedCard], str, set[str]]:
    if not cache_dir.is_dir():
        raise BuildError(f"canonical cache directory does not exist: {cache_dir}")
    files = sorted(cache_dir.glob("*.json"), key=lambda path: (path.name.casefold(), path.name))
    if not files:
        raise BuildError(f"canonical cache contains no JSON files: {cache_dir}")

    manifest = hashlib.sha256()
    cards: dict[str, CachedCard] = {}
    sets: set[str] = set()
    for path in files:
        raw = path.read_bytes()
        manifest.update(path.name.encode("utf-8"))
        manifest.update(b"\0")
        manifest.update(hashlib.sha256(raw).digest())
        manifest.update(b"\n")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise BuildError(f"{path}: cache file is not UTF-8: {exc}") from exc
        payload = _load_json_strict(text, str(path))
        if not isinstance(payload, list) or not payload:
            raise BuildError(f"{path}: canonical cache root must be a non-empty card array")

        file_sets: set[str] = set()
        for index, card in enumerate(payload):
            context = f"{path}[{index}]"
            if not isinstance(card, Mapping):
                raise BuildError(f"{context}: card must be an object")
            card_id = card.get("id")
            name = card.get("name")
            set_obj = card.get("set")
            set_id = set_obj.get("id") if isinstance(set_obj, Mapping) else None
            if not isinstance(card_id, str) or not card_id.strip():
                raise BuildError(f"{context}: id must be a non-empty string")
            if not isinstance(name, str) or not name.strip():
                raise BuildError(f"{context}: name must be a non-empty string")
            if not isinstance(set_id, str) or not set_id.strip():
                raise BuildError(f"{context}: set.id must be a non-empty string")
            if card_id in cards:
                raise BuildError(
                    f"duplicate card id {card_id!r}: present in both {cards[card_id].source} and {path}"
                )
            cards[card_id] = CachedCard(payload=card, source=path)
            sets.add(set_id)
            file_sets.add(set_id)
        if len(file_sets) != 1:
            raise BuildError(f"{path}: one cache file must contain exactly one set; found {sorted(file_sets)}")
    return cards, manifest.hexdigest(), sets


def _cached_identity(cached: CachedCard, card_id: str) -> CardIdentity:
    card = cached.payload
    set_obj = card.get("set")
    if not isinstance(set_obj, Mapping):
        raise BuildError(f"{cached.source}:{card_id}.set must be an object")

    remote_card_id: str | None = None
    tcgdex = card.get("tcgdex")
    if isinstance(tcgdex, Mapping) and tcgdex.get("remoteCardId"):
        remote_card_id = str(tcgdex["remoteCardId"])
    rich = card.get("pricingJson")
    if remote_card_id is None and rich:
        if isinstance(rich, str):
            rich = _load_json_strict(rich, f"{cached.source}:{card_id}.pricingJson")
        if isinstance(rich, Mapping) and rich.get("remoteCardId"):
            remote_card_id = str(rich["remoteCardId"])

    return CardIdentity(
        name_key=_name_key(card.get("name")),
        set_id=str(set_obj.get("id") or "").casefold(),
        number_key=_number_key(card.get("number")),
        remote_card_id=remote_card_id,
    )


def _validate_preserved_identity(
    card_id: str,
    previous: CardIdentity,
    current: CardIdentity,
) -> None:
    # Miror's stable identity is the canonical local card ID. Human-reviewed
    # source refreshes must be able to fix names, collector-number formatting,
    # and upstream TCGdex provenance without losing the historical price row.
    # The set namespace remains structural because it is encoded in that ID.
    if previous.set_id != current.set_id:
        raise BuildError(
            f"cache set identity changed for shipped card {card_id!r}; refusing to inherit its pricing "
            f"(previous={previous}, cache={current})"
        )


def _join_string_list(value: Any, context: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            raise BuildError(f"{context}: expected an array of strings")
        return ",".join(value)
    if isinstance(value, str):
        return value
    raise BuildError(f"{context}: expected an array of strings or string")


def _optional_integer(value: Any, context: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise BuildError(f"{context}: expected an integer")
    try:
        converted = int(value)
    except (TypeError, ValueError) as exc:
        raise BuildError(f"{context}: expected an integer, got {value!r}") from exc
    if isinstance(value, float) and value != converted:
        raise BuildError(f"{context}: expected an integer, got {value!r}")
    return converted


def _compact_json_or_none(value: Any, context: str) -> str | None:
    if value is None or value == "" or value == [] or value == {}:
        return None
    if isinstance(value, str):
        parsed = _load_json_strict(value, context)
        if parsed in (None, "", [], {}):
            return None
        return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _derive_master_slots(
    card: Mapping[str, Any],
    pricing_rich_json: str | None,
    pack_id: str,
) -> list[tuple[str, str, str]]:
    """Return ordered `(slot_label, printing_type, variant_tag)` tuples (#5, #17, #52)."""
    explicit = card.get("masterSlots")
    if isinstance(explicit, list) and explicit:
        out: list[tuple[str, str, str]] = []
        seen_labels: set[str] = set()
        for raw_label in explicit:
            label = str(raw_label or "").strip()
            if not label or label in seen_labels:
                continue
            seen_labels.add(label)
            low = label.casefold()
            if low in ("non-foil", "nonfoil"):
                out.append((label, "Non-Foil", "variant:type:non-foil"))
            elif low == "foil":
                out.append((label, "Foil", "variant:type:foil"))
            elif low in ("etched", "foil-etched", "etched foil"):
                out.append((label, "Etched", "variant:type:etched"))
            elif low == "standard":
                out.append((label, "Standard", "variant:type:normal"))
            elif low == "holo":
                out.append((label, "Holo", "variant:type:holo"))
            elif low in ("reverse holo", "rev holo"):
                out.append((label, "Rev Holo", "variant:type:reverse"))
            elif low == "1st edition":
                out.append((label, "Standard", "variant:stamp:1st-edition"))
            elif low == "1st edition holo":
                out.append((label, "Holo", "variant:stamp:1st-edition"))
            elif low == "shadowless":
                out.append((label, "Standard", "variant:subtype:shadowless"))
            elif low == "shadowless holo":
                out.append((label, "Holo", "variant:subtype:shadowless"))
            elif low == "master ball":
                out.append((label, "Rev Holo", "variant:foil:masterball"))
            elif low in ("poké ball", "poke ball"):
                out.append((label, "Rev Holo", "variant:foil:pokeball"))
            else:
                slug = re.sub(r"[^a-z0-9]+", "-", low).strip("-")
                if slug.endswith("-foil") and slug != "non-foil":
                    foil_mod = slug[: -len("-foil")]
                    out.append((label, label, f"variant:foil:{foil_mod}"))
                else:
                    out.append((label, label, f"variant:slot:{slug or 'default'}"))
        if out:
            return out

    if pack_id == "mtg":
        finishes = [str(f).strip().lower() for f in (card.get("finishes") or []) if str(f).strip()]
        out_mtg: list[tuple[str, str, str]] = []
        for fin in (finishes or ["nonfoil"]):
            if fin == "nonfoil":
                out_mtg.append(("Non-Foil", "Non-Foil", "variant:type:non-foil"))
            elif fin == "foil":
                out_mtg.append(("Foil", "Foil", "variant:type:foil"))
            elif fin == "etched":
                out_mtg.append(("Etched", "Etched", "variant:type:etched"))
        return out_mtg or [("Non-Foil", "Non-Foil", "variant:type:non-foil")]

    # Pokemon: derive from structural variantsDetailed -> variantFlags -> rarity
    parsed_pricing: Mapping[str, Any] | None = None
    if pricing_rich_json:
        try:
            loaded = json.loads(pricing_rich_json)
            if isinstance(loaded, Mapping):
                parsed_pricing = loaded
        except ValueError:
            parsed_pricing = None

    out_pkm: list[tuple[str, str, str]] = []
    seen_pkm: set[str] = set()

    def _add_pkm(label: str, ptype: str, vtag: str) -> None:
        if label not in seen_pkm:
            seen_pkm.add(label)
            out_pkm.append((label, ptype, vtag))

    vd = (
        parsed_pricing.get("variantsDetailed")
        if isinstance(parsed_pricing, Mapping) and isinstance(parsed_pricing.get("variantsDetailed"), list)
        else card.get("variants_detailed") if isinstance(card.get("variants_detailed"), list) else None
    )
    if isinstance(vd, list):
        for item in vd:
            if not isinstance(item, Mapping):
                continue
            size = str(item.get("size") or "standard").strip().lower()
            if size not in ("", "standard"):
                continue
            stamps_raw = item.get("stamp")
            stamps = (
                {str(s).strip().lower() for s in stamps_raw if str(s).strip()}
                if isinstance(stamps_raw, list)
                else {str(stamps_raw).strip().lower()} if stamps_raw else set()
            )
            if "staff" in stamps:
                continue
            vtype = str(item.get("type") or "").strip().lower()
            foil = str(item.get("foil") or "").strip().lower()
            subtype = str(item.get("subtype") or "").strip().lower()
            has_1st = "1st-edition" in stamps or "first-edition" in stamps
            if vtype == "normal":
                if has_1st:
                    _add_pkm("1st Edition", "Standard", "variant:stamp:1st-edition")
                elif subtype == "shadowless":
                    _add_pkm("Shadowless", "Standard", "variant:subtype:shadowless")
                else:
                    _add_pkm("Standard", "Standard", "variant:type:normal")
            elif vtype == "holo":
                if has_1st:
                    _add_pkm("1st Edition Holo", "Holo", "variant:stamp:1st-edition")
                elif subtype == "shadowless":
                    _add_pkm("Shadowless Holo", "Holo", "variant:subtype:shadowless")
                else:
                    _add_pkm("Holo", "Holo", "variant:type:holo")
            elif vtype == "reverse":
                if foil == "masterball":
                    _add_pkm("Master Ball", "Rev Holo", "variant:foil:masterball")
                elif foil == "pokeball":
                    _add_pkm("Poké Ball", "Rev Holo", "variant:foil:pokeball")
                else:
                    _add_pkm("Reverse Holo", "Rev Holo", "variant:type:reverse")

    if not out_pkm:
        vf = (
            parsed_pricing.get("variantFlags")
            if isinstance(parsed_pricing, Mapping) and isinstance(parsed_pricing.get("variantFlags"), Mapping)
            else card.get("variants") if isinstance(card.get("variants"), Mapping) else None
        )
        if isinstance(vf, Mapping):
            if vf.get("normal") is True:
                _add_pkm("Standard", "Standard", "variant:type:normal")
            if vf.get("holo") is True:
                _add_pkm("Holo", "Holo", "variant:type:holo")
            if vf.get("reverse") is True:
                _add_pkm("Reverse Holo", "Rev Holo", "variant:type:reverse")
            if vf.get("firstEdition") is True:
                is_holo_only = vf.get("holo") is True and vf.get("normal") is not True
                _add_pkm(
                    "1st Edition Holo" if is_holo_only else "1st Edition",
                    "Holo" if is_holo_only else "Standard",
                    "variant:stamp:1st-edition",
                )

    if not out_pkm:
        rar = str(card.get("rarity") or "").strip().lower()
        if any(tok in rar for tok in ("holo", "ultra", "illustration", "secret", "hyper", "amazing", "radiant", "shiny", "double rare")):
            _add_pkm("Holo", "Holo", "variant:type:holo")
        else:
            _add_pkm("Standard", "Standard", "variant:type:normal")
    return out_pkm


def _card_row(
    card_id: str,
    cached: CachedCard,
    pricing: Pricing,
    *,
    extended: bool = False,
    pack_id: str = "pokemon",
    master_slot_labels: Sequence[str] | None = None,
) -> tuple[Any, ...]:
    card = cached.payload
    context = f"{cached.source}:{card_id}"
    set_obj = card.get("set")
    images = card.get("images")
    if not isinstance(set_obj, Mapping):
        raise BuildError(f"{context}.set must be an object")
    if images is not None and not isinstance(images, Mapping):
        raise BuildError(f"{context}.images must be an object")
    images = images or {}
    base = (
        card_id,
        card["name"],
        card.get("supertype"),
        _join_string_list(card.get("subtypes"), f"{context}.subtypes"),
        None if card.get("hp") is None else str(card.get("hp")),
        _join_string_list(card.get("types"), f"{context}.types"),
        card.get("flavorText"),
        images.get("small"),
        images.get("large"),
        pricing.market,
        pricing.low,
        pricing.high,
        pricing.rich_json,
        None if card.get("number") is None else str(card.get("number")),
        set_obj.get("id"),
        set_obj.get("name"),
        card.get("artist"),
        card.get("rarity"),
        _optional_integer(set_obj.get("printedTotal"), f"{context}.set.printedTotal"),
        set_obj.get("releaseDate"),
    )
    if not extended:
        return base

    cmc_val = _finite_number(card.get("cmc"), f"{context}.cmc") if card.get("cmc") is not None else None
    full_art_raw = card.get("fullArt")
    full_art_int = int(bool(full_art_raw)) if full_art_raw is not None else 0
    is_non_priceable_int = int(bool(card.get("isNonPriceable")))
    edhrec_raw = card.get("edhrecRank")
    edhrec_int = int(edhrec_raw) if isinstance(edhrec_raw, int) and edhrec_raw > 0 else None
    extra = (
        str(card.get("gameId") or pack_id).strip().lower(),
        card.get("flavorName"),
        card.get("typeLine"),
        card.get("oracleText"),
        card.get("manaCost"),
        cmc_val,
        _compact_json_or_none(card.get("colors"), f"{context}.colors"),
        _compact_json_or_none(card.get("colorIdentity"), f"{context}.colorIdentity"),
        card.get("oracleId"),
        card.get("illustrationId"),
        card.get("layout"),
        _compact_json_or_none(card.get("finishes"), f"{context}.finishes"),
        _compact_json_or_none(card.get("promoTypes"), f"{context}.promoTypes"),
        _compact_json_or_none(card.get("frameEffects"), f"{context}.frameEffects"),
        card.get("borderColor"),
        card.get("frame"),
        card.get("securityStamp"),
        full_art_int,
        _compact_json_or_none(card.get("legalities") or card.get("legalitiesJson"), f"{context}.legalities"),
        _compact_json_or_none(card.get("cardFaces") or card.get("cardFacesJson"), f"{context}.cardFaces"),
        card.get("scryfallId"),
        None if card.get("tcgplayerProductId") is None else str(card.get("tcgplayerProductId")),
        None if card.get("tcgplayerEtchedProductId") is None else str(card.get("tcgplayerEtchedProductId")),
        None if card.get("cardmarketProductId") is None else str(card.get("cardmarketProductId")),
        is_non_priceable_int,
        _compact_json_or_none(list(master_slot_labels) if master_slot_labels else card.get("masterSlots"), f"{context}.masterSlots"),
        _compact_json_or_none(card.get("keywords"), f"{context}.keywords"),
        _compact_json_or_none(card.get("oracleTags"), f"{context}.oracleTags"),
        int(bool(card.get("gameChanger"))),
        int(bool(card.get("reserved"))),
        edhrec_int,
        _compact_json_or_none(card.get("producedMana"), f"{context}.producedMana"),
    )
    return base + extra


def _has_metadata_value(value: Any) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _merge_existing_metadata(
    fresh_row: tuple[Any, ...],
    previous_row: tuple[Any, ...] | None,
    *,
    allow_reviewed_corrections: bool,
) -> tuple[Any, ...]:
    if previous_row is None:
        return fresh_row
    merged = list(fresh_row)
    columns = (
        EXTENDED_CARD_COLUMNS
        if len(fresh_row) == len(EXTENDED_CARD_COLUMNS)
        else CARD_COLUMNS
    )
    merge_limit = min(len(columns), len(previous_row))
    for index in range(merge_limit):
        column = columns[index]
        if column == "id" or column in PRICE_COLUMNS:
            continue
        before = previous_row[index]
        after = fresh_row[index]
        if column in IMAGE_COLUMNS:
            # Existing image URLs are immutable in routine content builds.
            # A reviewed pull may fill a gap, but replacing a populated URL is
            # a separate manual migration because users can be offline for
            # long periods and old URLs remain their known-good fallback.
            merged[index] = (
                before
                if _has_metadata_value(before) or not _has_metadata_value(after)
                else after
            )
        elif allow_reviewed_corrections:
            # A selected/reviewed set may correct populated scalar metadata,
            # but sparse remote data is never allowed to erase a known value.
            merged[index] = after if _has_metadata_value(after) else before
        else:
            # Unselected sets are fill-only. Rebuilding the global database
            # must not turn unrelated cache drift into thousands of silent
            # metadata replacements.
            merged[index] = (
                before
                if _has_metadata_value(before) or not _has_metadata_value(after)
                else after
            )
    return tuple(merged)


def _create_schema(conn: sqlite3.Connection, *, extended: bool = False) -> None:
    extra_ddl = ""
    if extended:
        extra_ddl = """,
            gameId TEXT,
            flavorName TEXT,
            typeLine TEXT,
            oracleText TEXT,
            manaCost TEXT,
            cmc REAL,
            colors TEXT,
            colorIdentity TEXT,
            oracleId TEXT,
            illustrationId TEXT,
            layout TEXT,
            finishes TEXT,
            promoTypes TEXT,
            frameEffects TEXT,
            borderColor TEXT,
            frame TEXT,
            securityStamp TEXT,
            fullArt INTEGER,
            legalitiesJson TEXT,
            cardFacesJson TEXT,
            scryfallId TEXT,
            tcgplayerProductId TEXT,
            tcgplayerEtchedProductId TEXT,
            cardmarketProductId TEXT,
            isNonPriceable INTEGER,
            masterSlots TEXT,
            keywords TEXT,
            oracleTags TEXT,
            gameChanger INTEGER,
            reserved INTEGER,
            edhrecRank INTEGER,
            producedMana TEXT"""
    conn.executescript(
        f"""
        CREATE TABLE cards (
            id TEXT NOT NULL PRIMARY KEY,
            name TEXT NOT NULL,
            supertype TEXT,
            subtypes TEXT,
            hp TEXT,
            types TEXT,
            flavorText TEXT,
            smallImage TEXT,
            largeImage TEXT,
            priceMarket REAL,
            priceLow REAL,
            priceHigh REAL,
            pricingJson TEXT,
            number TEXT,
            setId TEXT,
            setName TEXT,
            artist TEXT,
            rarity TEXT,
            printedTotal INTEGER,
            releaseDate TEXT{extra_ddl}
        );

        CREATE TABLE user_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
            cardId TEXT NOT NULL,
            dateAdded INTEGER NOT NULL,
            userNotes TEXT,
            localImagePath TEXT,
            printingType TEXT NOT NULL,
            isFirstEdition INTEGER NOT NULL,
            isGraded INTEGER NOT NULL,
            gradeScore REAL,
            rawCondition TEXT,
            marketPrice REAL,
            marketPriceSource TEXT,
            marketPriceUpdatedAt INTEGER,
            tags TEXT,
            FOREIGN KEY(cardId) REFERENCES cards(id) ON UPDATE NO ACTION ON DELETE CASCADE
        );
        CREATE INDEX index_user_collections_cardId ON user_collections (cardId);

        CREATE TABLE content_meta (
            key TEXT PRIMARY KEY NOT NULL,
            value TEXT NOT NULL
        );
        """
    )
    if extended:
        conn.executescript(
            """
            CREATE TABLE master_slots (
                card_id TEXT NOT NULL,
                sort_order INTEGER NOT NULL,
                set_id TEXT NOT NULL,
                slot_label TEXT NOT NULL,
                printing_type TEXT,
                variant_tag TEXT,
                PRIMARY KEY(card_id, sort_order)
            ) WITHOUT ROWID;
            CREATE INDEX idx_master_slots_set_id ON master_slots(set_id);

            CREATE VIRTUAL TABLE cards_fts USING fts5(
                name,
                flavorName,
                setName,
                setId,
                number,
                artist,
                typeLine,
                oracleText,
                keywords,
                oracleTags,
                content='cards',
                content_rowid='rowid',
                tokenize='unicode61 remove_diacritics 2'
            );

            CREATE INDEX idx_cards_setId ON cards(setId);
            CREATE INDEX idx_cards_number ON cards(number);
            CREATE INDEX idx_cards_name_nocase ON cards(name COLLATE NOCASE);
            CREATE INDEX idx_cards_artist_nocase ON cards(artist COLLATE NOCASE) WHERE artist IS NOT NULL;
            CREATE INDEX idx_cards_rarity ON cards(rarity) WHERE rarity IS NOT NULL;
            CREATE INDEX idx_cards_flavorName_nocase ON cards(flavorName COLLATE NOCASE) WHERE flavorName IS NOT NULL;
            CREATE INDEX idx_cards_oracleId ON cards(oracleId) WHERE oracleId IS NOT NULL;
            CREATE INDEX idx_cards_scryfallId ON cards(scryfallId) WHERE scryfallId IS NOT NULL;
            CREATE INDEX idx_cards_tcgplayerProductId ON cards(tcgplayerProductId) WHERE tcgplayerProductId IS NOT NULL;
            CREATE INDEX idx_cards_cardmarketProductId ON cards(cardmarketProductId) WHERE cardmarketProductId IS NOT NULL;
            CREATE INDEX idx_cards_cmc ON cards(cmc) WHERE cmc IS NOT NULL;
            """
        )
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")


def _coverage(prices: Iterable[Pricing]) -> tuple[int, int, int, int]:
    rich = market = low = high = 0
    for price in prices:
        rich += int(price.rich_json is not None)
        market += int(price.market is not None)
        low += int(price.low is not None)
        high += int(price.high is not None)
    return rich, market, low, high


def _pricing_sparse(value: Any) -> bool:
    return (
        value is None
        or (isinstance(value, str) and not value.strip())
        or (isinstance(value, Mapping) and not value)
        or (isinstance(value, list) and not value)
    )


def _pricing_list_key(path: str, value: Any) -> tuple[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    field = path.rsplit(".", 1)[-1]
    key_name = "key" if field == "variants" else "variantId" if field == "variantsDetailed" else None
    key_value = value.get(key_name) if key_name else None
    if not isinstance(key_value, str) or not key_value.strip():
        return None
    return key_name, key_value.strip()


def _merge_pricing_list(existing: list[Any], fresh: list[Any], mode: str, path: str) -> list[Any]:
    if not fresh:
        return json.loads(json.dumps(existing, ensure_ascii=False, allow_nan=False))
    if not existing:
        return json.loads(json.dumps(fresh, ensure_ascii=False, allow_nan=False))

    existing_keys = [_pricing_list_key(path, item) for item in existing]
    fresh_keys = [_pricing_list_key(path, item) for item in fresh]
    if all(key is not None for key in existing_keys + fresh_keys):
        if len(set(existing_keys)) != len(existing_keys) or len(set(fresh_keys)) != len(fresh_keys):
            raise BuildError(f"{path}: normalized pricing list contains duplicate stable keys")
        fresh_by_key = {key: item for key, item in zip(fresh_keys, fresh)}
        output: list[Any] = []
        for key, item in zip(existing_keys, existing):
            assert key is not None
            candidate = fresh_by_key.get(key)
            output.append(
                _merge_pricing_value(item, candidate, mode, f"{path}[{key[1]}]")
                if candidate is not None
                else json.loads(json.dumps(item, ensure_ascii=False, allow_nan=False))
            )
        existing_key_set = set(existing_keys)
        output.extend(
            json.loads(json.dumps(item, ensure_ascii=False, allow_nan=False))
            for key, item in zip(fresh_keys, fresh)
            if key not in existing_key_set
        )
        return output

    output = json.loads(json.dumps(existing, ensure_ascii=False, allow_nan=False))
    tokens = {
        json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        for item in output
    }
    for item in fresh:
        token = json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        if token not in tokens:
            output.append(json.loads(json.dumps(item, ensure_ascii=False, allow_nan=False)))
            tokens.add(token)
    return output


def _merge_pricing_value(existing: Any, fresh: Any, mode: str, path: str) -> Any:
    if _pricing_sparse(fresh):
        return json.loads(json.dumps(existing, ensure_ascii=False, allow_nan=False))
    if _pricing_sparse(existing):
        return json.loads(json.dumps(fresh, ensure_ascii=False, allow_nan=False))
    if isinstance(existing, Mapping) and isinstance(fresh, Mapping):
        output = json.loads(json.dumps(existing, ensure_ascii=False, allow_nan=False))
        for key, value in fresh.items():
            child = f"{path}.{key}" if path else str(key)
            if key not in output:
                if not _pricing_sparse(value):
                    output[key] = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
                continue
            output[key] = _merge_pricing_value(output[key], value, mode, child)
        return output
    if isinstance(existing, list) and isinstance(fresh, list):
        return _merge_pricing_list(existing, fresh, mode, path)
    if mode == "fill-missing":
        return json.loads(json.dumps(existing, ensure_ascii=False, allow_nan=False))
    if mode == "refresh":
        return json.loads(json.dumps(fresh, ensure_ascii=False, allow_nan=False))
    raise BuildError(f"unsupported pricing merge mode: {mode!r}")


def _merge_rich_pricing(
    previous: str | None,
    fresh: str | None,
    mode: str,
) -> str | None:
    if fresh is None:
        return previous
    if previous is None:
        return fresh
    previous_root = _load_json_strict(previous, "previous pricingJson")
    fresh_root = _load_json_strict(fresh, "fresh pricingJson")
    merged = _merge_pricing_value(previous_root, fresh_root, mode, "pricingJson")
    normalized, _root, _removed = _normalize_rich_pricing(
        merged,
        "merged pricingJson",
        preserve_original_string=False,
    )
    return normalized


def _merge_existing_pricing(previous: Pricing, fresh: Pricing, mode: str) -> Pricing:
    """Apply an explicit maintenance policy without destructive null writes."""

    if mode == "preserve":
        return previous
    if mode == "fill-missing":
        return Pricing(
            market=previous.market if previous.market is not None else fresh.market,
            low=previous.low if previous.low is not None else fresh.low,
            high=previous.high if previous.high is not None else fresh.high,
            rich_json=_merge_rich_pricing(previous.rich_json, fresh.rich_json, mode),
        )
    if mode == "refresh":
        return Pricing(
            market=fresh.market if fresh.market is not None else previous.market,
            low=fresh.low if fresh.low is not None else previous.low,
            high=fresh.high if fresh.high is not None else previous.high,
            rich_json=_merge_rich_pricing(previous.rich_json, fresh.rich_json, mode),
        )
    raise BuildError(f"unsupported pricing mode: {mode!r}")


def _catalog_hash(card_ids: Iterable[str]) -> str:
    digest = hashlib.sha256()
    for card_id in sorted(card_ids, key=lambda value: (value.casefold(), value)):
        digest.update(card_id.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _validate_output(
    conn: sqlite3.Connection,
    expected_prices: Mapping[str, Pricing],
    previous_prices: Mapping[str, Pricing],
    *,
    allow_pricing_regression: bool,
    extended: bool = False,
    strip_prices: bool = False,
) -> tuple[int, int, int, int]:
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise BuildError(f"staged database integrity_check failed: {integrity}")
    _validate_required_schema(conn, "staged database", expected_extended=extended)
    application_id = int(conn.execute("PRAGMA application_id").fetchone()[0])
    if application_id != APPLICATION_ID:
        raise BuildError(
            f"staged database application_id={application_id:#x}; expected {APPLICATION_ID:#x}"
        )
    if conn.execute("SELECT COUNT(*) FROM user_collections").fetchone()[0] != 0:
        raise BuildError("staged database unexpectedly contains user collection rows")

    rows = conn.execute(
        "SELECT id, priceMarket, priceLow, priceHigh, pricingJson FROM cards ORDER BY id"
    ).fetchall()
    if len(rows) != len(expected_prices):
        raise BuildError(f"staged database has {len(rows)} cards; expected {len(expected_prices)}")
    observed: dict[str, Pricing] = {}
    for card_id, market, low, high, rich in rows:
        if strip_prices:
            if market is not None or low is not None or high is not None:
                raise BuildError(f"staged cards[{card_id}] leaked non-null scalar price in strip mode")
            if rich is not None:
                parsed = _load_json_strict(rich, f"staged cards[{card_id}].pricingJson")
                if not isinstance(parsed, Mapping) or "sources" in parsed:
                    raise BuildError(f"staged cards[{card_id}].pricingJson leaked sources in strip mode")
                for vd_item in (parsed.get("variantsDetailed") or []):
                    if isinstance(vd_item, Mapping) and "pricing" in vd_item:
                        raise BuildError(f"staged cards[{card_id}].pricingJson leaked variant pricing in strip mode")
            normalized = rich
        else:
            normalized, _root, _removed = _normalize_rich_pricing(
                rich,
                f"staged cards[{card_id}].pricingJson",
                preserve_original_string=True,
            )
        observed[str(card_id)] = Pricing(
            market=_finite_number(market, f"staged cards[{card_id}].priceMarket"),
            low=_finite_number(low, f"staged cards[{card_id}].priceLow"),
            high=_finite_number(high, f"staged cards[{card_id}].priceHigh"),
            rich_json=normalized,
        )
    if observed != dict(expected_prices):
        mismatches = [card_id for card_id in expected_prices if observed.get(card_id) != expected_prices[card_id]]
        raise BuildError(f"staged pricing round-trip mismatch for {len(mismatches)} cards; first={mismatches[:5]}")

    previous_coverage = _coverage(previous_prices.values())
    output_coverage = _coverage(observed.values())
    if not allow_pricing_regression and not strip_prices:
        labels = ("pricingJson", "priceMarket", "priceLow", "priceHigh")
        regressions = [
            f"{label} {before}->{after}"
            for label, before, after in zip(labels, previous_coverage, output_coverage)
            if after < before
        ]
        if regressions:
            raise BuildError("pricing coverage regression: " + ", ".join(regressions))
    return output_coverage


def _load_reprint_visual_inputs(
    data_root: Path | None,
    source_index_bin: Path | None,
    source_index_ids: Path | None,
) -> tuple[tuple[dict[str, int], Any] | None, dict[str, Path] | None]:
    """Load optional V3 embeddings & disk image map for visual Pokemon artwork grouping."""
    if data_root is None or not data_root.is_dir():
        return None, None
    import numpy as np
    import build_v3_global_index as idx_builder

    id_to_image: dict[str, Path] = {}
    embeddings_pair: tuple[dict[str, int], Any] | None = None
    if source_index_bin is not None and source_index_ids is not None and source_index_bin.is_file() and source_index_ids.is_file():
        gallery_ids, _ = idx_builder.parse_ids_file(source_index_ids)
        raw_bin = source_index_bin.read_bytes()
        mat = np.frombuffer(raw_bin, dtype="<f2").reshape(len(gallery_ids), idx_builder.GLOBAL_DIMENSION).astype(np.float32)
        row_by_id: dict[str, int] = {}
        for row_idx, gid in enumerate(gallery_ids):
            exact_id, face = idx_builder.exact_id_and_face_from_gallery_id(gid)
            if face == "front" and exact_id not in row_by_id:
                row_by_id[exact_id] = row_idx
                img_path = idx_builder.id_to_catalog_path(data_root, gid)
                if img_path.is_file():
                    id_to_image[exact_id] = img_path
        embeddings_pair = (row_by_id, mat)
    return embeddings_pair, (id_to_image or None)


DEFAULT_PACK_IDENTITY_REGISTRY = (
    Path(__file__).resolve().parent / "data" / "pack_identity_registry.json"
)


def _load_pack_identity_meta(
    pack_id: str,
    registry_path: Path | None,
) -> dict[str, str]:
    """Load `set_id_map_json`, `deck_set_abbrev_json`, and `scrydex_aliases_json` for content_meta."""
    effective_path = registry_path
    if effective_path is None and pack_id == content_signature.DEFAULT_PACK_ID:
        if DEFAULT_PACK_IDENTITY_REGISTRY.is_file():
            effective_path = DEFAULT_PACK_IDENTITY_REGISTRY
    if effective_path is None:
        return {}
    if not effective_path.is_file():
        raise BuildError(f"pack identity registry not found: {effective_path}")
    try:
        raw = json.loads(effective_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"invalid pack identity registry JSON: {effective_path}") from exc
    if not isinstance(raw, dict):
        raise BuildError(f"pack identity registry root must be an object: {effective_path}")
    out: dict[str, str] = {}
    mapping_pairs = (
        ("set_id_map", "set_id_map_json"),
        ("deck_set_abbrev_map", "deck_set_abbrev_json"),
        ("scrydex_aliases", "scrydex_aliases_json"),
    )
    for src_key, dst_key in mapping_pairs:
        value = raw.get(src_key)
        if isinstance(value, dict):
            out[dst_key] = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return out


def _stamp_metadata(
    conn: sqlite3.Connection,
    *,
    content_version: int,
    pack_id: str = content_signature.DEFAULT_PACK_ID,
    format_gen: int = content_signature.CURRENT_FORMAT_GEN,
    card_ids: Sequence[str],
    set_count: int,
    previous_count: int,
    removed_count: int,
    coverage: tuple[int, int, int, int],
    cache_manifest_sha256: str,
    previous_db_sha256: str,
    pricing_mode: str,
    pricing_update_sets: Sequence[str],
    changed_existing_price_count: int,
    metadata_update_sets: Sequence[str],
    changed_existing_metadata_count: int,
    corrected_existing_metadata_count: int,
    cache_cards: Mapping[str, Mapping[str, Any]] | None = None,
    id_to_image_path: Mapping[str, Path] | None = None,
    embeddings: tuple[Mapping[str, int], Any] | None = None,
    artwork_feature_cache: Path | None = None,
    write_artwork_feature_cache: Path | None = None,
    pack_identity_registry: Path | None = None,
    previous_db_path: Path | None = None,
) -> None:
    rich, market, low, high = coverage
    catalog_sha = _catalog_hash(card_ids)
    reprint_summary = reprint_groups.populate_reprint_groups(
        conn,
        cache_cards=cache_cards,
        embeddings=embeddings,
        id_to_image_path=id_to_image_path,
        artwork_feature_cache_path=artwork_feature_cache,
        write_artwork_feature_cache_path=write_artwork_feature_cache,
        previous_db_path=previous_db_path,
    )
    exact_artwork_families = int(
        conn.execute("SELECT COUNT(DISTINCT artwork_group_key) FROM card_reprint_groups").fetchone()[0]
    )
    source_label = "scryfall paper en canonical cache" if pack_id == "mtg" else "tcgdex canonical cache v2/en"
    pricing_policy = (
        "price-stripped-format-gen-1; structural-variants-retained; daily-price-feed-decoupled"
        if pricing_mode == "strip"
        else (
            f"{pricing_mode}-existing-in-approved-sets; preserve-elsewhere; "
            "never-null-overwrite; normalized-v1-for-fresh; legacy-flat-fallback"
        )
    )
    metadata = {
        "reprint_group_count": str(reprint_summary["reprint_group_count"]),
        "multi_print_group_count": str(reprint_summary["multi_print_group_count"]),
        "multi_print_card_count": str(reprint_summary["multi_print_card_count"]),
        "functional_group_count": str(reprint_summary["functional_group_count"]),
        "multi_functional_group_count": str(reprint_summary["multi_functional_group_count"]),
        "artwork_family_count": str(exact_artwork_families),
        "multi_artwork_family_count": str(reprint_summary["multi_artwork_family_count"]),
        "pack_id": pack_id,
        "format_gen": str(format_gen),
        "content_version": str(content_version),
        "schema_version": str(SCHEMA_VERSION),
        "application_id": f"0x{APPLICATION_ID:08X}",
        "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "builder": BUILDER_VERSION,
        "source": source_label,
        "pricing_policy": pricing_policy,
        "pricing_update_mode": pricing_mode,
        "pricing_update_sets": json.dumps(list(pricing_update_sets), separators=(",", ":")),
        "pricing_updated_existing_count": str(changed_existing_price_count),
        "metadata_update_sets": json.dumps(list(metadata_update_sets), separators=(",", ":")),
        "metadata_changed_existing_count": str(changed_existing_metadata_count),
        "metadata_corrected_existing_count": str(corrected_existing_metadata_count),
        "card_count": str(len(card_ids)),
        "set_count": str(set_count),
        "previous_card_count": str(previous_count),
        "new_card_count": str(len(card_ids) - previous_count + removed_count),
        "removed_card_count": str(removed_count),
        "pricing_json_count": str(rich),
        "price_market_count": str(market),
        "price_low_count": str(low),
        "price_high_count": str(high),
        "catalog_id_sha256": catalog_sha,
        "cache_manifest_sha256": cache_manifest_sha256,
        "previous_db_sha256": previous_db_sha256,
    }
    metadata.update(_load_pack_identity_meta(pack_id, pack_identity_registry))
    conn.executemany(
        "INSERT INTO content_meta(key, value) VALUES (?, ?)",
        sorted(metadata.items()),
    )


def build_database(
    *,
    cache_dir: Path,
    previous_db: Path | None,
    output_db: Path,
    content_version: int,
    required_sets: Sequence[str],
    allow_card_removals: bool,
    allow_pricing_regression: bool,
    replace_output: bool,
    dry_run: bool,
    pricing_mode: str = "preserve",
    pricing_update_sets: Sequence[str] = (),
    metadata_update_sets: Sequence[str] = (),
    pack_id: str = content_signature.DEFAULT_PACK_ID,
    format_gen: int = content_signature.CURRENT_FORMAT_GEN,
    genesis: bool = False,
    extended_schema: bool = False,
    data_root: Path | None = None,
    source_index_bin: Path | None = None,
    source_index_ids: Path | None = None,
    artwork_feature_cache: Path | None = None,
    write_artwork_feature_cache: Path | None = None,
    pack_identity_registry: Path | None = None,
) -> BuildSummary:
    try:
        canonical_pack_id = content_signature.validate_pack_id(pack_id)
    except content_signature.ContentSignatureError as exc:
        raise BuildError(str(exc)) from exc
    if isinstance(format_gen, bool) or not isinstance(format_gen, int) or format_gen < 1:
        raise BuildError(f"format_gen must be a positive integer, got {format_gen!r}")
    if pricing_mode not in PRICING_MODES:
        raise BuildError(f"pricing_mode must be one of {PRICING_MODES}, got {pricing_mode!r}")
    if genesis:
        if previous_db is not None:
            raise BuildError("--genesis cannot be combined with --previous-db")
        if content_version != 1:
            raise BuildError(f"--genesis requires --content-version 1, got {content_version}")
    elif previous_db is None:
        raise BuildError("--previous-db is required unless --genesis is passed")

    strip_prices = pricing_mode == "strip"
    use_extended = bool(extended_schema or strip_prices or canonical_pack_id != "pokemon" or genesis)
    active_columns = EXTENDED_CARD_COLUMNS if use_extended else CARD_COLUMNS

    normalized_pricing_sets = tuple(
        sorted(
            {str(value).strip() for value in pricing_update_sets if str(value).strip()},
            key=lambda value: (value.casefold(), value),
        )
    )
    if pricing_mode == "preserve" and normalized_pricing_sets:
        raise BuildError("pricing update sets require fill-missing or refresh mode")
    if pricing_mode in ("fill-missing", "refresh") and not normalized_pricing_sets:
        raise BuildError(f"pricing mode {pricing_mode!r} requires at least one pricing update set")
    pricing_set_keys = {value.casefold() for value in normalized_pricing_sets}
    normalized_metadata_sets = tuple(
        sorted(
            {str(value).strip() for value in metadata_update_sets if str(value).strip()},
            key=lambda value: (value.casefold(), value),
        )
    )
    metadata_set_keys = {value.casefold() for value in normalized_metadata_sets}

    output_resolved = output_db.resolve()
    if previous_db is not None:
        previous_resolved = previous_db.resolve()
        if previous_resolved == output_resolved:
            raise BuildError("--previous-db and --output must differ; the source database is read-only")
    if output_db.exists() and not replace_output and not dry_run:
        raise BuildError(f"output already exists: {output_db} (pass --replace-output to replace the staged output)")

    if previous_db is not None:
        (
            previous_prices,
            previous_identities,
            previous_rows,
            previous_sha,
            sanitized,
            previous_version,
        ) = _read_previous_prices(previous_db)
        if previous_version is not None and content_version <= previous_version:
            raise BuildError(
                f"content version must advance beyond the previous database: "
                f"{content_version} <= {previous_version}"
            )
    else:
        previous_prices = {}
        previous_identities = {}
        previous_rows = {}
        previous_sha = "genesis"
        sanitized = 0
        previous_version = None

    cached_cards, cache_sha, set_ids = _load_cache(cache_dir)
    missing_required = sorted(set(required_sets) - set_ids)
    if missing_required:
        raise BuildError(f"required set ids are absent from the canonical cache: {missing_required}")
    available_set_keys = {value.casefold() for value in set_ids}
    missing_pricing_sets = [
        value for value in normalized_pricing_sets if value.casefold() not in available_set_keys
    ]
    if missing_pricing_sets:
        raise BuildError(
            f"pricing update sets are absent from the canonical cache: {missing_pricing_sets}"
        )
    missing_metadata_sets = [
        value for value in normalized_metadata_sets if value.casefold() not in available_set_keys
    ]
    if missing_metadata_sets:
        raise BuildError(
            f"metadata update sets are absent from the canonical cache: {missing_metadata_sets}"
        )

    previous_ids = set(previous_prices)
    current_ids = set(cached_cards)
    removed_ids = sorted(previous_ids - current_ids)
    if removed_ids and not allow_card_removals:
        raise BuildError(
            f"canonical cache would remove {len(removed_ids)} shipped cards; "
            f"first={removed_ids[:10]} (pass --allow-card-removals only for an audited removal)"
        )

    expected_prices: dict[str, Pricing] = {}
    changed_existing_price_count = 0
    changed_existing_metadata_count = 0
    corrected_existing_metadata_count = 0
    rows: list[tuple[Any, ...]] = []
    master_slot_rows: list[tuple[str, int, str, str, str | None, str | None]] = []
    for card_id in sorted(cached_cards, key=lambda value: (value.casefold(), value)):
        cached = cached_cards[card_id]
        previous_pricing = previous_prices.get(card_id)
        if strip_prices:
            if previous_pricing is not None:
                current_identity = _cached_identity(cached, card_id)
                _validate_preserved_identity(
                    card_id,
                    previous_identities[card_id],
                    current_identity,
                )
            source_rich = (
                previous_pricing.rich_json
                if (previous_pricing is not None and previous_pricing.rich_json)
                else cached.payload.get("pricingJson")
            )
            stripped_json, _ = _strip_structural_pricing_json(
                source_rich,
                cached.payload,
                f"{cached.source}:{card_id}.pricingJson",
                pack_id=canonical_pack_id,
            )
            pricing = Pricing(market=None, low=None, high=None, rich_json=stripped_json)
            if previous_pricing is not None and pricing != previous_pricing:
                changed_existing_price_count += 1
        elif previous_pricing is None:
            pricing = _price_from_cache(cached.payload, f"{cached.source}:{card_id}")
        else:
            current_identity = _cached_identity(cached, card_id)
            _validate_preserved_identity(
                card_id,
                previous_identities[card_id],
                current_identity,
            )
            pricing = previous_pricing
            if pricing_mode != "preserve" and current_identity.set_id in pricing_set_keys:
                fresh_pricing = _price_from_cache(cached.payload, f"{cached.source}:{card_id}")
                pricing = _merge_existing_pricing(previous_pricing, fresh_pricing, pricing_mode)
                changed_existing_price_count += int(pricing != previous_pricing)
        expected_prices[card_id] = pricing

        derived_slots: list[tuple[str, str, str]] = []
        slot_labels: list[str] | None = None
        if use_extended:
            derived_slots = _derive_master_slots(cached.payload, pricing.rich_json, canonical_pack_id)
            slot_labels = [s[0] for s in derived_slots]

        fresh_row = _card_row(
            card_id,
            cached,
            pricing,
            extended=use_extended,
            pack_id=canonical_pack_id,
            master_slot_labels=slot_labels,
        )
        previous_row = previous_rows.get(card_id)
        row = _merge_existing_metadata(
            fresh_row,
            previous_row,
            allow_reviewed_corrections=(
                previous_row is not None
                and previous_identities[card_id].set_id in metadata_set_keys
            ),
        )
        if use_extended:
            ms_idx = EXTENDED_CARD_COLUMNS.index("masterSlots")
            merged_ms_raw = row[ms_idx]
            final_slots = derived_slots
            if merged_ms_raw != fresh_row[ms_idx] and isinstance(merged_ms_raw, str) and merged_ms_raw.strip():
                try:
                    merged_ms_labels = json.loads(merged_ms_raw)
                except ValueError:
                    merged_ms_labels = None
                if isinstance(merged_ms_labels, list) and merged_ms_labels:
                    final_slots = _derive_master_slots(
                        {"masterSlots": merged_ms_labels},
                        pricing.rich_json,
                        canonical_pack_id,
                    )
            set_id_str = str(row[CARD_COLUMNS.index("setId")] or "")
            for sort_order, (s_label, s_ptype, s_vtag) in enumerate(final_slots):
                master_slot_rows.append((card_id, sort_order, set_id_str, s_label, s_ptype, s_vtag))
        if previous_row is not None:
            changed_indexes = [
                index
                for index, column in enumerate(CARD_COLUMNS)
                if column in METADATA_COLUMNS and previous_row[index] != row[index]
            ]
            ext_changed_indexes: list[int] = []
            if use_extended and len(previous_row) >= len(EXTENDED_CARD_COLUMNS):
                ext_changed_indexes = [
                    index
                    for index in range(len(CARD_COLUMNS), len(EXTENDED_CARD_COLUMNS))
                    if previous_row[index] != row[index]
                ]
            if changed_indexes or ext_changed_indexes:
                changed_existing_metadata_count += 1
                if any(_has_metadata_value(previous_row[index]) for index in changed_indexes) or any(
                    _has_metadata_value(previous_row[index]) for index in ext_changed_indexes
                ):
                    corrected_existing_metadata_count += 1
        rows.append(row)

    embeddings_pair, id_to_image = _load_reprint_visual_inputs(
        data_root, source_index_bin, source_index_ids
    )

    output_db.parent.mkdir(parents=True, exist_ok=True)
    temp_handle = tempfile.NamedTemporaryFile(
        prefix=f".{output_db.name}.", suffix=".tmp", dir=output_db.parent, delete=False
    )
    temp_path = Path(temp_handle.name)
    temp_handle.close()
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(temp_path)
        conn.execute("PRAGMA page_size = 4096")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("BEGIN IMMEDIATE")
        _create_schema(conn, extended=use_extended)
        placeholders = ",".join("?" for _ in active_columns)
        conn.executemany(
            f"INSERT INTO cards ({','.join(active_columns)}) VALUES ({placeholders})",
            rows,
        )
        if use_extended:
            if master_slot_rows:
                conn.executemany(
                    """
                    INSERT INTO master_slots(card_id, sort_order, set_id, slot_label, printing_type, variant_tag)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    master_slot_rows,
                )
            conn.execute("INSERT INTO cards_fts(cards_fts) VALUES('rebuild')")
            conn.execute("INSERT INTO cards_fts(cards_fts) VALUES('optimize')")

        coverage = _coverage(expected_prices.values())
        _stamp_metadata(
            conn,
            content_version=content_version,
            pack_id=canonical_pack_id,
            format_gen=format_gen,
            card_ids=list(expected_prices),
            set_count=len(set_ids),
            previous_count=len(previous_prices),
            removed_count=len(removed_ids),
            coverage=coverage,
            cache_manifest_sha256=cache_sha,
            previous_db_sha256=previous_sha,
            pricing_mode=pricing_mode,
            pricing_update_sets=normalized_pricing_sets,
            changed_existing_price_count=changed_existing_price_count,
            metadata_update_sets=normalized_metadata_sets,
            changed_existing_metadata_count=changed_existing_metadata_count,
            corrected_existing_metadata_count=corrected_existing_metadata_count,
            cache_cards={cid: c.payload for cid, c in cached_cards.items()},
            id_to_image_path=id_to_image,
            embeddings=embeddings_pair,
            artwork_feature_cache=artwork_feature_cache,
            write_artwork_feature_cache=write_artwork_feature_cache,
            pack_identity_registry=pack_identity_registry,
            previous_db_path=previous_db,
        )
        if use_extended:
            conn.execute("ANALYZE")
        conn.commit()
        if use_extended:
            conn.execute("VACUUM")
        coverage = _validate_output(
            conn,
            expected_prices,
            previous_prices,
            allow_pricing_regression=allow_pricing_regression,
            extended=use_extended,
            strip_prices=strip_prices,
        )
        conn.close()
        conn = None

        with temp_path.open("r+b") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        if dry_run:
            temp_path.unlink()
        else:
            os.replace(temp_path, output_db)

        rich, market, low, high = coverage
        return BuildSummary(
            card_count=len(cached_cards),
            set_count=len(set_ids),
            previous_card_count=len(previous_prices),
            new_card_count=len(current_ids - previous_ids),
            removed_card_count=len(removed_ids),
            pricing_json_count=rich,
            market_count=market,
            low_count=low,
            high_count=high,
            sanitized_previous_pricing_rows=sanitized,
            cache_manifest_sha256=cache_sha,
            catalog_id_sha256=_catalog_hash(cached_cards),
            previous_db_sha256=previous_sha,
            pricing_mode=pricing_mode,
            pricing_update_sets=normalized_pricing_sets,
            changed_existing_price_count=changed_existing_price_count,
            metadata_update_sets=normalized_metadata_sets,
            changed_existing_metadata_count=changed_existing_metadata_count,
            corrected_existing_metadata_count=corrected_existing_metadata_count,
        )
    except Exception:
        if conn is not None:
            conn.rollback()
            conn.close()
        temp_path.unlink(missing_ok=True)
        Path(f"{temp_path}-journal").unlink(missing_ok=True)
        raise


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a staged schema-v6 cards.db with an explicit existing-price policy.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument(
        "--previous-db",
        type=Path,
        default=None,
        help="cards.db from the immediately previous OTA release (omit only with --genesis)",
    )
    parser.add_argument(
        "--genesis",
        action="store_true",
        help="build version 1 of a brand-new catalog pack without a previous database",
    )
    parser.add_argument(
        "--extended-schema",
        action="store_true",
        help="emit extended format_gen=1 columns, cards_fts, master_slots, filter indexes, and VACUUM",
    )
    parser.add_argument("--data-root", type=Path, default=None, help="optional catalog root for visual reprint grouping")
    parser.add_argument("--source-index-bin", type=Path, default=None, help="optional V3 gallery binary for visual reprint grouping")
    parser.add_argument("--source-index-ids", type=Path, default=None, help="optional V3 gallery IDs for visual reprint grouping")
    parser.add_argument("--artwork-feature-cache", type=Path, default=None, help="optional lossless .npz cache of (gray, mag, lab96) artwork features")
    parser.add_argument("--write-artwork-feature-cache", type=Path, default=None, help="optional path to write updated lossless .npz artwork feature cache")
    parser.add_argument("--pack-identity-registry", type=Path, default=None, help="optional pack_identity_registry.json to stamp into content_meta (defaults to scripts/ContentUpdate/data/pack_identity_registry.json for pokemon)")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DB)
    parser.add_argument(
        "--pack-id",
        default=content_signature.DEFAULT_PACK_ID,
        help="canonical pack identifier (e.g. pokemon, mtg, pokemon-jp)",
    )
    parser.add_argument(
        "--format-gen",
        type=int,
        default=content_signature.CURRENT_FORMAT_GEN,
        help="pack format generation (1 = Miror 1.0 read-only pack format)",
    )
    parser.add_argument("--content-version", type=int, required=True)
    parser.add_argument(
        "--require-set",
        action="append",
        default=[],
        metavar="LOCAL_SET_ID",
        help="fail unless this local set id is present; repeat for multiple sets",
    )
    parser.add_argument(
        "--allow-card-removals",
        action="store_true",
        help="allow audited removal of previously shipped card ids",
    )
    parser.add_argument(
        "--allow-pricing-regression",
        action="store_true",
        help="allow total coverage to fall; explicit maintenance modes still never null known values",
    )
    parser.add_argument(
        "--pricing-mode",
        choices=PRICING_MODES,
        default="preserve",
        help="existing-price policy; maintenance modes apply only to --pricing-update-set cards",
    )
    parser.add_argument(
        "--pricing-update-set",
        action="append",
        default=[],
        metavar="LOCAL_SET_ID",
        help="authorize existing-price fill/refresh for this exact set; repeat as needed",
    )
    parser.add_argument(
        "--metadata-update-set",
        action="append",
        default=[],
        metavar="LOCAL_SET_ID",
        help=(
            "authorize reviewed non-image scalar corrections for this exact set; "
            "unselected sets and all populated image URLs remain preserve/fill-only"
        ),
    )
    parser.add_argument(
        "--replace-output",
        action="store_true",
        help="atomically replace an existing staged output (never the previous database)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="build and validate a temporary database, then discard it",
    )
    args = parser.parse_args(argv)
    if args.content_version < 1:
        parser.error("--content-version must be a positive integer")
    if any(not item.strip() for item in args.require_set):
        parser.error("--require-set values must be non-empty")
    if any(not item.strip() for item in args.pricing_update_set):
        parser.error("--pricing-update-set values must be non-empty")
    if any(not item.strip() for item in args.metadata_update_set):
        parser.error("--metadata-update-set values must be non-empty")
    if args.genesis and args.previous_db is not None:
        parser.error("--genesis cannot be combined with --previous-db")
    if not args.genesis and args.previous_db is None:
        parser.error("--previous-db is required unless --genesis is passed")
    if args.pricing_mode == "preserve" and args.pricing_update_set:
        parser.error("--pricing-update-set requires --pricing-mode fill-missing or refresh")
    if args.pricing_mode in ("fill-missing", "refresh") and not args.pricing_update_set:
        parser.error(f"--pricing-mode {args.pricing_mode} requires --pricing-update-set")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        summary = build_database(
            cache_dir=args.cache_dir,
            previous_db=args.previous_db,
            output_db=args.output,
            content_version=args.content_version,
            required_sets=args.require_set,
            allow_card_removals=args.allow_card_removals,
            allow_pricing_regression=args.allow_pricing_regression,
            replace_output=args.replace_output,
            dry_run=args.dry_run,
            pricing_mode=args.pricing_mode,
            pricing_update_sets=args.pricing_update_set,
            metadata_update_sets=args.metadata_update_set,
            pack_id=args.pack_id,
            format_gen=args.format_gen,
            genesis=args.genesis,
            extended_schema=args.extended_schema,
            data_root=args.data_root,
            source_index_bin=args.source_index_bin,
            source_index_ids=args.source_index_ids,
            artwork_feature_cache=args.artwork_feature_cache,
            write_artwork_feature_cache=args.write_artwork_feature_cache,
            pack_identity_registry=args.pack_identity_registry,
        )
    except (BuildError, OSError, sqlite3.Error) as exc:
        print(f"RELEASE BLOCKED: {exc}", file=sys.stderr)
        return 1

    action = "validated (dry run)" if args.dry_run else f"staged at {args.output}"
    print(f"cards.db {action}")
    print(f"  cards: {summary.card_count:,} ({summary.new_card_count:,} new, {summary.removed_card_count:,} removed)")
    print(f"  sets: {summary.set_count:,}")
    print(
        "  pricing coverage: "
        f"rich={summary.pricing_json_count:,}, market={summary.market_count:,}, "
        f"low={summary.low_count:,}, high={summary.high_count:,}"
    )
    print(f"  previous DB sha256: {summary.previous_db_sha256}")
    print(f"  cache manifest sha256: {summary.cache_manifest_sha256}")
    print(f"  catalog id sha256: {summary.catalog_id_sha256}")
    print(
        f"  pricing mode: {summary.pricing_mode}; approved sets={list(summary.pricing_update_sets)}; "
        f"changed existing cards={summary.changed_existing_price_count:,}"
    )
    print(
        f"  metadata approved sets={list(summary.metadata_update_sets)}; "
        f"changed existing cards={summary.changed_existing_metadata_count:,}; "
        f"corrected populated rows={summary.corrected_existing_metadata_count:,}"
    )
    if summary.sanitized_previous_pricing_rows:
        print(
            f"  sanitized deprecated sources.*.raw from "
            f"{summary.sanitized_previous_pricing_rows:,} carried pricing rows"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
