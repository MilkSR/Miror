"""Fail-closed verifier for a staged Miror OTA content release.

The OTA contract deliberately contains only three files.  PrintLens family
and detail assets remain bundled with an app release, so this verifier proves
that a new global gallery preserves the row ledger those older APKs already
know while the database remains readable and price-compatible.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sqlite3
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

try:
    from .sigil_identity_codec import (
        NUMERIC_SUFFIX,
        PhysicalEntry,
        SigilIdentityCodecError,
        _split_groupable_card_id as split_groupable_card_id,
        decode_manifest as decode_sigil_identity_manifest,
        encode_manifest as encode_sigil_identity_manifest,
    )
except ImportError:
    from sigil_identity_codec import (
        NUMERIC_SUFFIX,
        PhysicalEntry,
        SigilIdentityCodecError,
        _split_groupable_card_id as split_groupable_card_id,
        decode_manifest as decode_sigil_identity_manifest,
        encode_manifest as encode_sigil_identity_manifest,
    )


CARDS_DB = "cards.db"
INDEX_BIN = "master_index_v3.bin"
INDEX_IDS = "master_index_v3_ids.txt"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import content_signature  # noqa: E402

OTA_FILES = (CARDS_DB, INDEX_BIN, INDEX_IDS)
GLOBAL_DIMENSION = 512
ROW_BYTES = GLOBAL_DIMENSION * 2
SCHEMA_VERSION = 6
APPLICATION_ID = 0x4D49524F
DEPLOYED_TFLITE_SHA256 = (
    "BE1B51453BB57367A288A292E21953E3F1107C0CD659E89FB4D720CE691F227A"
)
DEPLOYED_CLAMP_FP32_TFLITE_SHA256 = (
    "93FC2B3F714521C7E106B866FC4850F7FEEF202C3C573E973041230A5DC55222"
)
LEGACY_611_TFLITE_SHA256 = (
    "0B22F7C4A4569198BEFCFA890140A18B14054111F4C692EF5B1FCCEBFD502DD0"
)
ACCEPTED_CANDIDATE_TFLITE_SHA256S = frozenset({
    DEPLOYED_TFLITE_SHA256,
    DEPLOYED_CLAMP_FP32_TFLITE_SHA256,
})
ACCEPTED_BASELINE_TFLITE_SHA256S = frozenset({
    DEPLOYED_TFLITE_SHA256,
    DEPLOYED_CLAMP_FP32_TFLITE_SHA256,
    LEGACY_611_TFLITE_SHA256,
})
PRICING_MODES = ("preserve", "fill-missing", "refresh", "strip")
REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLED_ASSET_VERSION_FILES = {
    "Android": REPO_ROOT
    / "composeApp"
    / "src"
    / "androidMain"
    / "kotlin"
    / "com"
    / "selenite"
    / "scanner"
    / "data"
    / "DatabaseSyncManager.kt",
    "iOS": REPO_ROOT
    / "composeApp"
    / "src"
    / "iosMain"
    / "kotlin"
    / "com"
    / "selenite"
    / "scanner"
    / "data"
    / "DatabaseSyncManager.kt",
}
CURRENT_ASSET_VERSION_PATTERN = re.compile(
    r"\bconst\s+val\s+CURRENT_ASSET_VERSION\s*=\s*(-?\d+)\b"
)
LEGACY_BUNDLED_POKEMON_VERSION_PATTERN = re.compile(
    r"\bconst\s+val\s+LEGACY_BUNDLED_POKEMON_VERSION\s*=\s*(-?\d+)\b"
)

CARD_SCHEMA = (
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
EXTENDED_EXTRA_CARD_SCHEMA = (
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
)
EXTENDED_CARD_SCHEMA = CARD_SCHEMA + EXTENDED_EXTRA_CARD_SCHEMA
EXTENDED_METADATA_COLUMNS = tuple(col[0] for col in EXTENDED_EXTRA_CARD_SCHEMA)
EXTENDED_V2_METADATA_COLUMNS = EXTENDED_METADATA_COLUMNS + tuple(
    col[0] for col in (
        ("keywords", "TEXT", 0, 0),
        ("oracleTags", "TEXT", 0, 0),
        ("gameChanger", "INTEGER", 0, 0),
        ("reserved", "INTEGER", 0, 0),
        ("edhrecRank", "INTEGER", 0, 0),
        ("producedMana", "TEXT", 0, 0),
    )
)
PACK_METADATA_JSON_KEYS = (
    "set_id_map_json",
    "deck_set_abbrev_json",
    "scrydex_aliases_json",
)
MINIMUM_ANCHOR_COSINE = 0.995
EXTENDED_V2_EXTRA_CARD_SCHEMA = (
    ("keywords", "TEXT", 0, 0),
    ("oracleTags", "TEXT", 0, 0),
    ("gameChanger", "INTEGER", 0, 0),
    ("reserved", "INTEGER", 0, 0),
    ("edhrecRank", "INTEGER", 0, 0),
    ("producedMana", "TEXT", 0, 0),
)
EXTENDED_V2_CARD_SCHEMA = EXTENDED_CARD_SCHEMA + EXTENDED_V2_EXTRA_CARD_SCHEMA

COLLECTION_SCHEMA = (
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
CARD_METADATA_COLUMNS = (
    "name",
    "supertype",
    "subtypes",
    "hp",
    "types",
    "flavorText",
    "smallImage",
    "largeImage",
    "number",
    "setId",
    "setName",
    "artist",
    "rarity",
    "printedTotal",
    "releaseDate",
)
IMAGE_METADATA_COLUMNS = frozenset(("smallImage", "largeImage"))


class VerificationError(RuntimeError):
    """A release contract violation."""


def read_bundled_asset_versions(
    version_files: Mapping[str, Path] | None = None,
) -> dict[str, int]:
    """Read each platform's shipping bundled content floor (`0` in lean 1.0 unbundled builds)."""

    files = BUNDLED_ASSET_VERSION_FILES if version_files is None else version_files
    missing_platforms = {"Android", "iOS"} - set(files)
    if missing_platforms:
        raise VerificationError(
            "missing bundled CURRENT_ASSET_VERSION source(s): "
            f"{sorted(missing_platforms)}"
        )
    versions: dict[str, int] = {}
    for platform, source in files.items():
        try:
            text = source.read_text(encoding="utf-8")
        except OSError as exc:
            raise VerificationError(
                f"cannot read {platform} CURRENT_ASSET_VERSION source: {source} ({exc})"
            ) from exc
        matches = CURRENT_ASSET_VERSION_PATTERN.findall(text)
        if len(matches) != 1:
            raise VerificationError(
                f"expected exactly one {platform} CURRENT_ASSET_VERSION in {source}; "
                f"found {len(matches)}"
            )
        version = int(matches[0])
        if version < 0:
            raise VerificationError(
                f"{platform} CURRENT_ASSET_VERSION must be non-negative in {source}: {version}"
            )
        versions[platform] = version
    return versions


def read_pokemon_bootstrap_floors(
    version_files: Mapping[str, Path] | None = None,
) -> dict[str, int]:
    """Effective Pokemon legacy bootstrap floor per platform (`max(CURRENT_ASSET_VERSION, LEGACY_BUNDLED_POKEMON_VERSION)`)."""

    files = BUNDLED_ASSET_VERSION_FILES if version_files is None else version_files
    bundled = read_bundled_asset_versions(files)
    floors: dict[str, int] = {}
    for platform, current in bundled.items():
        text = files[platform].read_text(encoding="utf-8")
        legacy_matches = LEGACY_BUNDLED_POKEMON_VERSION_PATTERN.findall(text)
        if len(legacy_matches) > 1 or (current == 0 and not legacy_matches):
            raise VerificationError(
                f"expected one {platform} LEGACY_BUNDLED_POKEMON_VERSION in {files[platform]}"
            )
        legacy_floor = int(legacy_matches[0]) if legacy_matches else 0
        if legacy_matches and legacy_floor <= 0:
            raise VerificationError(
                f"{platform} LEGACY_BUNDLED_POKEMON_VERSION must be positive: {legacy_floor}"
            )
        floors[platform] = max(current, legacy_floor)
    return floors


def validate_legacy_bootstrap_content_version(
    expected_version: int,
    *,
    allow_legacy_baseline: bool,
    version_files: Mapping[str, Path] | None = None,
) -> dict[str, int]:
    """Keep the first canonical OTA newer than every bundled/legacy 0.17 app baseline."""

    if not allow_legacy_baseline:
        return {}
    versions = read_pokemon_bootstrap_floors(version_files)
    bundled_floor = max(versions.values())
    if expected_version <= bundled_floor:
        details = ", ".join(f"{name}={value}" for name, value in versions.items())
        raise VerificationError(
            "legacy bootstrap content version must be greater than every bundled "
            f"CURRENT_ASSET_VERSION: {expected_version} <= {bundled_floor} ({details})"
        )
    return versions


@dataclass(frozen=True)
class DbSnapshot:
    ids: frozenset[str]
    set_ids: frozenset[str]
    card_sets: Mapping[str, str]
    prices: Mapping[str, tuple[Any, Any, Any, Any]]
    metadata: Mapping[str, tuple[Any, ...]]
    content_meta: Mapping[str, str]
    coverage: tuple[int, int, int, int]
    is_extended_schema: bool = False
    has_fts: bool = False
    has_reprint_groups: bool = False
    reprint_group_rows: int = 0
    artwork_distinct_groups: int | None = None
    has_master_slots: bool = False
    master_slot_card_count: int = 0
    freelist_count: int = 0
    extended_metadata: Mapping[str, tuple[Any, ...]] | None = None
    extended_metadata_columns: tuple[str, ...] = ()


def gzip9_file_size(path: Path) -> int:
    compressor = zlib.compressobj(level=9, wbits=31)
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            size += len(compressor.compress(chunk))
    size += len(compressor.flush())
    return size


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def sha256_ids_body(path: Path) -> str:
    """Digest of the ids **body**, excluding any trailing release-signature line.

    `cards.db` records `index_ids_sha256` at stamp time, which necessarily precedes
    signing -- the database's own digest is one of the three the signature covers, so
    stamping afterwards would invalidate it. The body digest is therefore the only value
    that can be both recorded then and re-derived now. It equals the whole-file digest
    for an unsigned file, so pre-signing baselines still verify unchanged.
    """
    return hashlib.sha256(content_signature.ids_body_bytes(path)).hexdigest().upper()


def require_file(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_file() or resolved.stat().st_size <= 0:
        raise VerificationError(f"{label} is missing or empty: {resolved}")
    return resolved


def validate_release_directory(path: Path) -> dict[str, Path]:
    root = path.expanduser().resolve()
    if not root.is_dir():
        raise VerificationError(f"release directory does not exist: {root}")
    observed = {entry.name for entry in root.iterdir()}
    expected = set(OTA_FILES)
    if observed != expected:
        raise VerificationError(
            f"release directory must contain exactly {list(OTA_FILES)}; "
            f"missing={sorted(expected - observed)}, extra={sorted(observed - expected)}"
        )
    return {name: require_file(root / name, f"release {name}") for name in OTA_FILES}


def load_ids(path: Path) -> tuple[str, ...]:
    payload = require_file(path, "gallery ids").read_bytes()
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise VerificationError(f"gallery ids are not UTF-8: {path}") from exc
    if "\r" in text.replace("\r\n", ""):
        raise VerificationError("gallery ids contain a bare carriage return")
    normalized = text.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        raise VerificationError("gallery ids must end in a line delimiter")
    # The trailing release-signature line is metadata, not a gallery row. It must be
    # dropped before the row count is taken: that count sizes the .bin byte assertion
    # here and the runtime fp16 gallery in MLManager, and PrintLens addresses the gallery
    # by row position. See content_signature.py.
    rows = tuple(row for row in normalized.splitlines() if not row.strip().startswith("#"))
    if not rows or any(not row or row != row.strip() for row in rows):
        raise VerificationError("gallery ids contain an empty/whitespace-padded row")
    folded: dict[str, str] = {}
    for row in rows:
        pure = PurePosixPath(row)
        if (
            pure.is_absolute()
            or len(pure.parts) < 3
            or pure.parts[1] != "images"
            or any(part in {"", ".", ".."} for part in pure.parts)
        ):
            raise VerificationError(f"unsafe/noncanonical gallery id: {row!r}")
        old = folded.get(row.casefold())
        if old is not None:
            raise VerificationError(f"duplicate/case-colliding gallery ids: {old!r}, {row!r}")
        folded[row.casefold()] = row
    return rows


_FILENAME_ID_ESCAPE_RE = re.compile(r"~u([0-9a-f]{1,6})~", re.IGNORECASE)


def decode_filename_id_token(value: str) -> str:
    if "~u" not in value.lower():
        return value

    def _replace(match: re.Match[str]) -> str:
        cp = int(match.group(1), 16)
        if cp <= 0 or cp > 0x10FFFF or (0xD800 <= cp <= 0xDFFF):
            raise VerificationError(f"invalid escaped code point in gallery row: {value!r}")
        return chr(cp)

    return _FILENAME_ID_ESCAPE_RE.sub(_replace, value)


def exact_id_and_face_from_gallery_id(gallery_id: str) -> tuple[str, str]:
    pure = PurePosixPath(gallery_id)
    stem = pure.stem
    if re.search(r"__back$", stem, re.IGNORECASE):
        face = "back"
        stem = stem[:-6]
    else:
        face = "front"
    set_id = pure.parts[0].split("_", 1)[0]
    if ":" in set_id:
        set_id = set_id.split(":", 1)[1]
    # Support `<packId>:<setId>-<cardId>` (or `_<packId>__<setId>-<cardId>`) suffixes as well as
    # unprefixed Pokemon `_%s-` suffixes (`_sv1-1.jpg`). Match directly on `stem` with IGNORECASE
    # so 1-to-N Unicode casefolding (e.g. `ß` -> `ss`) never shifts slice offsets.
    prefixed_matches = list(
        re.finditer(
            r"_([a-z0-9]+(?:-[a-z0-9]+)*)(?::|__)(" + re.escape(set_id) + r"-)",
            stem,
            re.IGNORECASE,
        )
    )
    if prefixed_matches:
        last_match = prefixed_matches[-1]
        pack_part = last_match.group(1)
        rest_part = decode_filename_id_token(stem[last_match.start(2) :])
        exact_id = f"{pack_part}:{rest_part}"
    else:
        marker_matches = list(
            re.finditer(r"_" + re.escape(set_id) + r"-", stem, re.IGNORECASE)
        )
        if not marker_matches:
            raise VerificationError(
                "gallery filename must end in '_<set-id>-<card-id>.<extension>': "
                f"{gallery_id!r}"
            )
        exact_id = decode_filename_id_token(stem[marker_matches[-1].start() + 1 :])
    if not exact_id or "/" in exact_id or "\\" in exact_id:
        raise VerificationError(f"invalid exact-id suffix in gallery row: {gallery_id!r}")
    return exact_id, face


def exact_id_from_gallery_id(gallery_id: str) -> str:
    return exact_id_and_face_from_gallery_id(gallery_id)[0]


def validate_index(path: Path, ids: Sequence[str]) -> tuple[float, float]:
    binary = require_file(path, "gallery binary")
    expected = len(ids) * ROW_BYTES
    if binary.stat().st_size != expected:
        raise VerificationError(
            f"gallery size mismatch: {binary.stat().st_size} != {len(ids)} * {ROW_BYTES}"
        )
    matrix = np.memmap(binary, dtype="<f2", mode="r", shape=(len(ids), GLOBAL_DIMENSION))
    minimum = math.inf
    maximum = 0.0
    try:
        for start in range(0, len(ids), 2048):
            block = np.asarray(matrix[start : start + 2048], dtype=np.float32)
            if not np.isfinite(block).all():
                raise VerificationError(f"gallery contains non-finite values near row {start}")
            norms = np.linalg.norm(block, axis=1)
            if not np.isfinite(norms).all() or np.any(norms <= np.float32(1e-8)):
                raise VerificationError(f"gallery contains a zero/invalid row near {start}")
            minimum = min(minimum, float(norms.min()))
            maximum = max(maximum, float(norms.max()))
    finally:
        del matrix
    return minimum, maximum


def files_share_prefix(candidate: Path, baseline: Path) -> bool:
    if candidate.stat().st_size < baseline.stat().st_size:
        return False
    with candidate.open("rb") as new, baseline.open("rb") as old:
        while True:
            expected = old.read(1 << 20)
            if not expected:
                return True
            if new.read(len(expected)) != expected:
                return False


def table_contract(conn: sqlite3.Connection, table: str) -> tuple[tuple[str, str, int, int], ...]:
    return tuple(
        (str(row[1]), str(row[2]).upper(), int(row[3]), int(row[5]))
        for row in conn.execute(f"PRAGMA table_info({table})")
    )


def finite_or_none(value: Any, context: str) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise VerificationError(f"{context} is not numeric: {value!r}") from exc
    if not math.isfinite(number):
        raise VerificationError(f"{context} is not finite")
    return number


def validate_pricing_json(raw: Any, card_id: str, *, stripped: bool = False) -> None:
    if raw is None:
        return
    try:
        root = json.loads(str(raw), parse_constant=lambda token: (_ for _ in ()).throw(ValueError(token)))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise VerificationError(f"cards[{card_id}].pricingJson is invalid JSON: {exc}") from exc
    if not isinstance(root, dict) or root.get("schemaVersion") != 1:
        raise VerificationError(f"cards[{card_id}].pricingJson has the wrong root/schemaVersion")
    if stripped:
        if "sources" in root:
            raise VerificationError(f"cards[{card_id}].pricingJson still contains dollar sources in strip mode")
        vd = root.get("variantsDetailed")
        if vd is not None:
            if not isinstance(vd, list):
                raise VerificationError(f"cards[{card_id}].pricingJson variantsDetailed must be an array")
            for idx, item in enumerate(vd):
                if not isinstance(item, dict) or "pricing" in item:
                    raise VerificationError(
                        f"cards[{card_id}].pricingJson variantsDetailed[{idx}] still contains pricing in strip mode"
                    )
        vf = root.get("variantFlags")
        if vf is not None and not isinstance(vf, dict):
            raise VerificationError(f"cards[{card_id}].pricingJson variantFlags must be an object")
        return
    if not isinstance(root.get("remoteCardId"), str) or not root["remoteCardId"].strip():
        raise VerificationError(f"cards[{card_id}].pricingJson has no remoteCardId")
    sources = root.get("sources")
    if not isinstance(sources, dict) or not sources:
        raise VerificationError(f"cards[{card_id}].pricingJson has no normalized sources")
    for source_name, source in sources.items():
        if not isinstance(source_name, str) or not isinstance(source, dict):
            raise VerificationError(f"cards[{card_id}].pricingJson has an invalid source")
        if "raw" in source:
            raise VerificationError(f"cards[{card_id}].pricingJson still contains sources.{source_name}.raw")
        variants = source.get("variants")
        if not isinstance(variants, list):
            raise VerificationError(f"cards[{card_id}].pricingJson sources.{source_name}.variants is not an array")
        for index, variant in enumerate(variants):
            if not isinstance(variant, dict) or not isinstance(variant.get("key"), str):
                raise VerificationError(
                    f"cards[{card_id}].pricingJson {source_name}.variants[{index}] is invalid"
                )
            metrics = variant.get("metrics")
            if not isinstance(metrics, dict):
                raise VerificationError(
                    f"cards[{card_id}].pricingJson {source_name}.variants[{index}].metrics is invalid"
                )
            for key, value in metrics.items():
                finite_or_none(value, f"cards[{card_id}].pricingJson {source_name}.{key}")


def _decode_pricing_json(raw: Any, card_id: str, label: str) -> Mapping[str, Any] | None:
    if raw is None:
        return None
    try:
        root = json.loads(str(raw), parse_constant=lambda token: (_ for _ in ()).throw(ValueError(token)))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise VerificationError(f"{label} cards[{card_id}].pricingJson is invalid JSON: {exc}") from exc
    if not isinstance(root, Mapping):
        raise VerificationError(f"{label} cards[{card_id}].pricingJson is not an object")
    return root


def _pricing_json_sparse(value: Any) -> bool:
    return (
        value is None
        or (isinstance(value, str) and not value.strip())
        or (isinstance(value, Mapping) and not value)
        or (isinstance(value, (list, tuple)) and not value)
    )


def _pricing_list_item_key(path: str, item: Any) -> tuple[str, str] | None:
    if not isinstance(item, Mapping):
        return None
    field = path.rsplit(".", 1)[-1].split("[", 1)[0]
    key_name = "key" if field == "variants" else "variantId" if field == "variantsDetailed" else ""
    value = item.get(key_name) if key_name else None
    if not isinstance(value, str) or not value.strip():
        return None
    return key_name, value.strip().casefold()


def _validate_monotonic_pricing_value(before: Any, after: Any, card_id: str, path: str) -> None:
    if _pricing_json_sparse(before):
        return
    if _pricing_json_sparse(after):
        raise VerificationError(
            f"candidate pricing refresh erased populated {path} for cards[{card_id}]"
        )
    if isinstance(before, Mapping):
        if not isinstance(after, Mapping):
            raise VerificationError(
                f"candidate pricing refresh changed the data type of {path} for cards[{card_id}]"
            )
        for key, old_value in before.items():
            if key not in after:
                raise VerificationError(
                    f"candidate pricing refresh removed {path}.{key} for cards[{card_id}]"
                )
            _validate_monotonic_pricing_value(
                old_value,
                after[key],
                card_id,
                f"{path}.{key}",
            )
        return
    if isinstance(before, list):
        if not isinstance(after, list):
            raise VerificationError(
                f"candidate pricing refresh changed the data type of {path} for cards[{card_id}]"
            )
        keyed_before = [_pricing_list_item_key(path, item) for item in before]
        keyed_after = [_pricing_list_item_key(path, item) for item in after]
        if before and all(key is not None for key in keyed_before):
            after_by_key = {
                key: item for key, item in zip(keyed_after, after) if key is not None
            }
            for key, old_item in zip(keyed_before, before):
                if key not in after_by_key:
                    raise VerificationError(
                        f"candidate pricing refresh removed {path}[{key[1]}] for cards[{card_id}]"
                    )
                _validate_monotonic_pricing_value(
                    old_item,
                    after_by_key[key],
                    card_id,
                    f"{path}[{key[1]}]",
                )
            return
        after_tokens = {
            json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            for item in after
        }
        missing = [
            item
            for item in before
            if json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            not in after_tokens
        ]
        if missing:
            raise VerificationError(
                f"candidate pricing refresh removed populated members from {path} for cards[{card_id}]"
            )


def validate_monotonic_pricing_json(before: Any, after: Any, card_id: str) -> None:
    before_root = _decode_pricing_json(before, card_id, "baseline")
    if before_root is None:
        return
    after_root = _decode_pricing_json(after, card_id, "candidate")
    if after_root is None:
        raise VerificationError(f"candidate nulls cards[{card_id}].pricingJson")
    _validate_monotonic_pricing_value(before_root, after_root, card_id, "pricingJson")


def _has_metadata_value(value: Any) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def validate_metadata_lineage(
    candidate: DbSnapshot,
    baseline: DbSnapshot,
    update_sets: Sequence[str],
) -> tuple[int, int]:
    """Allow reviewed corrections only in-scope; everything else is fill-only."""

    allowed = {str(value).strip().casefold() for value in update_sets if str(value).strip()}
    changed_rows = 0
    corrected_rows = 0
    check_extended = (
        baseline.extended_metadata is not None
        and candidate.extended_metadata is not None
    )
    for card_id in sorted(candidate.ids & baseline.ids):
        before = baseline.metadata[card_id]
        after = candidate.metadata[card_id]
        changed_indexes = [index for index in range(len(before)) if before[index] != after[index]]
        ext_changed_indexes: list[int] = []
        if check_extended:
            ext_before = baseline.extended_metadata[card_id]  # type: ignore[index]
            ext_after = candidate.extended_metadata[card_id]  # type: ignore[index]
            ext_changed_indexes = [
                index for index in range(len(ext_before)) if ext_before[index] != ext_after[index]
            ]
        if not changed_indexes and not ext_changed_indexes:
            continue
        changed_rows += 1
        row_corrected = False
        set_id = baseline.card_sets.get(card_id, "").casefold()
        for index in changed_indexes:
            column = CARD_METADATA_COLUMNS[index]
            old = before[index]
            new = after[index]
            old_known = _has_metadata_value(old)
            new_known = _has_metadata_value(new)
            if column == "setId":
                raise VerificationError(
                    f"candidate changes stable setId for {card_id}: {old!r} -> {new!r}"
                )
            if old_known and not new_known:
                raise VerificationError(
                    f"candidate erases known metadata cards[{card_id}].{column}"
                )
            if column in IMAGE_METADATA_COLUMNS and old_known:
                raise VerificationError(
                    f"candidate replaces populated image metadata cards[{card_id}].{column}"
                )
            if old_known:
                row_corrected = True
                if set_id not in allowed:
                    raise VerificationError(
                        f"candidate changes populated metadata outside reviewed sets: "
                        f"cards[{card_id}].{column}"
                    )
            elif not new_known:
                raise VerificationError(
                    f"candidate churns empty metadata representation for "
                    f"cards[{card_id}].{column}: {old!r} -> {new!r}"
                )
        for index in ext_changed_indexes:
            column = (
                candidate.extended_metadata_columns[index]
                if index < len(candidate.extended_metadata_columns)
                else EXTENDED_METADATA_COLUMNS[index]
            )
            old = ext_before[index]
            new = ext_after[index]
            old_known = _has_metadata_value(old)
            new_known = _has_metadata_value(new)
            if old_known and not new_known:
                raise VerificationError(
                    f"candidate erases known extended metadata cards[{card_id}].{column}"
                )
            if old_known:
                row_corrected = True
                if set_id not in allowed:
                    raise VerificationError(
                        f"candidate changes populated extended metadata outside reviewed sets: "
                        f"cards[{card_id}].{column}"
                    )
            elif not new_known:
                raise VerificationError(
                    f"candidate churns empty extended metadata representation for "
                    f"cards[{card_id}].{column}: {old!r} -> {new!r}"
                )
        corrected_rows += int(row_corrected)
    return changed_rows, corrected_rows


def read_db(path: Path, label: str) -> DbSnapshot:
    database = require_file(path, label)
    uri = f"file:{database.as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise VerificationError(f"{label} failed PRAGMA integrity_check")
        if int(conn.execute("PRAGMA user_version").fetchone()[0]) != SCHEMA_VERSION:
            raise VerificationError(f"{label} is not schema {SCHEMA_VERSION}")
        if int(conn.execute("PRAGMA application_id").fetchone()[0]) not in (0, APPLICATION_ID):
            raise VerificationError(f"{label} has an unexpected application_id")
        actual_cards_schema = table_contract(conn, "cards")
        if actual_cards_schema == CARD_SCHEMA:
            is_extended = False
        elif actual_cards_schema in (EXTENDED_CARD_SCHEMA, EXTENDED_V2_CARD_SCHEMA):
            is_extended = True
        else:
            raise VerificationError(f"{label} cards table differs from the app schema")
        if table_contract(conn, "user_collections") != COLLECTION_SCHEMA:
            raise VerificationError(f"{label} user_collections table differs from the app schema")
        if int(conn.execute("SELECT COUNT(*) FROM user_collections").fetchone()[0]) != 0:
            raise VerificationError(f"{label} contains user collection rows")

        existing_tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
        }
        content_meta = (
            {str(key): str(value) for key, value in conn.execute("SELECT key,value FROM content_meta")}
            if "content_meta" in existing_tables
            else {}
        )
        is_stripped_db = content_meta.get("pricing_update_mode") == "strip"

        prices: dict[str, tuple[Any, Any, Any, Any]] = {}
        metadata: dict[str, tuple[Any, ...]] = {}
        card_sets: dict[str, str] = {}
        set_ids: set[str] = set()
        rich = market_count = low_count = high_count = 0
        for card_id, set_id, market, low, high, pricing_json in conn.execute(
            "SELECT id,setId,priceMarket,priceLow,priceHigh,pricingJson FROM cards ORDER BY id"
        ):
            card_id = str(card_id)
            if card_id in prices:
                raise VerificationError(f"{label} has duplicate card id {card_id!r}")
            if set_id is not None:
                set_ids.add(str(set_id))
            card_sets[card_id] = str(set_id or "")
            market = finite_or_none(market, f"{label} cards[{card_id}].priceMarket")
            low = finite_or_none(low, f"{label} cards[{card_id}].priceLow")
            high = finite_or_none(high, f"{label} cards[{card_id}].priceHigh")
            validate_pricing_json(pricing_json, card_id, stripped=is_stripped_db)
            rich += int(pricing_json is not None)
            market_count += int(market is not None)
            low_count += int(low is not None)
            high_count += int(high is not None)
            prices[card_id] = (market, low, high, pricing_json)
        metadata_query = "SELECT id," + ",".join(CARD_METADATA_COLUMNS) + " FROM cards ORDER BY id"
        for row in conn.execute(metadata_query):
            metadata[str(row[0])] = tuple(row[1:])
        extended_metadata: dict[str, tuple[Any, ...]] | None = None
        ext_cols: tuple[str, ...] = ()
        if is_extended:
            ext_cols = (
                EXTENDED_V2_METADATA_COLUMNS
                if actual_cards_schema == EXTENDED_V2_CARD_SCHEMA
                else EXTENDED_METADATA_COLUMNS
            )
            extended_metadata = {}
            ext_query = "SELECT id," + ",".join(ext_cols) + " FROM cards ORDER BY id"
            for row in conn.execute(ext_query):
                extended_metadata[str(row[0])] = tuple(row[1:])
        if not prices:
            raise VerificationError(f"{label} has no cards")

        has_fts = "cards_fts" in existing_tables
        has_reprint = "card_reprint_groups" in existing_tables
        reprint_rows = (
            int(conn.execute("SELECT COUNT(*) FROM card_reprint_groups").fetchone()[0])
            if has_reprint
            else 0
        )
        artwork_distinct: int | None = None
        if has_reprint:
            rg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(card_reprint_groups)")}
            if "artwork_group_key" in rg_cols:
                artwork_distinct = int(
                    conn.execute("SELECT COUNT(DISTINCT artwork_group_key) FROM card_reprint_groups").fetchone()[0]
                )
        has_ms = "master_slots" in existing_tables
        ms_cards = (
            int(conn.execute("SELECT COUNT(DISTINCT card_id) FROM master_slots").fetchone()[0])
            if has_ms
            else 0
        )
        freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        return DbSnapshot(
            ids=frozenset(prices),
            set_ids=frozenset(set_ids),
            card_sets=card_sets,
            prices=prices,
            metadata=metadata,
            content_meta=content_meta,
            coverage=(rich, market_count, low_count, high_count),
            is_extended_schema=is_extended,
            has_fts=has_fts,
            has_reprint_groups=has_reprint,
            reprint_group_rows=reprint_rows,
            artwork_distinct_groups=artwork_distinct,
            has_master_slots=has_ms,
            master_slot_card_count=ms_cards,
            freelist_count=freelist,
            extended_metadata=extended_metadata,
            extended_metadata_columns=ext_cols,
        )
    finally:
        conn.close()


def validate_database_lineage(
    candidate: DbSnapshot,
    baseline: DbSnapshot | None,
    expected_version: int,
    required_sets: Sequence[str],
    *,
    pricing_mode: str,
    pricing_update_sets: Sequence[str],
    metadata_update_sets: Sequence[str] = (),
    expected_pack_id: str = content_signature.DEFAULT_PACK_ID,
    expected_format_gen: int = content_signature.CURRENT_FORMAT_GEN,
) -> tuple[int, int, int]:
    if pricing_mode not in PRICING_MODES:
        raise VerificationError(f"invalid pricing mode: {pricing_mode!r}")
    normalized_pricing_sets = tuple(
        sorted(
            {str(value).strip() for value in pricing_update_sets if str(value).strip()},
            key=lambda value: (value.casefold(), value),
        )
    )
    if pricing_mode == "preserve" and normalized_pricing_sets:
        raise VerificationError("preserve pricing mode cannot authorize pricing update sets")
    if pricing_mode in ("fill-missing", "refresh") and not normalized_pricing_sets:
        raise VerificationError(f"pricing mode {pricing_mode!r} requires an authorized update set")
    pricing_set_keys = {value.casefold() for value in normalized_pricing_sets}
    candidate_set_keys = {value.casefold() for value in candidate.set_ids}
    missing_pricing_sets = [
        value for value in normalized_pricing_sets if value.casefold() not in candidate_set_keys
    ]
    if missing_pricing_sets:
        raise VerificationError(
            f"authorized pricing update sets are absent from candidate DB: {missing_pricing_sets}"
        )

    if pricing_mode == "strip":
        if candidate.coverage[1:] != (0, 0, 0):
            raise VerificationError(
                f"price-stripped pack must have 0 scalar prices (market/low/high), got {candidate.coverage[1:]}"
            )
        for cid, (_m, _l, _h, pjson) in candidate.prices.items():
            validate_pricing_json(pjson, cid, stripped=True)
        if not candidate.is_extended_schema:
            raise VerificationError("price-stripped format_gen=1 pack must use extended schema")
        if not candidate.has_fts:
            raise VerificationError("price-stripped format_gen=1 pack is missing pre-built cards_fts")
        if not candidate.has_reprint_groups or candidate.reprint_group_rows != len(candidate.ids):
            raise VerificationError(
                f"price-stripped pack card_reprint_groups row mismatch: {candidate.reprint_group_rows} != {len(candidate.ids)}"
            )
        if not candidate.has_master_slots or candidate.master_slot_card_count != len(candidate.ids):
            raise VerificationError(
                f"price-stripped pack master_slots card coverage mismatch: {candidate.master_slot_card_count} != {len(candidate.ids)}"
            )
        if candidate.freelist_count != 0:
            raise VerificationError(
                f"price-stripped pack cards.db was not VACUUMed cleanly (freelist_count={candidate.freelist_count})"
            )

    if baseline is not None:
        removed = baseline.ids - candidate.ids
        if removed:
            raise VerificationError(f"candidate database removes {len(removed)} shipped cards; first={sorted(removed)[:10]}")
        changed_prices = [card_id for card_id in baseline.ids if candidate.prices[card_id] != baseline.prices[card_id]]
        if pricing_mode != "strip":
            unauthorized = [
                card_id
                for card_id in changed_prices
                if baseline.card_sets.get(card_id, "").casefold() not in pricing_set_keys
            ]
            if unauthorized:
                raise VerificationError(
                    f"candidate changed pricing outside the authorized sets for {len(unauthorized)} existing cards; "
                    f"first={unauthorized[:10]}"
                )
            if pricing_mode == "preserve" and changed_prices:
                raise VerificationError(
                    f"candidate changed preserved pricing for {len(changed_prices)} existing cards; first={changed_prices[:10]}"
                )
            destructive: list[str] = []
            overwritten_known: list[str] = []
            for card_id in changed_prices:
                before = baseline.prices[card_id]
                after = candidate.prices[card_id]
                validate_monotonic_pricing_json(before[3], after[3], card_id)
                if any(old is not None and new is None for old, new in zip(before, after)):
                    destructive.append(card_id)
                if pricing_mode == "fill-missing" and any(
                    old is not None and new != old for old, new in zip(before, after)
                ):
                    overwritten_known.append(card_id)
            if destructive:
                raise VerificationError(
                    f"candidate nulls known pricing for {len(destructive)} existing cards; first={destructive[:10]}"
                )
            if overwritten_known:
                raise VerificationError(
                    f"fill-missing mode overwrote known pricing for {len(overwritten_known)} cards; "
                    f"first={overwritten_known[:10]}"
                )
            if any(after < before for before, after in zip(baseline.coverage, candidate.coverage)):
                raise VerificationError(
                    f"pricing coverage regressed: baseline={baseline.coverage}, candidate={candidate.coverage}"
                )
        changed_metadata, corrected_metadata = validate_metadata_lineage(
            candidate,
            baseline,
            metadata_update_sets,
        )
    else:
        if expected_version != 1:
            raise VerificationError(f"genesis release requires content_version=1, got {expected_version}")
        changed_prices = []
        changed_metadata = 0
        corrected_metadata = 0

    missing_sets = sorted(set(required_sets) - candidate.set_ids)
    if missing_sets:
        raise VerificationError(f"candidate database is missing required sets: {missing_sets}")

    meta = candidate.content_meta
    required_meta = {
        "content_version": str(expected_version),
        "schema_version": str(SCHEMA_VERSION),
        "application_id": f"0x{APPLICATION_ID:08X}",
        "card_count": str(len(candidate.ids)),
        "set_count": str(len(candidate.set_ids)),
        "pricing_json_count": str(candidate.coverage[0]),
        "price_market_count": str(candidate.coverage[1]),
        "price_low_count": str(candidate.coverage[2]),
        "price_high_count": str(candidate.coverage[3]),
        "pricing_update_mode": pricing_mode,
        "pricing_update_sets": json.dumps(list(normalized_pricing_sets), separators=(",", ":")),
        "pricing_updated_existing_count": str(len(changed_prices)),
        "metadata_update_sets": json.dumps(
            sorted(
                {str(value).strip() for value in metadata_update_sets if str(value).strip()},
                key=lambda value: (value.casefold(), value),
            ),
            separators=(",", ":"),
        ),
        "metadata_changed_existing_count": str(changed_metadata),
        "metadata_corrected_existing_count": str(corrected_metadata),
    }
    mismatches = {key: (meta.get(key), expected) for key, expected in required_meta.items() if meta.get(key) != expected}
    if "pack_id" in meta and meta.get("pack_id") != expected_pack_id:
        mismatches["pack_id"] = (meta.get("pack_id"), expected_pack_id)
    if "format_gen" in meta and meta.get("format_gen") != str(expected_format_gen):
        mismatches["format_gen"] = (meta.get("format_gen"), str(expected_format_gen))
    if mismatches:
        raise VerificationError(f"candidate content_meta mismatch: {mismatches}")
    if (
        "artwork_family_count" in meta
        and candidate.has_reprint_groups
        and candidate.artwork_distinct_groups is not None
    ):
        try:
            declared_families = int(meta["artwork_family_count"])
        except (TypeError, ValueError) as exc:
            raise VerificationError(
                f"invalid content_meta.artwork_family_count: {meta['artwork_family_count']!r}"
            ) from exc
        if declared_families != candidate.artwork_distinct_groups:
            raise VerificationError(
                f"content_meta.artwork_family_count ({declared_families}) != "
                f"COUNT(DISTINCT artwork_group_key) ({candidate.artwork_distinct_groups})"
            )
    if baseline is not None:
        baseline_version = baseline.content_meta.get("content_version")
        if baseline_version is not None:
            try:
                old_version = int(baseline_version)
            except ValueError as exc:
                raise VerificationError(f"baseline content_version is invalid: {baseline_version!r}") from exc
            if expected_version <= old_version:
                raise VerificationError(
                    f"content version must advance beyond baseline: {expected_version} <= {old_version}"
                )
    return len(changed_prices), changed_metadata, corrected_metadata


def load_manifest(path: Path) -> Mapping[str, Any]:
    manifest_file = require_file(path, "index build manifest")
    try:
        value = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationError(f"invalid index build manifest: {manifest_file}") from exc
    if not isinstance(value, dict):
        raise VerificationError("index build manifest root is not an object")
    return value


def validate_index_manifest(
    manifest: Mapping[str, Any],
    release: Mapping[str, Path],
    baseline: Mapping[str, Path] | None,
    old_ids: Sequence[str],
    new_ids: Sequence[str],
    *,
    allow_reembedded_prefix: bool,
) -> None:
    if manifest.get("artifact_kind") != "miror_v3_global_index_build":
        raise VerificationError("wrong index manifest artifact_kind")
    if manifest.get("embedding_space_id") in (None, ""):
        raise VerificationError("index manifest has no embedding_space_id")
    if not isinstance(manifest.get("embedding_space_contract"), dict) or not manifest["embedding_space_contract"]:
        raise VerificationError("index manifest has no embedding-space contract")
    anchor = manifest.get("source_space_anchor_gate")
    if not isinstance(anchor, dict):
        raise VerificationError("index manifest has no source-space anchor gate")
    try:
        anchor_min = float(anchor["cosine_min"])
        anchor_required = float(anchor["minimum_required_cosine"])
    except (KeyError, TypeError, ValueError) as exc:
        raise VerificationError("index source-space anchor report is malformed") from exc
    effective_required = max(anchor_required, MINIMUM_ANCHOR_COSINE)
    if not math.isfinite(anchor_min) or not math.isfinite(anchor_required):
        raise VerificationError("index source-space anchor gate contains non-finite values")
    if anchor_required < MINIMUM_ANCHOR_COSINE:
        raise VerificationError(
            f"index source-space anchor threshold {anchor_required} is below verifier floor "
            f"{MINIMUM_ANCHOR_COSINE}"
        )
    if "anchor_count" in anchor:
        try:
            anchor_count_val = int(anchor["anchor_count"])
        except (TypeError, ValueError) as exc:
            raise VerificationError(f"invalid source_space_anchor_gate.anchor_count: {anchor['anchor_count']!r}") from exc
        if anchor_count_val <= 0:
            raise VerificationError(f"source_space_anchor_gate.anchor_count must be positive, got {anchor_count_val}")
    if anchor_min < effective_required:
        raise VerificationError(
            f"index source-space anchor gate failed: {anchor_min} < {effective_required}"
        )
    model = manifest.get("model")
    outputs = manifest.get("outputs")
    source = manifest.get("source")
    order = manifest.get("row_order")
    if not all(isinstance(value, dict) for value in (model, outputs, source, order)):
        raise VerificationError("index manifest is missing model/source/row_order/outputs")
    model_sha = str(model.get("tflite_sha256", "")).upper()
    if model_sha not in ACCEPTED_CANDIDATE_TFLITE_SHA256S:
        raise VerificationError(
            f"index was not generated by a deployed pure-512-D E38 V3 TFLite: {model_sha}"
        )
    if model.get("output_shape") != [1, 512] or model.get("global_slice") != [0, 512]:
        raise VerificationError("index model output/slice contract is wrong")
    actual_appended = len(new_ids) - len(old_ids)
    if baseline is not None:
        if source.get("genesis") is True:
            raise VerificationError(
                "incremental index manifest contradicts baseline by claiming source.genesis == True"
            )
        if anchor.get("genesis") is True:
            raise VerificationError(
                "incremental index manifest contradicts baseline by claiming source_space_anchor_gate.genesis == True"
            )
        if "rows" in source and int(source.get("rows", -1)) != len(old_ids):
            raise VerificationError(
                f"index manifest source.rows ({source.get('rows')}) != baseline rows ({len(old_ids)})"
            )
        if "source_rows" in order and int(order.get("source_rows", -1)) != len(old_ids):
            raise VerificationError(
                f"index manifest row_order.source_rows ({order.get('source_rows')}) != baseline rows ({len(old_ids)})"
            )
        if "new_rows" in order and int(order.get("new_rows", -1)) != actual_appended:
            raise VerificationError(
                f"index manifest row_order.new_rows ({order.get('new_rows')}) != actual appended rows ({actual_appended})"
            )
        if "added_rows" in order and int(order.get("added_rows", -1)) != actual_appended:
            raise VerificationError(
                f"index manifest row_order.added_rows ({order.get('added_rows')}) != actual appended rows ({actual_appended})"
            )
        if "output_rows" in order and int(order.get("output_rows", -1)) != len(new_ids):
            raise VerificationError(
                f"index manifest row_order.output_rows ({order.get('output_rows')}) != candidate rows ({len(new_ids)})"
            )
        if "new_ids" in order:
            declared_new_ids = order.get("new_ids")
            if not isinstance(declared_new_ids, list) or tuple(declared_new_ids) != tuple(new_ids[len(old_ids):]):
                raise VerificationError(
                    "index manifest row_order.new_ids contradicts actual appended gallery rows"
                )
        if source.get("index_sha256") != sha256_file(baseline[INDEX_BIN]):
            raise VerificationError("index manifest source binary is not the selected baseline")
        if source.get("ids_sha256") != sha256_ids_body(baseline[INDEX_IDS]):
            raise VerificationError("index manifest source ids are not the selected baseline")
    else:
        if int(source.get("rows", -1)) != 0:
            raise VerificationError("genesis index manifest must record source.rows == 0")
    if outputs.get("index_sha256") != sha256_file(release[INDEX_BIN]):
        raise VerificationError("index manifest output binary hash mismatch")
    if outputs.get("ids_sha256") != sha256_ids_body(release[INDEX_IDS]):
        raise VerificationError("index manifest output ids hash mismatch")
    if int(outputs.get("rows", -1)) != len(new_ids) or int(outputs.get("dimensions", -1)) != 512:
        raise VerificationError("index manifest output dimensions/count mismatch")
    if order.get("prefix_ids_preserved") is not True or tuple(new_ids[: len(old_ids)]) != tuple(old_ids):
        raise VerificationError("index build did not preserve the baseline row ledger")
    mode = manifest.get("mode")
    if mode == "append":
        if order.get("prefix_bytes_preserved") is not True:
            raise VerificationError("append manifest does not prove byte-preserved baseline rows")
        if baseline is not None and not files_share_prefix(release[INDEX_BIN], baseline[INDEX_BIN]):
            raise VerificationError("append output binary does not preserve the baseline byte prefix")
    elif mode == "rebuild":
        if baseline is not None and not allow_reembedded_prefix:
            raise VerificationError(
                "full prefix re-embedding requires explicit --allow-reembedded-prefix; routine OTA should append"
            )
    else:
        raise VerificationError(f"unsupported index build mode: {mode!r}")


def validate_share_code_identity(
    candidate_db: Path,
    baseline_db: Path | None,
) -> dict[str, Any]:
    """Prove that every released card ID survives the frozen Sigil identity codec."""
    def card_ids(path: Path) -> set[str]:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return {row[0] for row in conn.execute("SELECT id FROM cards")}
        finally:
            conn.close()

    baseline_ids = card_ids(baseline_db) if baseline_db is not None else set()
    candidate_ids = card_ids(candidate_db)
    removed = sorted(baseline_ids - candidate_ids)
    if removed:
        raise VerificationError(
            f"{len(removed)} card id(s) disappeared from the catalog; outstanding share "
            f"codes would silently drop those cards. first={removed[:10]}"
        )

    # Individual share codes cap row_count at 65,535 (uint16). Sweep catalogs larger than
    # 65,535 cards in deterministic 50,000-ID batches so every single card ID round-trips.
    ordered_candidates = sorted(candidate_ids)
    chunk_size = 50_000
    total_manifest_bytes = 0
    decoded_ids: set[str] = set()
    decoded_total_entries = 0
    try:
        for start in range(0, len(ordered_candidates), chunk_size):
            batch = ordered_candidates[start : start + chunk_size]
            encoded = encode_sigil_identity_manifest(
                (PhysicalEntry(card_id) for card_id in batch),
                schema_version=SCHEMA_VERSION,
            )
            total_manifest_bytes += len(encoded)
            decoded = decode_sigil_identity_manifest(encoded)
            decoded_total_entries += len(decoded.entries)
            batch_decoded = {entry.card_id for entry in decoded.entries}
            if batch_decoded != set(batch) or len(decoded.entries) != len(batch):
                missing = sorted(set(batch) - batch_decoded)
                invented = sorted(batch_decoded - set(batch))
                raise VerificationError(
                    "frozen Sigil codec catalog sweep changed card identity; "
                    f"missing={missing[:10]} invented={invented[:10]}"
                )
            decoded_ids.update(batch_decoded)
    except SigilIdentityCodecError as exc:
        raise VerificationError(
            f"candidate card IDs do not survive the frozen Sigil codec: {exc}"
        ) from exc

    if decoded_ids != candidate_ids or decoded_total_entries != len(candidate_ids):
        missing = sorted(candidate_ids - decoded_ids)
        invented = sorted(decoded_ids - candidate_ids)
        raise VerificationError(
            "frozen Sigil codec catalog sweep changed card identity; "
            f"missing={missing[:10]} invented={invented[:10]}"
        )

    # ---- the two producer invariants ------------------------------------------------
    #
    # The Sigil v2 plan called for "append-only set ordering" and a "stable prefix
    # layout". Those were written for a draft that addressed cards by an ordinal derived
    # from catalog *shape* (setIndex * stride + prefixBase + number), where one new card
    # could shift the layout and silently re-point outstanding codes at different cards.
    #
    # The shipped codec carries exact card ids, so a *positional* reading of either
    # invariant is meaningless -- and enforcing it literally would fail correct releases,
    # because backfilling an old-dated set and introducing a new suffix prefix are both
    # harmless here. What still carries meaning is the vocabulary and the parse: a set or
    # prefix that existed must keep existing, and an id that existed must keep splitting
    # the same way. Both are checked below. Neither can fire on a valid release, so they
    # are defence in depth over the removal check -- they exist to catch a change to the
    # codec's own splitting rules, which would silently alter how a shared id is spelled.
    shared_ids = baseline_ids & candidate_ids

    def parse(card_id: str) -> tuple[str, str, str] | None:
        split = split_groupable_card_id(card_id)
        if split is None:
            return None
        set_id, suffix = split
        match = NUMERIC_SUFFIX.match(suffix)
        if match is None:
            return (set_id, "", suffix)
        # prefix and the exact decimal spelling, so 'TG04' never collapses onto 'TG4'
        return (set_id, match.group(1), match.group(2))

    baseline_sets = {p[0] for p in map(parse, baseline_ids) if p}
    candidate_sets = {p[0] for p in map(parse, candidate_ids) if p}
    dropped_sets = sorted(baseline_sets - candidate_sets)
    if dropped_sets:
        raise VerificationError(
            "append-only set vocabulary violated: "
            f"{len(dropped_sets)} set id(s) left the catalog; outstanding share codes "
            f"would drop every card in them. first={dropped_sets[:10]}"
        )

    baseline_prefixes = {p[1] for p in map(parse, baseline_ids) if p}
    candidate_prefixes = {p[1] for p in map(parse, candidate_ids) if p}
    dropped_prefixes = sorted(baseline_prefixes - candidate_prefixes)
    if dropped_prefixes:
        raise VerificationError(
            "stable prefix layout violated: suffix prefix(es) "
            f"{dropped_prefixes[:10]} disappeared from the catalog"
        )

    # Deliberately not checked here: that a shared id still *splits* the same way. Both
    # sides of that comparison would run through the one codec this process imported, so
    # it can only ever compare a function against itself. The property is real, but it is
    # a property of the frozen codec rather than of a release, and it is pinned where it
    # can actually fail: the byte-exact golden vectors in test_sigil_identity_codec.py and
    # AdaptiveIdentityCodecTest.kt, which both break if the splitting rules move.

    return {
        "cards": len(candidate_ids),
        "new_cards": len(candidate_ids - baseline_ids),
        "identity": "exact cardId (catalog-independent)",
        "codec_sweep": "round-trip exact",
        "manifest_bytes": total_manifest_bytes,
        # Both are redundant with the card-id check above -- a set or prefix can only
        # vanish if its cards do, which is already fatal and reported first. They are kept
        # because they name the failure at the level an operator thinks in, and they would
        # be the checks that survive if the id-level check were ever relaxed.
        "append_only_set_vocabulary": (
            f"{len(candidate_sets)} sets, none dropped (defence in depth)"
        ),
        "stable_prefix_layout": (
            f"{len(candidate_prefixes)} suffix prefixes, none dropped (defence in depth); "
            f"{len(shared_ids)} ids shared with the baseline"
        ),
    }


def validate_db_index_metadata(
    metadata: Mapping[str, str],
    manifest: Mapping[str, Any],
    manifest_path: Path,
    release: Mapping[str, Path],
    row_count: int,
) -> None:
    model = manifest["model"]
    contract_bytes = json.dumps(
        manifest.get("embedding_space_contract"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    expected = {
        "embedding_space_id": str(manifest.get("embedding_space_id")),
        "embedding_space_contract_sha256": hashlib.sha256(contract_bytes).hexdigest().upper(),
        "embedding_model_sha256": str(model.get("tflite_sha256")),
        "embedding_model_output_shape": "[1,512]",
        "embedding_global_slice": "[0,512]",
        "index_mode": str(manifest.get("mode")),
        "index_rows": str(row_count),
        "index_dimensions": str(GLOBAL_DIMENSION),
        "index_bin_sha256": sha256_file(release[INDEX_BIN]),
        "index_ids_sha256": sha256_ids_body(release[INDEX_IDS]),
        "index_build_manifest_sha256": sha256_file(manifest_path),
    }
    mismatches = {
        key: (metadata.get(key), value)
        for key, value in expected.items()
        if metadata.get(key) != value
    }
    if mismatches:
        raise VerificationError(f"cards.db index/model provenance mismatch: {mismatches}")


def validate_baseline_index_metadata(
    metadata: Mapping[str, str],
    baseline: Mapping[str, Path],
    ids: Sequence[str],
    *,
    allow_legacy_baseline: bool,
) -> None:
    keys = {
        "embedding_space_id",
        "embedding_model_sha256",
        "embedding_model_output_shape",
        "embedding_global_slice",
        "index_rows",
        "index_dimensions",
        "index_bin_sha256",
        "index_ids_sha256",
    }
    present = keys.intersection(metadata)
    if not present:
        if allow_legacy_baseline:
            return
        raise VerificationError(
            "baseline cards.db predates embedded index provenance; use the explicit "
            "legacy-bootstrap path only for the first canonical release"
        )
    missing = sorted(keys - present)
    if missing:
        raise VerificationError(f"baseline cards.db has partial index provenance; missing={missing}")
    expected = {
        "embedding_global_slice": "[0,512]",
        "index_rows": str(len(ids)),
        "index_dimensions": str(GLOBAL_DIMENSION),
        "index_bin_sha256": sha256_file(baseline[INDEX_BIN]),
        "index_ids_sha256": sha256_ids_body(baseline[INDEX_IDS]),
    }
    mismatches = {
        key: (metadata.get(key), value)
        for key, value in expected.items()
        if metadata.get(key) != value
    }
    base_sha = str(metadata.get("embedding_model_sha256") or "").upper()
    if base_sha not in ACCEPTED_BASELINE_TFLITE_SHA256S:
        mismatches["embedding_model_sha256"] = (metadata.get("embedding_model_sha256"), sorted(ACCEPTED_BASELINE_TFLITE_SHA256S))
    if metadata.get("embedding_model_output_shape") not in ("[1,512]", "[1,611]"):
        mismatches["embedding_model_output_shape"] = (metadata.get("embedding_model_output_shape"), "[1,512] or [1,611]")
    if not metadata.get("embedding_space_id"):
        mismatches["embedding_space_id"] = (metadata.get("embedding_space_id"), "non-empty")
    if mismatches:
        raise VerificationError(f"baseline DB/index/model provenance mismatch: {mismatches}")


def validate_family_rows(path: Path, ids: Sequence[str]) -> int:
    family_file = require_file(path, "APK PrintLens family map")
    count = 0
    with family_file.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        required = {"exact_id", "global_row"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise VerificationError(f"family TSV lacks {sorted(required)}: {family_file}")
        for line, row in enumerate(reader, 2):
            try:
                global_row = int(row["global_row"])
            except (TypeError, ValueError) as exc:
                raise VerificationError(f"family TSV line {line} has invalid global_row") from exc
            exact_id = str(row["exact_id"] or "").strip()
            if global_row < 0 or global_row >= len(ids):
                raise VerificationError(f"family TSV line {line} global_row is out of range")
            actual = exact_id_from_gallery_id(ids[global_row])
            if actual != exact_id:
                raise VerificationError(
                    f"family TSV line {line} is stale: row {global_row} means {actual!r}, not {exact_id!r}"
                )
            count += 1
    if count == 0:
        raise VerificationError("family TSV contains no members")
    return count


def validate_pack_metadata_json(
    metadata: Mapping[str, str],
    *,
    pack_id: str,
    require_pack_metadata: bool,
) -> dict[str, int]:
    """Validate optional/required JSON identity metadata maps in content_meta."""
    counts: dict[str, int] = {}
    for key in PACK_METADATA_JSON_KEYS:
        raw = metadata.get(key)
        if raw is None:
            if require_pack_metadata and pack_id == content_signature.DEFAULT_PACK_ID:
                raise VerificationError(
                    f"candidate content_meta is missing required key {key!r} for pack {pack_id!r}"
                )
            continue
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise VerificationError(f"content_meta.{key} is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise VerificationError(f"content_meta.{key} must be a JSON object")
        if key in ("set_id_map_json", "deck_set_abbrev_json"):
            bad_items = [
                k for k, v in parsed.items()
                if not isinstance(k, str) or not k or not isinstance(v, str) or not v
            ]
            if bad_items:
                raise VerificationError(
                    f"content_meta.{key} contains non-string or empty entries: {bad_items[:5]}"
                )
        elif key == "scrydex_aliases_json":
            bad_sections = [k for k, v in parsed.items() if not isinstance(k, str) or not isinstance(v, dict)]
            if bad_sections:
                raise VerificationError(
                    f"content_meta.{key} sections must be JSON objects: {bad_sections[:5]}"
                )
            for section in ("remoteToLocalSet", "localToScrydexSet", "cardOverrides", "numberMaps"):
                entries = parsed.get(section, {})
                maps = entries.values() if section == "numberMaps" else [entries]
                if any(not k for k in entries) or any(
                    not isinstance(items, dict) or any(
                        not k or not isinstance(v, str) or not v for k, v in items.items()
                    ) for items in maps
                ):
                    raise VerificationError(f"content_meta.{key}.{section} must contain non-empty string mappings")
        if require_pack_metadata and pack_id == content_signature.DEFAULT_PACK_ID and not parsed:
            raise VerificationError(
                f"content_meta.{key} must be non-empty for pack {pack_id!r}"
            )
        counts[key] = len(parsed)
    return counts


def verify(
    *,
    release_dir: Path,
    baseline_dir: Path | None,
    index_manifest: Path,
    expected_version: int,
    required_sets: Sequence[str],
    family_tsv: Path | None,
    allow_reembedded_prefix: bool,
    allow_legacy_baseline: bool,
    pricing_mode: str = "preserve",
    pricing_update_sets: Sequence[str] = (),
    metadata_update_sets: Sequence[str] = (),
    maintenance_sets: Sequence[str] = (),
    catalog_only_sets: Sequence[str] = (),
    pack_id: str = content_signature.DEFAULT_PACK_ID,
    format_gen: int = content_signature.CURRENT_FORMAT_GEN,
    genesis_release: bool = False,
    require_pack_metadata: bool = False,
) -> dict[str, Any]:
    try:
        canonical_pack_id = content_signature.validate_pack_id(pack_id)
    except content_signature.ContentSignatureError as exc:
        raise VerificationError(str(exc)) from exc
    if genesis_release:
        if baseline_dir is not None:
            raise VerificationError("--genesis-release cannot be combined with --baseline-dir")
        if expected_version != 1:
            raise VerificationError(f"--genesis-release requires content_version=1, got {expected_version}")
    elif baseline_dir is None:
        raise VerificationError("--baseline-dir is required unless --genesis-release is passed")

    release = validate_release_directory(release_dir)
    if baseline_dir is not None:
        baseline: dict[str, Path] | None = {
            name: require_file(baseline_dir / name, f"baseline {name}") for name in OTA_FILES
        }
        old_ids = load_ids(baseline[INDEX_IDS])
        baseline_db: DbSnapshot | None = read_db(baseline[CARDS_DB], "baseline cards.db")
    else:
        baseline = None
        old_ids = ()
        baseline_db = None

    new_ids = load_ids(release[INDEX_IDS])
    if tuple(new_ids[: len(old_ids)]) != tuple(old_ids):
        raise VerificationError("candidate gallery does not preserve the baseline ids prefix")
    norm_min, norm_max = validate_index(release[INDEX_BIN], new_ids)

    candidate_db = read_db(release[CARDS_DB], "candidate cards.db")
    if baseline_db is not None and baseline is not None:
        validate_baseline_index_metadata(
            baseline_db.content_meta,
            baseline,
            old_ids,
            allow_legacy_baseline=allow_legacy_baseline,
        )
    validate_legacy_bootstrap_content_version(
        expected_version,
        allow_legacy_baseline=allow_legacy_baseline and canonical_pack_id == content_signature.DEFAULT_PACK_ID,
    )
    (
        changed_existing_prices,
        changed_existing_metadata,
        corrected_existing_metadata,
    ) = validate_database_lineage(
        candidate_db,
        baseline_db,
        expected_version,
        required_sets,
        pricing_mode=pricing_mode,
        pricing_update_sets=pricing_update_sets,
        metadata_update_sets=metadata_update_sets,
        expected_pack_id=canonical_pack_id,
        expected_format_gen=format_gen,
    )
    manifest = load_manifest(index_manifest)
    validate_index_manifest(
        manifest,
        release,
        baseline,
        old_ids,
        new_ids,
        allow_reembedded_prefix=allow_reembedded_prefix,
    )
    validate_db_index_metadata(
        candidate_db.content_meta,
        manifest,
        index_manifest,
        release,
        len(new_ids),
    )
    pack_metadata_counts = validate_pack_metadata_json(
        candidate_db.content_meta,
        pack_id=canonical_pack_id,
        require_pack_metadata=require_pack_metadata,
    )
    if baseline_db is not None:
        baseline_space = baseline_db.content_meta.get("embedding_space_id")
        if (
            baseline_space is not None
            and baseline_db.content_meta.get("embedding_model_sha256", "").upper() != LEGACY_611_TFLITE_SHA256
            and baseline_space != manifest.get("embedding_space_id")
        ):
            raise VerificationError(
                f"embedding space changed across OTA lineage: {baseline_space!r} -> "
                f"{manifest.get('embedding_space_id')!r}"
            )

    baseline_logical_ids = {exact_id_from_gallery_id(value) for value in old_ids}
    slot_pairs = [exact_id_and_face_from_gallery_id(value) for value in new_ids]
    if len(set(slot_pairs)) != len(slot_pairs):
        raise VerificationError("gallery contains duplicate exact card id + face entries")
    front_exact_ids = {eid for eid, face in slot_pairs if face == "front"}
    back_only = sorted({eid for eid, face in slot_pairs if face == "back" and eid not in front_exact_ids})
    if back_only:
        raise VerificationError(f"gallery contains __back rows without front rows: {back_only[:10]}")
    logical_ids = [eid for eid, _ in slot_pairs]
    logical_ids_set = set(logical_ids)

    baseline_db_ids = baseline_db.ids if baseline_db is not None else frozenset()
    inherited_gallery_only = baseline_logical_ids - baseline_db_ids
    candidate_gallery_only = logical_ids_set - candidate_db.ids
    new_gallery_only = sorted(candidate_gallery_only - inherited_gallery_only)
    if new_gallery_only:
        raise VerificationError(
            f"gallery introduces {len(new_gallery_only)} exact ids absent from cards.db; "
            f"first={new_gallery_only[:10]}"
        )
    new_database_ids = candidate_db.ids - baseline_db_ids
    approved_catalog_sets = set(catalog_only_sets)
    if not genesis_release and (approved_catalog_sets - set(required_sets)):
        raise VerificationError("catalog-only sets must also be required sets")
    if genesis_release and (approved_catalog_sets - set(candidate_db.set_ids)):
        raise VerificationError(
            f"catalog-only sets absent from genesis DB: {sorted(approved_catalog_sets - set(candidate_db.set_ids))}"
        )
    missing_new = new_database_ids - logical_ids_set
    catalog_only_ids = sorted(
        card_id for card_id in missing_new if candidate_db.card_sets[card_id] in approved_catalog_sets
    )
    try:
        declared_catalog_only = json.loads(candidate_db.content_meta.get("catalog_only_card_ids", "[]"))
    except (TypeError, ValueError) as exc:
        raise VerificationError("invalid catalog-only card receipt") from exc
    if declared_catalog_only != catalog_only_ids:
        raise VerificationError("catalog-only card receipt differs from the explicitly approved missing rows")
    unscannable_new = sorted(missing_new - set(catalog_only_ids))
    if unscannable_new:
        raise VerificationError(
            f"candidate adds {len(unscannable_new)} DB cards without embeddings; "
            f"first={unscannable_new[:10]}"
        )
    maintenance_set_ids = set(maintenance_sets)
    unknown_maintenance = sorted(maintenance_set_ids - set(required_sets))
    if unknown_maintenance:
        raise VerificationError(
            f"maintenance sets must also be required sets: {unknown_maintenance}"
        )
    inherited_db_only = baseline_db_ids - baseline_logical_ids
    for set_id in required_sets:
        prefix = f"{set_id}-" if canonical_pack_id == content_signature.DEFAULT_PACK_ID else f"{canonical_pack_id}:{set_id}-"
        expected = {
            card_id
            for card_id in candidate_db.ids
            if card_id.startswith(prefix) or candidate_db.card_sets.get(card_id) == set_id
        }
        missing_set = expected - logical_ids_set
        missing_set -= set(catalog_only_ids)
        if set_id in maintenance_set_ids:
            missing_set -= inherited_db_only
        missing = sorted(missing_set)
        if missing:
            raise VerificationError(
                f"new set {set_id!r} has {len(missing)} DB cards without embeddings; first={missing[:10]}"
            )

    family_rows = validate_family_rows(family_tsv, new_ids) if family_tsv is not None else 0
    share_identity = validate_share_code_identity(
        release[CARDS_DB],
        baseline[CARDS_DB] if baseline is not None else None,
    )
    ota_sizes = {
        name: {
            "raw_bytes": release[name].stat().st_size,
            "gzip9_bytes": gzip9_file_size(release[name]),
        }
        for name in OTA_FILES
    }
    return {
        "status": "verified",
        "pack_id": canonical_pack_id,
        "format_gen": format_gen,
        "genesis_release": genesis_release,
        "share_code_identity": share_identity,
        "tag": f"{canonical_pack_id}-v{expected_version}",
        "cards": len(candidate_db.ids),
        "new_cards": len(candidate_db.ids - baseline_db_ids),
        "sets": len(candidate_db.set_ids),
        "pricing_coverage": {
            "pricingJson": candidate_db.coverage[0],
            "market": candidate_db.coverage[1],
            "low": candidate_db.coverage[2],
            "high": candidate_db.coverage[3],
        },
        "pricing_update": {
            "mode": pricing_mode,
            "sets": list(pricing_update_sets),
            "changed_existing_cards": changed_existing_prices,
        },
        "metadata_update": {
            "sets": list(metadata_update_sets),
            "changed_existing_cards": changed_existing_metadata,
            "corrected_populated_cards": corrected_existing_metadata,
        },
        "gallery_rows": len(new_ids),
        "gallery_distinct_cards": len(logical_ids_set),
        "gallery_back_face_rows": len(new_ids) - len(front_exact_ids),
        "new_gallery_rows": len(new_ids) - len(old_ids),
        "catalog_only_sets": sorted(approved_catalog_sets),
        "catalog_only_card_ids": catalog_only_ids,
        "inherited_gallery_only_ids": sorted(candidate_gallery_only),
        "inherited_db_only_ids": sorted(candidate_db.ids - logical_ids_set),
        "maintenance_sets_allowing_inherited_db_only_ids": sorted(maintenance_set_ids),
        "gallery_norm_range": [norm_min, norm_max],
        "family_rows_protected": family_rows,
        "pack_metadata_counts": pack_metadata_counts,
        "ota_sizes": ota_sizes,
        "release_sha256": {name: sha256_file(path) for name, path in release.items()},
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    repo = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(
        description="Verify a staged three-file Miror OTA release against its immediate predecessor.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--baseline-dir", type=Path, default=None)
    parser.add_argument(
        "--genesis-release",
        action="store_true",
        help="verify version 1 of a brand-new catalog pack without a previous baseline",
    )
    parser.add_argument("--index-manifest", type=Path, required=True)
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
    parser.add_argument("--require-set", action="append", default=[], metavar="LOCAL_SET_ID")
    parser.add_argument("--catalog-only-set", action="append", default=[], metavar="LOCAL_SET_ID")
    parser.add_argument(
        "--maintenance-set",
        action="append",
        default=[],
        metavar="LOCAL_SET_ID",
        help="existing required set allowed to retain only its already-inherited DB-only image gaps",
    )
    parser.add_argument(
        "--pricing-mode",
        choices=PRICING_MODES,
        default="preserve",
        help="authorized existing-price policy for this release",
    )
    parser.add_argument(
        "--pricing-update-set",
        action="append",
        default=[],
        metavar="LOCAL_SET_ID",
        help="set whose existing cards may change pricing; repeat as needed",
    )
    parser.add_argument(
        "--metadata-update-set",
        action="append",
        default=[],
        metavar="LOCAL_SET_ID",
        help=(
            "reviewed set whose populated non-image metadata may change; "
            "all other metadata is fill-only and populated images are immutable"
        ),
    )
    parser.add_argument(
        "--family-tsv",
        type=Path,
        default=None,
        help="Optional deprecated PrintLens family map check (retired in Phase 01 / #15)",
    )
    parser.add_argument(
        "--allow-reembedded-prefix",
        action="store_true",
        help="accept an audited full re-embedding with stable row ids; routine OTA should not use this",
    )
    parser.add_argument(
        "--allow-legacy-baseline",
        action="store_true",
        help="one-time bootstrap from pre-provenance APK assets; never use after the first canonical release",
    )
    parser.add_argument(
        "--require-pack-metadata",
        action="store_true",
        help=(
            "require non-empty set_id_map_json, deck_set_abbrev_json, and "
            "scrydex_aliases_json in content_meta for pokemon packs"
        ),
    )
    parser.add_argument(
        "--verdict-json",
        type=Path,
        default=None,
        help="write Contract 3 verdict JSON (GREEN|AMBER|RED) to this path",
    )
    parser.add_argument(
        "--amber-flag",
        action="append",
        default=[],
        metavar="REASON",
        help="classify a passing verification as AMBER with this reason; repeatable",
    )
    parser.add_argument(
        "--require-signature",
        action="store_true",
        help=(
            "assert the release carries exactly one valid release signature; use on a "
            "already-published release, since signing happens after this verifier runs "
            "during a build"
        ),
    )
    args = parser.parse_args(argv)
    if args.content_version < 1:
        parser.error("--content-version must be positive")
    if args.genesis_release and args.baseline_dir is not None:
        parser.error("--genesis-release cannot be combined with --baseline-dir")
    if not args.genesis_release and args.baseline_dir is None:
        parser.error("--baseline-dir is required unless --genesis-release is passed")
    if args.pricing_mode == "preserve" and args.pricing_update_set:
        parser.error("--pricing-update-set requires --pricing-mode fill-missing or refresh")
    if args.pricing_mode in ("fill-missing", "refresh") and not args.pricing_update_set:
        parser.error(f"--pricing-mode {args.pricing_mode} requires --pricing-update-set")
    if set(args.maintenance_set) - set(args.require_set):
        parser.error("every --maintenance-set must also be passed as --require-set")
    return args


def _write_verdict_json(
    path: Path | None,
    *,
    verdict: str,
    pack_id: str,
    content_version: int,
    format_gen: int,
    reasons: Sequence[str],
    release_sha256: Mapping[str, str],
    new_cards: int,
    new_gallery_rows: int,
) -> None:
    if path is None:
        return
    payload = {
        "verdict": verdict,
        "pack_id": pack_id,
        "content_version": content_version,
        "format_gen": format_gen,
        "reasons": list(reasons),
        "release_sha256": dict(release_sha256),
        "new_cards": int(new_cards),
        "new_gallery_rows": int(new_gallery_rows),
    }
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    amber_reasons = [str(item).strip() for item in args.amber_flag if str(item).strip()]
    try:
        report = verify(
            release_dir=args.release_dir,
            baseline_dir=args.baseline_dir,
            index_manifest=args.index_manifest,
            expected_version=args.content_version,
            required_sets=args.require_set,
            family_tsv=args.family_tsv,
            allow_reembedded_prefix=args.allow_reembedded_prefix,
            allow_legacy_baseline=args.allow_legacy_baseline,
            pricing_mode=args.pricing_mode,
            pricing_update_sets=args.pricing_update_set,
            metadata_update_sets=args.metadata_update_set,
            maintenance_sets=args.maintenance_set,
            catalog_only_sets=args.catalog_only_set,
            pack_id=args.pack_id,
            format_gen=args.format_gen,
            genesis_release=args.genesis_release,
            require_pack_metadata=args.require_pack_metadata,
        )
    except (VerificationError, OSError, sqlite3.Error, ValueError) as exc:
        _write_verdict_json(
            args.verdict_json,
            verdict="RED",
            pack_id=args.pack_id,
            content_version=args.content_version,
            format_gen=args.format_gen,
            reasons=[str(exc)],
            release_sha256={},
            new_cards=0,
            new_gallery_rows=0,
        )
        print(f"RELEASE BLOCKED: {exc}", file=sys.stderr)
        return 1
    if args.require_signature:
        try:
            import content_keys

            key_id = content_signature.verify_release(
                args.release_dir,
                args.content_version,
                content_keys.public_keys(),
                pack_id=args.pack_id,
                format_gen=args.format_gen,
            )
            print(f"Release signature valid ({args.pack_id}-v{args.content_version} gen={args.format_gen}, key {key_id})")
        except content_signature.ContentSignatureError as exc:
            _write_verdict_json(
                args.verdict_json,
                verdict="RED",
                pack_id=report["pack_id"],
                content_version=args.content_version,
                format_gen=args.format_gen,
                reasons=[f"signature: {exc}"],
                release_sha256=report["release_sha256"],
                new_cards=report["new_cards"],
                new_gallery_rows=report["new_gallery_rows"],
            )
            print(f"RELEASE BLOCKED: signature: {exc}", file=sys.stderr)
            return 1
    verdict = "AMBER" if amber_reasons else "GREEN"
    _write_verdict_json(
        args.verdict_json,
        verdict=verdict,
        pack_id=report["pack_id"],
        content_version=args.content_version,
        format_gen=args.format_gen,
        reasons=amber_reasons,
        release_sha256=report["release_sha256"],
        new_cards=report["new_cards"],
        new_gallery_rows=report["new_gallery_rows"],
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    print(f"Attach exactly {', '.join(OTA_FILES)} from {args.release_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
