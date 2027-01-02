"""Build a row-stable Miror V3 global embedding gallery.

This is the canonical producer for the two OTA V3 gallery assets:

    master_index_v3.bin
    master_index_v3_ids.txt

The ids file from the immediately previous published content release is an
immutable row ledger.  Existing ids are never
sorted again or removed; newly selected catalog images are sorted
deterministically and appended.  That rule preserves every APK-gated
PrintLens ``global_row`` even when this tool performs a full re-embedding.

Do not use the APK-bundled pair as routine input after OTA-only releases: it is
valid only as an explicit bootstrap source.  ``--source-bin`` and
``--source-ids`` are therefore required rather than silently defaulted.

The tool never reads, writes, or regenerates PrintLens family/detail assets.
Those remain a separately reviewed, app-release-gated workflow.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import content_signature  # noqa: E402


TOOL_VERSION = 1
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
IMAGE_SIZE = 224
GLOBAL_DIMENSION = 512
MODEL_OUTPUT_DIMENSION = 512
ROW_BYTES = GLOBAL_DIMENSION * 2

MEAN = np.asarray((0.485, 0.456, 0.406), dtype=np.float32).reshape(1, 1, 3)
STD = np.asarray((0.229, 0.224, 0.225), dtype=np.float32).reshape(1, 1, 3)

# This is the fused release graph shipped by the apps: the global 512-D branch
# is frozen Miror Embedding V3 Camera-Arc epoch 38, while the PrintLens V2
# detail/visibility branches came from that later run's best checkpoint at
# epoch 14.  "Epoch 14" therefore does *not* name a different global model.
# Changing the global branch or these pinned release bytes requires a reviewed
# producer update, not a casual CLI flag.
DEPLOYED_TFLITE_SHA256 = (
    "BE1B51453BB57367A288A292E21953E3F1107C0CD659E89FB4D720CE691F227A"
)
DEPLOYED_CLAMP_FP32_TFLITE_SHA256 = (
    "93FC2B3F714521C7E106B866FC4850F7FEEF202C3C573E973041230A5DC55222"
)
ACCEPTED_DEPLOYED_TFLITE_SHA256S = frozenset({
    DEPLOYED_TFLITE_SHA256,
    DEPLOYED_CLAMP_FP32_TFLITE_SHA256,
})
LEGACY_611_TFLITE_SHA256 = (
    "0B22F7C4A4569198BEFCFA890140A18B14054111F4C692EF5B1FCCEBFD502DD0"
)
PARENT_E38_SHA256 = (
    "AF61A0A75FCB6BA0E80E23EE56BC3DE27A9DA1551573B21F655F4163D2F22972"
)
CHECKPOINT_SHA256 = (
    "F000DA200BF2B386A03513622FC67D3408FC1E926DF45B0536A0FA0F40EBEC38"
)
EXPERIMENT_ID = "E5_PLV2_ABLATION_E38_RESIDUAL_ENRICHED_LONG24_V1"
EXPECTED_OUTPUT_SEGMENTS = {
    "global": [0, 512],
}

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = (
    REPO_ROOT
    / "iosApp"
    / "iosApp"
    / "BundledAssets"
    / "miror_embedding_v3_float16.tflite"
)
DEFAULT_EXPORT_REPORT = (
    REPO_ROOT
    / "MirorEmbeddingRevamp"
    / "runs"
    / "miror_embedding_v3_printlens_v2_e38_residual_enriched_long24_v1"
    / "export_best_epoch_014"
    / "printlens_v2_export_report.json"
)
DEFAULT_CATALOG_ROOT = Path(r"D:\Selenite TCG Scanner\data\originals\en")


class BuildError(RuntimeError):
    """A fail-closed producer contract violation."""


@dataclass(frozen=True)
class ModelContract:
    model_sha256: str
    input_shape: tuple[int, ...]
    output_shape: tuple[int, ...]
    input_layout: str
    export_report_sha256: str
    checkpoint_sha256: str
    parent_e38_sha256: str
    experiment_id: str
    epoch: int
    embedding_space_contract: dict[str, Any]
    embedding_space_id: str


@dataclass(frozen=True)
class SourceGallery:
    ids: tuple[str, ...]
    payload: bytes
    bin_sha256: str
    ids_sha256: str
    norm_min: float
    norm_max: float


@dataclass(frozen=True)
class BuildPlan:
    output_ids: tuple[str, ...]
    new_ids: tuple[str, ...]
    selected_sets: tuple[str, ...]
    selection_mode: str
    canonical_card_count: int
    orphan_images: tuple[str, ...]
    missing_image_ids: tuple[str, ...]


@dataclass(frozen=True)
class CanonicalSet:
    set_dir: str
    cache_path: Path
    entries: tuple[tuple[str, str], ...]  # (exact card id, gallery image id)
    orphan_images: tuple[str, ...]
    missing_image_ids: tuple[str, ...]


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest().upper()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def normalized_sha(value: Any) -> str:
    return str(value or "").strip().upper()


def ensure_file(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise BuildError(f"{label} is not a file: {resolved}")
    return resolved


def ensure_directory(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        raise BuildError(f"{label} is not a directory: {resolved}")
    return resolved


def validate_id(card_id: str, *, line_number: int | None = None) -> str:
    location = f" at line {line_number}" if line_number is not None else ""
    if not card_id:
        raise BuildError(f"Empty gallery id{location}")
    if card_id != card_id.strip():
        raise BuildError(f"Gallery id has surrounding whitespace{location}: {card_id!r}")
    if "\\" in card_id:
        raise BuildError(f"Gallery id must use POSIX separators{location}: {card_id!r}")
    pure = PurePosixPath(card_id)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise BuildError(f"Unsafe gallery id{location}: {card_id!r}")
    if len(pure.parts) < 3 or pure.parts[1] != "images":
        raise BuildError(
            f"Gallery id must have '<set>/images/<file>' form{location}: {card_id!r}"
        )
    if pure.suffix.lower() not in IMAGE_EXTENSIONS:
        raise BuildError(f"Unsupported gallery image extension{location}: {card_id!r}")
    return pure.as_posix()


def parse_ids_file(path: Path) -> tuple[tuple[str, ...], bytes]:
    """Reads gallery rows and the body bytes they hash to.

    A released ids file carries a trailing `#miror-sig-v1` line. It is release metadata,
    not a gallery row: counting it would build an index one row longer than the embedding
    matrix, and the returned payload is what `ids_sha256` is taken over, so it must be the
    body alone or the hash recorded here could never match the one stamped into cards.db.
    """
    raw = ensure_file(path, "source ids").read_bytes()
    payload, _signature_line = content_signature.split_signature(raw)
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BuildError(f"Source ids are not UTF-8: {path}") from exc
    if "\r" in text:
        without_crlf = text.replace("\r\n", "")
        if "\r" in without_crlf:
            raise BuildError("Source ids contain a bare CR line ending")
        normalized_text = text.replace("\r\n", "\n")
    else:
        normalized_text = text
    if not normalized_text.endswith("\n"):
        raise BuildError("Source ids must end with exactly one LF-delimited row")
    raw_lines = normalized_text.splitlines()
    ids = tuple(validate_id(value, line_number=index + 1) for index, value in enumerate(raw_lines))
    if not ids:
        raise BuildError("Source ids file has no rows")
    seen: dict[str, str] = {}
    for value in ids:
        folded = value.casefold()
        previous = seen.get(folded)
        if previous is not None:
            raise BuildError(f"Duplicate/case-colliding source ids: {previous!r}, {value!r}")
        seen[folded] = value
    return ids, payload


def validate_matrix(payload: bytes, rows: int, *, label: str) -> tuple[float, float]:
    expected_bytes = rows * ROW_BYTES
    if len(payload) != expected_bytes:
        raise BuildError(
            f"{label} byte/row mismatch: {len(payload)} != {rows} * {ROW_BYTES}"
        )
    matrix = np.frombuffer(payload, dtype="<f2").reshape(rows, GLOBAL_DIMENSION)
    decoded = matrix.astype(np.float32)
    if not np.all(np.isfinite(decoded)):
        raise BuildError(f"{label} contains non-finite values")
    norms = np.linalg.norm(decoded, axis=1)
    if not np.all(np.isfinite(norms)) or np.any(norms <= np.float32(1e-8)):
        raise BuildError(f"{label} contains zero or invalid rows")
    return float(np.min(norms)), float(np.max(norms))


def load_source_gallery(bin_path: Path, ids_path: Path) -> SourceGallery:
    source_bin = ensure_file(bin_path, "source index")
    source_ids = ensure_file(ids_path, "source ids")
    ids, ids_payload = parse_ids_file(source_ids)
    payload = source_bin.read_bytes()
    norm_min, norm_max = validate_matrix(payload, len(ids), label="source index")
    return SourceGallery(
        ids=ids,
        payload=payload,
        bin_sha256=sha256_bytes(payload),
        ids_sha256=sha256_bytes(ids_payload),
        norm_min=norm_min,
        norm_max=norm_max,
    )


_DISK_PACK_ID_MARKER_RE = re.compile(r"_([a-z0-9]+(?:-[a-z0-9]+)?)__([a-z0-9.-]+-[^/\\]+)$", re.IGNORECASE)
_LOGICAL_PACK_ID_MARKER_RE = re.compile(r"_([a-z0-9]+(?:-[a-z0-9]+)?):([a-z0-9.-]+-[^/\\]+)$", re.IGNORECASE)
_FILENAME_ID_ESCAPE_RE = re.compile(r"~u([0-9a-f]{1,6})~", re.IGNORECASE)


def encode_filename_id_token(value: str) -> str:
    out: list[str] = []
    for ch in str(value):
        if ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "._-":
            out.append(ch)
        else:
            out.append(f"~u{ord(ch):x}~")
    return "".join(out)


def decode_filename_id_token(value: str) -> str:
    if "~u" not in value.lower():
        return value

    def _replace(match: re.Match[str]) -> str:
        cp = int(match.group(1), 16)
        if cp <= 0 or cp > 0x10FFFF or (0xD800 <= cp <= 0xDFFF):
            raise BuildError(f"Invalid escaped code point in gallery id token: {value!r}")
        return chr(cp)

    return _FILENAME_ID_ESCAPE_RE.sub(_replace, value)


def disk_relpath_to_gallery_id(rel_posix: str) -> str:
    """Normalize Windows-safe `_<packId>__<set>-<num>` and escaped `~u<hex>~` stems to canonical gallery IDs."""
    pure = PurePosixPath(rel_posix)
    stem = pure.stem
    back_suffix = ""
    if re.search(r"__back$", stem, re.IGNORECASE):
        back_suffix = stem[-6:]
        stem = stem[:-6]
    changed = False
    match = _DISK_PACK_ID_MARKER_RE.search(stem)
    if match is not None:
        rest = decode_filename_id_token(match.group(2))
        stem = stem[: match.start()] + f"_{match.group(1)}:{rest}"
        changed = True
    elif "~u" in stem.lower() and pure.parts:
        set_id = pure.parts[0].split("_", 1)[0]
        if ":" in set_id:
            set_id = set_id.split(":", 1)[1]
        if set_id:
            marker_matches = list(re.finditer(r"_" + re.escape(set_id) + r"-", stem, re.IGNORECASE))
            if marker_matches:
                idx = marker_matches[-1].start() + 1
                decoded_tail = decode_filename_id_token(stem[idx:])
                if decoded_tail != stem[idx:]:
                    stem = stem[:idx] + decoded_tail
                    changed = True
    if not changed:
        return pure.as_posix()
    return pure.with_name(stem + back_suffix + pure.suffix).as_posix()


def id_to_catalog_path(catalog_root: Path, card_id: str) -> Path:
    pure = PurePosixPath(card_id)
    parts = list(pure.parts)
    stem = pure.stem
    back_suffix = ""
    if re.search(r"__back$", stem, re.IGNORECASE):
        back_suffix = stem[-6:]
        stem = stem[:-6]

    def _safe_resolve(rel_parts: list[str]) -> Path:
        cand = catalog_root.joinpath(*rel_parts).resolve()
        try:
            cand.relative_to(catalog_root)
        except ValueError as exc:
            raise BuildError(f"Gallery id escapes catalog root: {card_id!r}") from exc
        return cand

    candidates: list[Path] = []
    if ":" in parts[-1]:
        match = _LOGICAL_PACK_ID_MARKER_RE.search(stem)
        if match is not None:
            raw_rest = match.group(2)
            win_enc_rest = "".join(
                f"~u{ord(ch):x}~" if (ch == "~" or ch in '<>:"/\\|?*' or ord(ch) < 32) else ch
                for ch in raw_rest
            )
            if win_enc_rest != raw_rest:
                win_stem = stem[: match.start()] + f"_{match.group(1)}__{win_enc_rest}" + back_suffix
                candidates.append(_safe_resolve(parts[:-1] + [win_stem + pure.suffix]))
            enc_rest = encode_filename_id_token(raw_rest)
            if enc_rest != raw_rest and enc_rest != win_enc_rest:
                enc_stem = stem[: match.start()] + f"_{match.group(1)}__{enc_rest}" + back_suffix
                candidates.append(_safe_resolve(parts[:-1] + [enc_stem + pure.suffix]))
            raw_disk_stem = stem[: match.start()] + f"_{match.group(1)}__{raw_rest}" + back_suffix
            candidates.append(_safe_resolve(parts[:-1] + [raw_disk_stem + pure.suffix]))
    elif pure.parts:
        set_id = pure.parts[0].split("_", 1)[0]
        if ":" in set_id:
            set_id = set_id.split(":", 1)[1]
        if set_id:
            marker_matches = list(re.finditer(r"_" + re.escape(set_id) + r"-", stem, re.IGNORECASE))
            if marker_matches:
                idx = marker_matches[-1].start() + 1
                enc_tail = encode_filename_id_token(stem[idx:])
                if enc_tail != stem[idx:]:
                    enc_stem = stem[:idx] + enc_tail + back_suffix
                    candidates.append(_safe_resolve(parts[:-1] + [enc_stem + pure.suffix]))

    direct = _safe_resolve(parts)
    for cand in candidates:
        if cand.is_file():
            return cand
    if direct.is_file():
        return direct
    if candidates and (os.name == "nt" or ":" in parts[-1]):
        return candidates[0]
    return direct


def validate_source_catalog(catalog_root: Path, ids: Sequence[str]) -> None:
    missing: list[str] = []
    for card_id in ids:
        path = id_to_catalog_path(catalog_root, card_id)
        if not path.is_file():
            missing.append(card_id)
            if len(missing) == 10:
                break
    if missing:
        suffix = " (first 10)" if len(missing) == 10 else ""
        raise BuildError(
            f"Source row ledger references missing catalog images{suffix}: "
            + ", ".join(repr(value) for value in missing)
        )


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
            raise BuildError(
                "Gallery filename must end in '_<set-id>-<card-id>.<extension>': "
                f"{gallery_id!r}"
            )
        exact_id = decode_filename_id_token(stem[marker_matches[-1].start() + 1 :])
    if not exact_id or "/" in exact_id or "\\" in exact_id:
        raise BuildError(f"Invalid exact card id in gallery row: {gallery_id!r}")
    return exact_id, face


def exact_id_from_gallery_id(gallery_id: str) -> str:
    return exact_id_and_face_from_gallery_id(gallery_id)[0]


def source_ids_by_exact_and_face(source_ids: Sequence[str]) -> dict[tuple[str, str], str]:
    result: dict[tuple[str, str], str] = {}
    folded: dict[tuple[str, str], tuple[str, str]] = {}
    for gallery_id in source_ids:
        exact_id, face = exact_id_and_face_from_gallery_id(gallery_id)
        key_folded = (exact_id.casefold(), face)
        previous = folded.get(key_folded)
        if previous is not None:
            raise BuildError(
                "Source row ledger has multiple rows for one exact card id and face: "
                f"{previous!r}, {(exact_id, face)!r}"
            )
        folded[key_folded] = (exact_id, face)
        result[(exact_id, face)] = gallery_id
    return result


def validate_set_dir_name(value: str) -> str:
    if not value or value != value.strip():
        raise BuildError(f"Invalid --set-dir value: {value!r}")
    pure = PurePosixPath(value.replace("\\", "/"))
    if pure.is_absolute() or len(pure.parts) != 1 or pure.parts[0] in {".", ".."}:
        raise BuildError(f"--set-dir must name one catalog-root child: {value!r}")
    return pure.parts[0]


def validate_exact_card_id(value: Any, *, cache_path: Path, index: int) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise BuildError(f"Invalid card id in {cache_path} record {index}: {value!r}")
    if any(character in value for character in ("/", "\\", "\r", "\n")):
        raise BuildError(f"Unsafe card id in {cache_path} record {index}: {value!r}")
    return value


def load_cache_card_ids(cache_path: Path) -> tuple[str, ...]:
    cache_file = ensure_file(cache_path, "canonical set cache")
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"Invalid canonical set cache: {cache_file}") from exc
    if isinstance(payload, dict) and "id" in payload:
        records = [payload]
    elif isinstance(payload, list):
        records = payload
    else:
        raise BuildError(
            f"Canonical set cache must be a card object or card list: {cache_file}"
        )
    if not records:
        raise BuildError(f"Canonical set cache has no cards: {cache_file}")
    ids: list[str] = []
    seen: dict[str, str] = {}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise BuildError(f"Non-object card in {cache_file} record {index}")
        exact_id = validate_exact_card_id(record.get("id"), cache_path=cache_file, index=index)
        previous = seen.get(exact_id.casefold())
        if previous is not None:
            raise BuildError(
                f"Duplicate/case-colliding card ids in {cache_file}: {previous!r}, {exact_id!r}"
            )
        seen[exact_id.casefold()] = exact_id
        ids.append(exact_id)
    return tuple(ids)


def load_canonical_set(
    catalog_root: Path,
    cache_dir: Path,
    set_dir: str,
    *,
    allow_missing_images: bool = False,
    source_front_ids: frozenset[str] = frozenset(),
) -> CanonicalSet:
    images_dir = (catalog_root / set_dir / "images").resolve()
    try:
        images_dir.relative_to(catalog_root)
    except ValueError as exc:
        raise BuildError(f"Set directory escapes catalog root: {set_dir!r}") from exc
    if not images_dir.is_dir():
        raise BuildError(f"Set has no images directory: {images_dir}")
    paths = [
        path
        for path in images_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    ]
    if not paths and not allow_missing_images:
        raise BuildError(f"Set has no supported images: {images_dir}")
    set_id = set_dir.split("_", 1)[0]
    cache_path = cache_dir / f"{set_id}.json"
    exact_ids = load_cache_card_ids(cache_path)

    exact_by_folded = {eid.casefold(): eid for eid in exact_ids}
    matches_by_slot: dict[tuple[str, str], list[tuple[Path, str]]] = {}
    used: set[Path] = set()

    for path in paths:
        rel_posix = path.relative_to(catalog_root).as_posix()
        logical_id = validate_id(disk_relpath_to_gallery_id(rel_posix))
        matched_exact: str | None = None
        matched_face = "front"
        try:
            cand_exact, cand_face = exact_id_and_face_from_gallery_id(logical_id)
            matched_exact = exact_by_folded.get(cand_exact.casefold())
            matched_face = cand_face
        except BuildError:
            matched_exact = None

        if matched_exact is None:
            # Fallback for bare `<exact_id>.<ext>` filenames
            raw_stem = path.stem
            if raw_stem.casefold().endswith("__back"):
                matched_face = "back"
                raw_stem = raw_stem[:-6]
            norm_stem = raw_stem.replace("__", ":", 1) if "__" in raw_stem else raw_stem
            matched_exact = exact_by_folded.get(norm_stem.casefold())

        if matched_exact is not None:
            used.add(path)
            matches_by_slot.setdefault((matched_exact, matched_face), []).append((path, logical_id))

    missing = [
        exact_id
        for exact_id in exact_ids
        if not matches_by_slot.get((exact_id, "front"))
        and exact_id.casefold() not in source_front_ids
    ]
    orphan_backs = [
        exact_id
        for exact_id in exact_ids
        if matches_by_slot.get((exact_id, "back"))
        and not matches_by_slot.get((exact_id, "front"))
        and exact_id.casefold() not in source_front_ids
    ]
    if orphan_backs:
        raise BuildError(
            f"Canonical cache cards have a __back image without a front image in {images_dir}: {orphan_backs[:10]}"
        )
    duplicates = {
        slot: items
        for slot, items in matches_by_slot.items()
        if len(items) > 1
    }
    if missing and not allow_missing_images:
        raise BuildError(
            f"Canonical cache cards have no image in {images_dir}: "
            + ", ".join(repr(value) for value in missing[:10])
            + (" (first 10)" if len(missing) > 10 else "")
        )
    if duplicates:
        (exact_id, face), items = next(iter(duplicates.items()))
        raise BuildError(
            f"Canonical cache card {exact_id!r} ({face}) resolves to multiple images: "
            + ", ".join(str(item[0]) for item in items)
        )

    entry_list: list[tuple[str, str]] = []
    for exact_id in exact_ids:
        front_items = matches_by_slot.get((exact_id, "front"))
        if front_items:
            entry_list.append((exact_id, front_items[0][1]))
        back_items = matches_by_slot.get((exact_id, "back"))
        if back_items:
            entry_list.append((exact_id, back_items[0][1]))
    entries = tuple(entry_list)
    orphan_images = tuple(
        path.relative_to(catalog_root).as_posix()
        for path in sorted(
            (path for path in paths if path not in used),
            key=lambda item: (
                item.relative_to(catalog_root).as_posix().casefold(),
                item.relative_to(catalog_root).as_posix(),
            ),
        )
    )
    return CanonicalSet(
        set_dir=set_dir,
        cache_path=cache_path.resolve(),
        entries=entries,
        orphan_images=orphan_images,
        missing_image_ids=tuple(missing),
    )


def discover_all_catalog_sets(catalog_root: Path) -> tuple[str, ...]:
    set_dirs = sorted(
        (
            child.name
            for child in catalog_root.iterdir()
            if child.is_dir() and (child / "images").is_dir()
        ),
        key=lambda value: (value.casefold(), value),
    )
    if not set_dirs:
        raise BuildError(f"No '<set>/images' directories found under {catalog_root}")
    return tuple(set_dirs)


def make_build_plan(
    catalog_root: Path,
    cache_dir: Path,
    source_ids: Sequence[str],
    requested_sets: Sequence[str],
    *,
    all_new: bool,
    existing_only: bool,
    mode: str,
    allow_no_new_rows: bool = False,
    allow_missing_images: bool = False,
    allow_missing_images_sets: Sequence[str] = (),
    append_headless: bool = False,
) -> BuildPlan:
    if sum((bool(requested_sets), all_new, existing_only)) != 1:
        raise BuildError(
            "Choose exactly one addition policy: one or more --set-dir values, "
            "--all-new, or --existing-only"
        )
    if mode == "append" and existing_only:
        raise BuildError("--mode append cannot be combined with --existing-only")

    if requested_sets:
        normalized_sets = tuple(validate_set_dir_name(value) for value in requested_sets)
        if len({value.casefold() for value in normalized_sets}) != len(normalized_sets):
            raise BuildError("Duplicate/case-colliding --set-dir values")
        selected_sets = normalized_sets
        selection_mode = "explicit_sets"
    elif all_new:
        selected_sets = discover_all_catalog_sets(catalog_root)
        selection_mode = "all_catalog_sets"
    else:
        selected_sets = ()
        selection_mode = "existing_rows_only"

    allowed_missing_set_keys: set[str] = set()
    if allow_missing_images_sets:
        if not requested_sets:
            raise BuildError(
                "--allow-missing-images-set is only valid with one or more explicit --set-dir values"
            )
        normalized_allowed = tuple(
            validate_set_dir_name(value) for value in allow_missing_images_sets
        )
        if len({value.casefold() for value in normalized_allowed}) != len(normalized_allowed):
            raise BuildError("Duplicate/case-colliding --allow-missing-images-set values")
        selected_keys = {value.casefold() for value in selected_sets}
        unknown_allowed = [
            value for value in normalized_allowed if value.casefold() not in selected_keys
        ]
        if unknown_allowed:
            raise BuildError(
                "--allow-missing-images-set values must also be passed via --set-dir: "
                + ", ".join(repr(value) for value in unknown_allowed)
            )
        allowed_missing_set_keys = {value.casefold() for value in normalized_allowed}

    source_by_slot = source_ids_by_exact_and_face(source_ids)
    source_slot_folded = {(eid.casefold(), face): (eid, face) for (eid, face) in source_by_slot}
    source_front_folded = frozenset(
        eid_folded for (eid_folded, face) in source_slot_folded if face == "front"
    )
    candidates_by_slot_folded: dict[tuple[str, str], tuple[str, str]] = {}
    orphan_images: list[str] = []
    missing_image_ids: list[str] = []
    canonical_card_count = 0
    for set_dir in selected_sets:
        canonical_set = load_canonical_set(
            catalog_root,
            cache_dir,
            set_dir,
            allow_missing_images=bool(
                allow_missing_images or set_dir.casefold() in allowed_missing_set_keys
            ),
            source_front_ids=source_front_folded if append_headless else frozenset(),
        )
        front_count = sum(
            1 for _, gid in canonical_set.entries if exact_id_and_face_from_gallery_id(gid)[1] == "front"
        )
        canonical_card_count += front_count + len(canonical_set.missing_image_ids)
        orphan_images.extend(canonical_set.orphan_images)
        missing_image_ids.extend(canonical_set.missing_image_ids)
        for exact_id, gallery_id in canonical_set.entries:
            _, face = exact_id_and_face_from_gallery_id(gallery_id)
            slot_folded = (exact_id.casefold(), face)
            source_slot = source_slot_folded.get(slot_folded)
            if source_slot is not None:
                source_exact, _ = source_slot
                source_gallery_id = source_by_slot[source_slot]
                if source_exact != exact_id:
                    raise BuildError(
                        f"Canonical cache id case differs from source exact id: "
                        f"{source_exact!r} versus {exact_id!r}"
                    )
                if source_gallery_id != gallery_id:
                    raise BuildError(
                        "Canonical image path differs from the immutable source row for "
                        f"{exact_id!r} ({face}): {source_gallery_id!r} versus {gallery_id!r}"
                    )
                continue
            previous = candidates_by_slot_folded.get(slot_folded)
            if previous is not None:
                raise BuildError(
                    "Canonical caches contain the same exact card id and face more than once: "
                    f"{previous[0]!r}, {exact_id!r} ({face})"
                )
            candidates_by_slot_folded[slot_folded] = (exact_id, gallery_id)

    new_ids = tuple(
        gallery_id
        for _, gallery_id in sorted(
            candidates_by_slot_folded.values(),
            key=lambda item: (item[1].casefold(), item[1]),
        )
    )
    if selection_mode != "existing_rows_only" and not new_ids and not allow_no_new_rows:
        raise BuildError(
            "The selected addition policy found no new gallery rows; use "
            "--allow-no-new-rows for an audited existing-set maintenance release, "
            "or --existing-only when a no-addition rebuild is intended"
        )
    output_ids = tuple(source_ids) + new_ids
    if output_ids[: len(source_ids)] != tuple(source_ids):
        raise AssertionError("Internal error: immutable row prefix changed")
    return BuildPlan(
        output_ids=output_ids,
        new_ids=new_ids,
        selected_sets=selected_sets,
        selection_mode=selection_mode,
        canonical_card_count=canonical_card_count,
        orphan_images=tuple(orphan_images),
        missing_image_ids=tuple(missing_image_ids),
    )


def create_interpreter(path: Path, threads: int):
    try:
        from ai_edge_litert.interpreter import Interpreter

        return Interpreter(model_path=str(path), num_threads=threads)
    except ImportError:
        try:
            import tensorflow as tf

            return tf.lite.Interpreter(model_path=str(path), num_threads=threads)
        except ImportError as exc:
            raise BuildError(
                "Neither ai-edge-litert nor TensorFlow Lite is installed in this Python"
            ) from exc


def validate_export_report(report_path: Path, model_sha256: str) -> dict[str, Any]:
    report_file = ensure_file(report_path, "PrintLens export report")
    try:
        report = json.loads(report_file.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"Invalid PrintLens export report: {report_file}") from exc
    checks: list[tuple[bool, str]] = [
        (
            report.get("artifact_kind") == "miror_embedding_v3_printlens_v2_export_report",
            "wrong export artifact_kind",
        ),
        (int(report.get("schema_version", -1)) == 1, "wrong export schema_version"),
        (report.get("experiment_id") == EXPERIMENT_ID, "wrong export experiment_id"),
        (
            int(report.get("epoch", -1)) == 14,
            "export is not the selected PrintLens-head checkpoint epoch 14",
        ),
        (
            normalized_sha(report.get("checkpoint", {}).get("file_sha256"))
            == CHECKPOINT_SHA256,
            "wrong PrintLens-head epoch-14 checkpoint hash",
        ),
        (
            normalized_sha(report.get("parent_rc1_file_sha256")) == PARENT_E38_SHA256,
            "wrong parent E38 hash",
        ),
        (
            report.get("pytorch_e38_prefix_bit_identical") is True,
            "export did not prove an unchanged E38 prefix",
        ),
        (
            normalized_sha(report.get("tflite", {}).get("file_sha256"))
            in {model_sha256, LEGACY_611_TFLITE_SHA256},
            "export report TFLite hash differs from selected model / E38 lineage",
        ),
        (
            report.get("output_contract", {}).get("output_shape")
            in ([1, MODEL_OUTPUT_DIMENSION], [1, 611]),
            "wrong exported output shape",
        ),
        (
            report.get("output_contract", {}).get("output_segments", {}).get("global")
            == [0, GLOBAL_DIMENSION],
            "wrong exported output segment contract",
        ),
    ]
    failures = [message for passed, message in checks if not passed]
    if failures:
        raise BuildError("PrintLens export provenance failed: " + "; ".join(failures))
    return report


def embedding_space_contract(parent_e38_sha256: str) -> dict[str, Any]:
    return {
        "contract_version": 1,
        "name": "miror-v3-e38-global-512",
        "global_checkpoint_sha256": parent_e38_sha256,
        "input": {
            "color": "RGB",
            "decode": "OpenCV IMREAD_COLOR then BGR_TO_RGB",
            "resize": [IMAGE_SIZE, IMAGE_SIZE],
            "resize_geometry": "direct_anisotropic",
            "interpolation": "OpenCV INTER_LINEAR",
            "dtype": "float32",
            "scale": "uint8 / float32(255.0)",
            "mean": [0.485, 0.456, 0.406],
            "std": [0.229, 0.224, 0.225],
        },
        "model_output": {
            "shape": [1, MODEL_OUTPUT_DIMENSION],
            "global_slice": [0, GLOBAL_DIMENSION],
        },
        "gallery_postprocess": "float32 L2 normalization before quantization",
        "storage": {
            "dtype": "IEEE-754 binary16",
            "byte_order": "little-endian",
            "row_major": True,
            "dimensions": GLOBAL_DIMENSION,
        },
    }


def load_model_contract(
    model_path: Path,
    report_path: Path,
    threads: int,
):
    model_file = ensure_file(model_path, "deployed V3 TFLite")
    model_sha = sha256_file(model_file)
    if model_sha not in ACCEPTED_DEPLOYED_TFLITE_SHA256S:
        raise BuildError(
            "Selected TFLite is not a pinned deployed pure-512-D E38 V3 artifact: "
            f"{model_sha} not in {sorted(ACCEPTED_DEPLOYED_TFLITE_SHA256S)}"
        )
    report = validate_export_report(report_path, model_sha)
    interpreter = create_interpreter(model_file, threads)
    interpreter.allocate_tensors()
    inputs = interpreter.get_input_details()
    outputs = interpreter.get_output_details()
    if len(inputs) != 1 or len(outputs) != 1:
        raise BuildError(
            f"Expected one model input/output, got {len(inputs)} input(s), {len(outputs)} output(s)"
        )
    input_detail = inputs[0]
    output_detail = outputs[0]
    input_shape = tuple(int(value) for value in input_detail["shape"])
    output_shape = tuple(int(value) for value in output_detail["shape"])
    if input_shape == (1, 3, IMAGE_SIZE, IMAGE_SIZE):
        input_layout = "NCHW"
    elif input_shape == (1, IMAGE_SIZE, IMAGE_SIZE, 3):
        input_layout = "NHWC"
    else:
        raise BuildError(f"Unexpected TFLite input shape: {input_shape}")
    if output_shape != (1, MODEL_OUTPUT_DIMENSION):
        raise BuildError(f"Unexpected TFLite output shape: {output_shape}")
    if input_detail["dtype"] != np.float32 or output_detail["dtype"] != np.float32:
        raise BuildError(
            f"Expected float32 model boundaries, got {input_detail['dtype']} -> {output_detail['dtype']}"
        )
    space_contract = embedding_space_contract(PARENT_E38_SHA256)
    space_hash = sha256_bytes(canonical_json_bytes(space_contract))
    contract = ModelContract(
        model_sha256=model_sha,
        input_shape=input_shape,
        output_shape=output_shape,
        input_layout=input_layout,
        export_report_sha256=sha256_file(ensure_file(report_path, "PrintLens export report")),
        checkpoint_sha256=normalized_sha(report["checkpoint"]["file_sha256"]),
        parent_e38_sha256=normalized_sha(report["parent_rc1_file_sha256"]),
        experiment_id=str(report["experiment_id"]),
        epoch=int(report["epoch"]),
        embedding_space_contract=space_contract,
        embedding_space_id=f"miror-v3-global-{space_hash[:24].lower()}",
    )
    return interpreter, input_detail, output_detail, contract


def read_rgb(path: Path) -> np.ndarray:
    encoded = np.fromfile(path, dtype=np.uint8)
    if encoded.size == 0:
        raise BuildError(f"Empty image file: {path}")
    bgr = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if bgr is None:
        raise BuildError(f"OpenCV could not decode image: {path}")
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def preprocess_rgb(rgb: np.ndarray, input_layout: str) -> np.ndarray:
    resized = cv2.resize(
        rgb,
        (IMAGE_SIZE, IMAGE_SIZE),
        interpolation=cv2.INTER_LINEAR,
    ).astype(np.float32)
    resized *= np.float32(1.0 / 255.0)
    normalized = (resized - MEAN) / STD
    if input_layout == "NCHW":
        tensor = np.transpose(normalized, (2, 0, 1))[None, ...]
    elif input_layout == "NHWC":
        tensor = normalized[None, ...]
    else:
        raise AssertionError(f"Unsupported validated input layout: {input_layout}")
    return np.ascontiguousarray(tensor, dtype=np.float32)


def embed_one(
    path: Path,
    interpreter,
    input_detail: dict[str, Any],
    output_detail: dict[str, Any],
    input_layout: str,
) -> np.ndarray:
    tensor = preprocess_rgb(read_rgb(path), input_layout)
    interpreter.set_tensor(input_detail["index"], tensor)
    interpreter.invoke()
    full_output = np.asarray(
        interpreter.get_tensor(output_detail["index"])[0],
        dtype=np.float32,
    )
    if full_output.shape != (MODEL_OUTPUT_DIMENSION,):
        raise BuildError(f"Model changed output shape during inference: {full_output.shape}")
    if not np.all(np.isfinite(full_output)):
        raise BuildError(f"Model emitted non-finite output for {path}")
    global_embedding = full_output[:GLOBAL_DIMENSION].copy()
    norm = np.linalg.norm(global_embedding).astype(np.float32)
    if not np.isfinite(norm) or norm <= np.float32(1e-8):
        raise BuildError(f"Model emitted zero/invalid global embedding for {path}")
    global_embedding /= norm
    encoded = global_embedding.astype("<f2")
    decoded = encoded.astype(np.float32)
    if not np.all(np.isfinite(decoded)) or np.linalg.norm(decoded) <= np.float32(1e-8):
        raise BuildError(f"Float16 packing invalidated embedding for {path}")
    return encoded


def evenly_spaced_indices(total: int, count: int) -> tuple[int, ...]:
    if total <= 0 or count <= 0:
        return ()
    if count >= total:
        return tuple(range(total))
    return tuple(sorted({int(round(value)) for value in np.linspace(0, total - 1, count)}))


def load_anchor_manifest(
    path: Path,
    source_ids: Sequence[str],
    catalog_root: Path,
) -> list[tuple[int, str, str, Path]]:
    manifest_file = ensure_file(path, "anchor manifest")
    manifest_dir = manifest_file.parent.resolve()
    try:
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"Invalid anchor manifest JSON: {manifest_file}") from exc
    entries = raw.get("anchors") if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        raise BuildError(f"Anchor manifest must contain a non-empty 'anchors' list: {manifest_file}")
    parsed: list[tuple[int, str, str, Path]] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise BuildError(f"Anchor manifest entry {idx} is not an object")
        try:
            row_index = int(entry["row_index"])
            gallery_id = str(entry["gallery_id"])
            expected_sha = normalized_sha(entry["image_sha256"])
        except (KeyError, TypeError, ValueError) as exc:
            raise BuildError(
                f"Anchor manifest entry {idx} must define row_index, gallery_id, image_sha256"
            ) from exc
        if row_index < 0 or row_index >= len(source_ids):
            raise BuildError(
                f"Anchor manifest entry {idx} row_index {row_index} out of range (0..{len(source_ids)-1})"
            )
        actual_id = source_ids[row_index]
        if actual_id != gallery_id:
            raise BuildError(
                f"Anchor manifest entry {idx} mismatch at row {row_index}: "
                f"expected {gallery_id!r}, source has {actual_id!r}"
            )
        if not expected_sha or len(expected_sha) != 64:
            raise BuildError(f"Anchor manifest entry {idx} has invalid image_sha256: {expected_sha!r}")
        raw_image_file = entry.get("image_file")
        if isinstance(raw_image_file, str) and raw_image_file.strip():
            cand = (manifest_dir / raw_image_file).resolve()
            if manifest_dir not in cand.parents:
                raise BuildError(
                    f"Anchor manifest entry {idx} image_file escapes manifest directory: {raw_image_file!r}"
                )
            img_path = cand if cand.is_file() else id_to_catalog_path(catalog_root, gallery_id)
        else:
            img_path = id_to_catalog_path(catalog_root, gallery_id)
        if not img_path.is_file():
            raise BuildError(f"Anchor image missing for row {row_index} ({gallery_id!r}): {img_path}")
        actual_sha = sha256_file(img_path)
        if actual_sha != expected_sha:
            raise BuildError(
                f"Anchor image SHA-256 mismatch for row {row_index} ({gallery_id!r}): "
                f"{actual_sha} != {expected_sha}"
            )
        parsed.append((row_index, gallery_id, expected_sha, img_path))
    return parsed


def gate_source_space(
    source: SourceGallery,
    catalog_root: Path,
    interpreter,
    input_detail: dict[str, Any],
    output_detail: dict[str, Any],
    input_layout: str,
    anchor_count: int,
    minimum_cosine: float,
    anchor_manifest_path: Path | None = None,
) -> dict[str, Any]:
    anchor_manifest_sha: str | None = None
    if anchor_manifest_path is not None:
        anchor_entries = load_anchor_manifest(anchor_manifest_path, source.ids, catalog_root)
        resolved_targets = [(row_idx, gid, img_p) for row_idx, gid, _sha, img_p in anchor_entries]
        anchor_manifest_sha = sha256_file(ensure_file(anchor_manifest_path, "anchor manifest"))
    else:
        indices = evenly_spaced_indices(len(source.ids), anchor_count)
        resolved_targets = [
            (idx, source.ids[idx], id_to_catalog_path(catalog_root, source.ids[idx]))
            for idx in indices
        ]
    if not resolved_targets:
        raise BuildError("Source-space validation requires at least one baseline anchor")
    effective_min_cosine = max(float(minimum_cosine), 0.995) if anchor_manifest_path is not None else float(minimum_cosine)
    source_matrix = np.frombuffer(source.payload, dtype="<f2").reshape(
        len(source.ids), GLOBAL_DIMENSION
    )
    samples: list[tuple[int, str, float]] = []
    for index, card_id, target_path in resolved_targets:
        candidate = embed_one(
            target_path,
            interpreter,
            input_detail,
            output_detail,
            input_layout,
        ).astype(np.float32)
        existing = source_matrix[index].astype(np.float32)
        denominator = float(np.linalg.norm(candidate) * np.linalg.norm(existing))
        cosine = float(np.dot(candidate, existing) / max(denominator, 1e-12))
        samples.append((index, card_id, cosine))
    values = np.asarray([sample[2] for sample in samples], dtype=np.float64)
    worst = min(samples, key=lambda sample: sample[2])
    report: dict[str, Any] = {
        "anchor_count": len(samples),
        "minimum_required_cosine": effective_min_cosine,
        "cosine_min": float(np.min(values)),
        "cosine_median": float(np.median(values)),
        "cosine_max": float(np.max(values)),
        "worst_row": worst[0],
        "worst_id": worst[1],
    }
    if anchor_manifest_sha is not None:
        report["anchor_manifest_sha256"] = anchor_manifest_sha
    if not np.all(np.isfinite(values)) or report["cosine_min"] < effective_min_cosine:
        raise BuildError(
            "Source-space anchor gate failed: "
            f"minimum cosine {report['cosine_min']:.8f} < {effective_min_cosine:.8f} "
            f"at row {worst[0]} ({worst[1]})"
        )
    return report


_WORKER_STATE: dict[str, Any] = {}


def _init_embed_worker(model_path_str: str, threads: int, input_layout: str) -> None:
    interp = create_interpreter(Path(model_path_str), threads)
    interp.allocate_tensors()
    _WORKER_STATE["interp"] = interp
    _WORKER_STATE["in_det"] = interp.get_input_details()[0]
    _WORKER_STATE["out_det"] = interp.get_output_details()[0]
    _WORKER_STATE["layout"] = input_layout


def _worker_embed_path(path_str: str) -> bytes:
    encoded = embed_one(
        Path(path_str),
        _WORKER_STATE["interp"],
        _WORKER_STATE["in_det"],
        _WORKER_STATE["out_det"],
        _WORKER_STATE["layout"],
    )
    return encoded.tobytes()


def gate_genesis_self_consistency(
    output_ids: Sequence[str],
    catalog_root: Path,
    interpreter,
    input_detail: dict[str, Any],
    output_detail: dict[str, Any],
    input_layout: str,
    anchor_count: int,
    minimum_cosine: float,
) -> dict[str, Any]:
    indices = evenly_spaced_indices(len(output_ids), min(anchor_count, 16))
    if not indices:
        raise BuildError("Genesis self-consistency gate requires at least one output row")
    samples: list[tuple[int, str, float]] = []
    for idx in indices:
        cid = output_ids[idx]
        p = id_to_catalog_path(catalog_root, cid)
        first = embed_one(p, interpreter, input_detail, output_detail, input_layout).astype(np.float32)
        second = embed_one(p, interpreter, input_detail, output_detail, input_layout).astype(np.float32)
        denom = float(np.linalg.norm(first) * np.linalg.norm(second))
        cosine = float(np.dot(first, second) / max(denom, 1e-12))
        samples.append((idx, cid, cosine))
    values = np.asarray([s[2] for s in samples], dtype=np.float64)
    worst = min(samples, key=lambda s: s[2])
    report = {
        "genesis": True,
        "anchor_count": len(samples),
        "minimum_required_cosine": minimum_cosine,
        "cosine_min": float(np.min(values)),
        "cosine_median": float(np.median(values)),
        "cosine_max": float(np.max(values)),
        "worst_row": worst[0],
        "worst_id": worst[1],
    }
    if not np.all(np.isfinite(values)) or report["cosine_min"] < minimum_cosine:
        raise BuildError(f"Genesis self-consistency gate failed: {report}")
    return report


def encode_ids(ids: Sequence[str]) -> bytes:
    return ("\n".join(ids) + "\n").encode("utf-8")


def embed_ids(
    ids: Sequence[str],
    catalog_root: Path,
    interpreter,
    input_detail: dict[str, Any],
    output_detail: dict[str, Any],
    input_layout: str,
    *,
    progress_every: int,
    workers: int = 1,
    model_path: Path | None = None,
) -> bytes:
    matrix = np.empty((len(ids), GLOBAL_DIMENSION), dtype="<f2")
    total = len(ids)
    if total == 0:
        return b""
    if workers > 1 and model_path is not None and total >= 32:
        paths_str = [str(id_to_catalog_path(catalog_root, card_id)) for card_id in ids]
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=workers,
            initializer=_init_embed_worker,
            initargs=(str(model_path), 1, input_layout),
        ) as pool:
            for index, raw_row in enumerate(pool.map(_worker_embed_path, paths_str, chunksize=64)):
                matrix[index] = np.frombuffer(raw_row, dtype="<f2")
                completed = index + 1
                if progress_every > 0 and (completed == total or completed % progress_every == 0):
                    print(f"embedded {completed:,}/{total:,}", flush=True)
        return matrix.tobytes(order="C")

    for index, card_id in enumerate(ids):
        matrix[index] = embed_one(
            id_to_catalog_path(catalog_root, card_id),
            interpreter,
            input_detail,
            output_detail,
            input_layout,
        )
        completed = index + 1
        if progress_every > 0 and (completed == total or completed % progress_every == 0):
            print(f"embedded {completed:,}/{total:,}", flush=True)
    return matrix.tobytes(order="C")


def write_durable(path: Path, payload: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def write_transaction(
    output_dir: Path,
    bin_payload: bytes,
    ids_payload: bytes,
    manifest: dict[str, Any],
) -> None:
    output = output_dir.expanduser().resolve()
    if output.exists():
        raise BuildError(
            f"Output directory already exists; choose a fresh staging path: {output}"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.building-", dir=str(output.parent))
    )
    try:
        write_durable(temporary / "master_index_v3.bin", bin_payload)
        write_durable(temporary / "master_index_v3_ids.txt", ids_payload)
        manifest_payload = json.dumps(
            manifest,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ).encode("utf-8") + b"\n"
        write_durable(temporary / "master_index_v3_build.json", manifest_payload)

        staged_ids, staged_ids_payload = parse_ids_file(
            temporary / "master_index_v3_ids.txt"
        )
        if staged_ids_payload != ids_payload:
            raise BuildError("Staged ids changed after write")
        validate_matrix(
            (temporary / "master_index_v3.bin").read_bytes(),
            len(staged_ids),
            label="staged index",
        )
        if sha256_file(temporary / "master_index_v3.bin") != manifest["outputs"]["index_sha256"]:
            raise BuildError("Staged index hash differs from manifest")
        if sha256_file(temporary / "master_index_v3_ids.txt") != manifest["outputs"]["ids_sha256"]:
            raise BuildError("Staged ids hash differs from manifest")

        # A same-parent directory rename publishes the coherent pair and its
        # manifest together.  We deliberately refuse in-place overwrite.
        os.replace(temporary, output)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a prefix-stable Miror V3 global gallery into a fresh staging directory.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--mode", choices=("append", "rebuild"), required=True)
    parser.add_argument("--catalog-root", type=Path, default=DEFAULT_CATALOG_ROOT)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="Canonical per-set card cache (default: <catalog-root>/_cache)",
    )
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--export-report", type=Path, default=DEFAULT_EXPORT_REPORT)
    parser.add_argument(
        "--source-bin",
        type=Path,
        default=None,
        help="Index binary from the immediately previous published content release (omit with --genesis)",
    )
    parser.add_argument(
        "--source-ids",
        type=Path,
        default=None,
        help="IDs ledger paired with --source-bin from that same previous release (omit with --genesis)",
    )
    parser.add_argument(
        "--genesis",
        action="store_true",
        help="Build v1 of a brand-new pack gallery without an existing source index",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Parallel TFLite embedding worker processes (1 thread per worker when >1)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Fresh directory atomically created after every gate passes",
    )
    parser.add_argument(
        "--set-dir",
        action="append",
        default=[],
        help="Catalog set-folder name to include; repeat for multiple sets",
    )
    parser.add_argument(
        "--all-new",
        action="store_true",
        help="Discover new images under every catalog <set>/images directory",
    )
    parser.add_argument(
        "--existing-only",
        action="store_true",
        help="Re-embed the immutable source ledger without adding rows",
    )
    parser.add_argument(
        "--allow-no-new-rows",
        action="store_true",
        help="allow an explicit set maintenance build whose append adds no gallery row",
    )
    parser.add_argument(
        "--allow-missing-images",
        action="store_true",
        help="maintenance only: skip cache cards still lacking images while embedding every available row",
    )
    parser.add_argument(
        "--allow-missing-images-set",
        action="append",
        default=[],
        help=(
            "maintenance only: catalog set-folder name allowed to skip cache cards "
            "lacking images; repeat for multiple sets"
        ),
    )
    parser.add_argument(
        "--append-headless",
        action="store_true",
        help=(
            "headless append mode: skip full-corpus image existence scan on the immutable "
            "source.ids prefix, validate only fixed --anchor-manifest images and new rows"
        ),
    )
    parser.add_argument(
        "--anchor-manifest",
        type=Path,
        default=None,
        help="JSON manifest of fixed (row_index, gallery_id, image_sha256) anchor entries",
    )
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--anchor-count", type=int, default=32)
    parser.add_argument("--minimum-anchor-cosine", type=float, default=0.995)
    parser.add_argument("--progress-every", type=int, default=100)
    parser.add_argument(
        "--expected-source-bin-sha256",
        help="Optional release-lineage pin for the source binary",
    )
    parser.add_argument(
        "--expected-source-ids-sha256",
        help="Optional release-lineage pin for the source row ledger",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run source/model/row-order and source-space anchor gates without writing",
    )
    return parser.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.threads < 1:
        raise BuildError("--threads must be positive")
    if args.workers < 1:
        raise BuildError("--workers must be positive")
    if args.anchor_count < 1:
        raise BuildError("--anchor-count must be positive")
    if not 0.0 < args.minimum_anchor_cosine <= 1.0:
        raise BuildError("--minimum-anchor-cosine must be in (0, 1]")
    if args.progress_every < 0:
        raise BuildError("--progress-every cannot be negative")
    if args.genesis:
        if args.source_bin is not None or args.source_ids is not None:
            raise BuildError("--genesis cannot be combined with --source-bin or --source-ids")
        if args.existing_only:
            raise BuildError("--genesis cannot be combined with --existing-only")
        if args.append_headless:
            raise BuildError("--append-headless cannot be combined with --genesis")
        if args.anchor_manifest is not None:
            raise BuildError("--anchor-manifest cannot be combined with --genesis")
    else:
        if args.source_bin is None or args.source_ids is None:
            raise BuildError("--source-bin and --source-ids are required unless --genesis is passed")
    if args.append_headless:
        if args.mode != "append":
            raise BuildError("--append-headless is only valid with --mode append")
        if args.anchor_manifest is None:
            raise BuildError("--append-headless requires --anchor-manifest")
    if args.allow_no_new_rows and (not args.set_dir or args.all_new or args.existing_only):
        raise BuildError(
            "--allow-no-new-rows is only valid with one or more explicit --set-dir values"
        )
    if args.allow_missing_images and not args.genesis and (not args.set_dir or args.all_new or args.existing_only):
        raise BuildError(
            "--allow-missing-images is only valid with --genesis or one or more explicit maintenance --set-dir values"
        )
    if args.allow_missing_images_set:
        if not args.set_dir or args.all_new or args.existing_only:
            raise BuildError(
                "--allow-missing-images-set is only valid with one or more explicit --set-dir values"
            )
        normalized_requested = {validate_set_dir_name(value).casefold() for value in args.set_dir}
        normalized_allowed = [
            validate_set_dir_name(value) for value in args.allow_missing_images_set
        ]
        if len({value.casefold() for value in normalized_allowed}) != len(normalized_allowed):
            raise BuildError("Duplicate/case-colliding --allow-missing-images-set values")
        unknown_allowed = [
            value for value in normalized_allowed if value.casefold() not in normalized_requested
        ]
        if unknown_allowed:
            raise BuildError(
                "--allow-missing-images-set values must also be passed via --set-dir: "
                + ", ".join(repr(value) for value in unknown_allowed)
            )


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    validate_args(args)
    catalog_root = ensure_directory(args.catalog_root, "catalog root")
    cache_dir = ensure_directory(
        args.cache_dir if args.cache_dir is not None else catalog_root / "_cache",
        "canonical cache directory",
    )
    model_path = ensure_file(args.model, "deployed V3 TFLite")
    report_path = ensure_file(args.export_report, "PrintLens export report")
    output_dir = args.output_dir.expanduser().resolve()
    if output_dir.exists():
        raise BuildError(
            f"Output directory already exists; choose a fresh staging path: {output_dir}"
        )

    if args.genesis:
        empty_sha = sha256_bytes(b"")
        source = SourceGallery(
            ids=(),
            payload=b"",
            bin_sha256=empty_sha,
            ids_sha256=empty_sha,
            norm_min=0.0,
            norm_max=0.0,
        )
    else:
        source = load_source_gallery(args.source_bin, args.source_ids)
        expected_bin = normalized_sha(args.expected_source_bin_sha256)
        expected_ids = normalized_sha(args.expected_source_ids_sha256)
        if expected_bin and source.bin_sha256 != expected_bin:
            raise BuildError(
                f"Source index hash mismatch: {source.bin_sha256} != {expected_bin}"
            )
        if expected_ids and source.ids_sha256 != expected_ids:
            raise BuildError(f"Source ids hash mismatch: {source.ids_sha256} != {expected_ids}")
        if not args.append_headless:
            validate_source_catalog(catalog_root, source.ids)
    plan = make_build_plan(
        catalog_root,
        cache_dir,
        source.ids,
        args.set_dir,
        all_new=bool(args.all_new),
        existing_only=bool(args.existing_only),
        mode=args.mode,
        allow_no_new_rows=bool(args.allow_no_new_rows),
        allow_missing_images=bool(args.allow_missing_images),
        allow_missing_images_sets=args.allow_missing_images_set,
        append_headless=bool(args.append_headless),
    )
    if args.append_headless:
        missing_new_images = [
            gallery_id
            for gallery_id in plan.new_ids
            if not id_to_catalog_path(catalog_root, gallery_id).is_file()
        ]
        if missing_new_images:
            raise BuildError(
                f"Headless append is missing local image files for new rows: {missing_new_images[:10]}"
            )

    interpreter, input_detail, output_detail, model_contract = load_model_contract(
        model_path,
        report_path,
        args.threads,
    )
    if args.genesis:
        anchor_report: dict[str, Any] | None = gate_genesis_self_consistency(
            plan.output_ids,
            catalog_root,
            interpreter,
            input_detail,
            output_detail,
            model_contract.input_layout,
            args.anchor_count,
            args.minimum_anchor_cosine,
        )
    else:
        anchor_report = gate_source_space(
            source,
            catalog_root,
            interpreter,
            input_detail,
            output_detail,
            model_contract.input_layout,
            args.anchor_count,
            args.minimum_anchor_cosine,
            anchor_manifest_path=args.anchor_manifest,
        )

    plan_summary = {
        "mode": args.mode,
        "source_rows": len(source.ids),
        "new_rows": len(plan.new_ids),
        "output_rows": len(plan.output_ids),
        "selected_sets": list(plan.selected_sets),
        "selection_mode": plan.selection_mode,
        "canonical_cache_cards": plan.canonical_card_count,
        "orphan_images_excluded": len(plan.orphan_images),
        "cache_cards_missing_images": list(plan.missing_image_ids),
        "embedding_space_id": model_contract.embedding_space_id,
        "model_sha256": model_contract.model_sha256,
        "source_bin_sha256": source.bin_sha256,
        "source_ids_sha256": source.ids_sha256,
        "output_dir": str(output_dir),
        "dry_run": bool(args.dry_run),
        "source_space_anchor_gate": anchor_report,
    }
    print(json.dumps(plan_summary, ensure_ascii=False, indent=2, sort_keys=True))
    if plan.orphan_images:
        print(
            "WARNING: excluded image files absent from the canonical card cache:\n  "
            + "\n  ".join(plan.orphan_images),
            file=sys.stderr,
        )
    if plan.missing_image_ids:
        print(
            "WARNING: maintenance cache cards still lacking images were not embedded:\n  "
            + "\n  ".join(plan.missing_image_ids),
            file=sys.stderr,
        )
    if args.dry_run:
        return 0

    if args.mode == "append":
        new_payload = embed_ids(
            plan.new_ids,
            catalog_root,
            interpreter,
            input_detail,
            output_detail,
            model_contract.input_layout,
            progress_every=args.progress_every,
            workers=args.workers,
            model_path=model_path,
        )
        bin_payload = source.payload + new_payload
        if bin_payload[: len(source.payload)] != source.payload:
            raise AssertionError("Internal error: append changed source bytes")
        prefix_bytes_preserved = True
        embedded_rows = len(plan.new_ids)
    else:
        bin_payload = embed_ids(
            plan.output_ids,
            catalog_root,
            interpreter,
            input_detail,
            output_detail,
            model_contract.input_layout,
            progress_every=args.progress_every,
            workers=args.workers,
            model_path=model_path,
        )
        prefix_bytes_preserved = bool(args.genesis)
        embedded_rows = len(plan.output_ids)

    ids_payload = encode_ids(plan.output_ids)
    norm_min, norm_max = validate_matrix(
        bin_payload,
        len(plan.output_ids),
        label="built index",
    )
    index_sha = sha256_bytes(bin_payload)
    ids_sha = sha256_bytes(ids_payload)
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest: dict[str, Any] = {
        "artifact_kind": "miror_v3_global_index_build",
        "schema_version": 1,
        "tool_version": TOOL_VERSION,
        "tool_sha256": sha256_file(Path(__file__).resolve()),
        "generated_at": generated_at,
        "mode": args.mode,
        "append_headless": bool(args.append_headless),
        "catalog_root": str(catalog_root),
        "canonical_cache_dir": str(cache_dir),
        "row_order": {
            "policy": (
                "immutable source ids prefix; new ids sorted by "
                "(casefolded POSIX relative id, POSIX relative id) and appended"
            ),
            "source_rows": len(source.ids),
            "new_rows": len(plan.new_ids),
            "output_rows": len(plan.output_ids),
            "selected_sets": list(plan.selected_sets),
            "selection_mode": plan.selection_mode,
            "canonical_cache_cards": plan.canonical_card_count,
            "orphan_images_excluded": list(plan.orphan_images),
            "cache_cards_missing_images": list(plan.missing_image_ids),
            "prefix_ids_preserved": plan.output_ids[: len(source.ids)] == source.ids,
            "prefix_bytes_preserved": prefix_bytes_preserved,
            "new_ids": list(plan.new_ids),
            "no_new_rows_explicitly_allowed": bool(args.allow_no_new_rows),
        },
        "source": {
            "genesis": bool(args.genesis),
            "index_path": None if args.genesis else str(ensure_file(args.source_bin, "source index")),
            "ids_path": None if args.genesis else str(ensure_file(args.source_ids, "source ids")),
            "rows": len(source.ids),
            "index_sha256": source.bin_sha256,
            "ids_sha256": source.ids_sha256,
            "float16_norm_min": source.norm_min,
            "float16_norm_max": source.norm_max,
        },
        "model": {
            "release_role": "fused Miror Embedding V3 + PrintLens V2 app asset",
            "global_branch": "frozen Camera-Arc epoch 38",
            "detail_branch": "PrintLens V2 best checkpoint epoch 14",
            "path": str(model_path),
            "tflite_sha256": model_contract.model_sha256,
            "export_report_path": str(report_path),
            "export_report_sha256": model_contract.export_report_sha256,
            "checkpoint_sha256": model_contract.checkpoint_sha256,
            "parent_e38_sha256": model_contract.parent_e38_sha256,
            "experiment_id": model_contract.experiment_id,
            "epoch": model_contract.epoch,
            "input_shape": list(model_contract.input_shape),
            "input_layout": model_contract.input_layout,
            "output_shape": list(model_contract.output_shape),
            "output_segments": EXPECTED_OUTPUT_SEGMENTS,
            "global_slice": [0, GLOBAL_DIMENSION],
            "threads": args.threads,
        },
        "embedding_space_id": model_contract.embedding_space_id,
        "embedding_space_contract": model_contract.embedding_space_contract,
        "source_space_anchor_gate": anchor_report,
        "build": {
            "embedded_rows": embedded_rows,
            "opencv_version": cv2.__version__,
            "numpy_version": np.__version__,
            "python_version": sys.version.split()[0],
        },
        "family_assets": {
            "delivery": "APK/Play-release gated",
            "read_by_this_tool": False,
            "modified_by_this_tool": False,
            "emitted_by_this_tool": False,
            "compatibility_mechanism": "immutable global ids row prefix",
        },
        "outputs": {
            "index_name": "master_index_v3.bin",
            "ids_name": "master_index_v3_ids.txt",
            "rows": len(plan.output_ids),
            "dimensions": GLOBAL_DIMENSION,
            "dtype": "float16-little-endian",
            "index_bytes": len(bin_payload),
            "index_sha256": index_sha,
            "ids_sha256": ids_sha,
            "float16_norm_min": norm_min,
            "float16_norm_max": norm_max,
        },
    }
    write_transaction(output_dir, bin_payload, ids_payload, manifest)
    print(
        json.dumps(
            {
                "status": "built",
                "output_dir": str(output_dir),
                "rows": len(plan.output_ids),
                "index_sha256": index_sha,
                "ids_sha256": ids_sha,
                "manifest": str(output_dir / "master_index_v3_build.json"),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BuildError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        raise SystemExit(2)
