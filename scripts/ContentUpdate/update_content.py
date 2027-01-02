"""Canonical one-command producer for a Miror OTA card-content release.

The command stages, verifies, and atomically publishes a local build directory;
it never overwrites application assets and never uploads a GitHub release.  Its
baseline must be the immediately previous OTA release (or, for the first run,
an explicitly selected APK asset directory).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import content_keys
import content_signature
import verify_content_release as release_verifier


SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
DEFAULT_DATA_ROOT = Path(
    os.environ.get("MIROR_CARD_DATA_ROOT", r"D:\Selenite TCG Scanner\data\originals\en")
)
DEFAULT_OUTPUT_ROOT = SCRIPT_DIR / "build"
OTA_FILES = ("cards.db", "master_index_v3.bin", "master_index_v3_ids.txt")
PRICING_MODES = ("preserve", "fill-missing", "refresh", "strip")


class PipelineError(RuntimeError):
    """A fail-closed orchestration error."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def require_baseline(path: Path) -> dict[str, Path]:
    root = path.expanduser().resolve()
    if not root.is_dir():
        raise PipelineError(f"baseline directory does not exist: {root}")
    files: dict[str, Path] = {}
    for name in OTA_FILES:
        candidate = root / name
        if not candidate.is_file() or candidate.stat().st_size <= 0:
            raise PipelineError(f"baseline is missing {name}: {candidate}")
        files[name] = candidate
    return files


def baseline_content_version(database: Path) -> int | None:
    uri = f"file:{database.resolve().as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    try:
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_meta'"
        ).fetchone()
        if not has_meta:
            return None
        row = conn.execute(
            "SELECT value FROM content_meta WHERE key='content_version'"
        ).fetchone()
        if row is None:
            return None
        return int(row[0])
    except (sqlite3.Error, TypeError, ValueError) as exc:
        raise PipelineError(f"cannot read baseline content version from {database}: {exc}") from exc
    finally:
        conn.close()


def validate_local_set_id(value: str) -> str:
    # Keep this grammar identical to pull_tcgdex_set.py.  Underscore is the
    # catalog folder delimiter and therefore cannot be part of the id itself.
    import re

    candidate = value.strip()
    if (
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", candidate)
        or ".." in candidate
    ):
        raise PipelineError(f"invalid local set id: {value!r}")
    return candidate


def resolve_set_directory(data_root: Path, local_set_id: str) -> Path:
    matches = sorted(
        child
        for child in data_root.iterdir()
        if child.is_dir()
        and child.name.casefold().startswith(f"{local_set_id}_".casefold())
        and (child / "images").is_dir()
    )
    if len(matches) != 1:
        raise PipelineError(
            f"expected exactly one '<setId>_<name>' folder for {local_set_id!r}; found {matches}"
        )
    return matches[0]


def normalize_set_ids(value: str | Sequence[str] | None) -> list[str]:
    """One set or several, as a list.

    A bare string stays a single set rather than being iterated into
    characters, so every existing single-set caller keeps working unchanged.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


def resolve_index_set_directories(
    data_root: Path,
    selected_set_ids: str | Sequence[str],
    baseline: release_verifier.DbSnapshot,
    candidate: release_verifier.DbSnapshot,
) -> tuple[Path, ...]:
    """Include every canonical set that contributes a newly added DB card.

    `cards.db` is rebuilt from the complete canonical cache, not only the set
    selected in the TUI. Another reviewed set can therefore contain committed
    additions that were not present in the immediate release baseline. The
    gallery must index those additions in the same release or the app would
    receive cards it cannot scan.
    """

    new_ids = candidate.ids - baseline.ids
    contributing_set_ids: set[str] = set()
    for card_id in new_ids:
        set_id = str(candidate.card_sets.get(card_id) or "").strip()
        if not set_id:
            raise PipelineError(f"new card {card_id!r} has no canonical setId")
        contributing_set_ids.add(validate_local_set_id(set_id))

    ordered_ids = normalize_set_ids(selected_set_ids)
    selected_folded = {set_id.casefold() for set_id in ordered_ids}
    ordered_ids.extend(
        set_id
        for set_id in sorted(contributing_set_ids, key=str.casefold)
        if set_id.casefold() not in selected_folded
    )
    return tuple(resolve_set_directory(data_root, set_id) for set_id in ordered_ids)


def run_stage(command: Sequence[str], label: str) -> None:
    print()
    print(f"=== {label} ===")
    print(subprocess.list2cmdline(list(command)))
    completed = subprocess.run(command, cwd=REPO_ROOT, check=False)
    if completed.returncode != 0:
        raise PipelineError(f"{label} failed with exit code {completed.returncode}")


def copy_verified(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    if sha256_file(source) != sha256_file(destination):
        raise PipelineError(f"copy hash mismatch: {source} -> {destination}")


def write_manifest(path: Path, payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def sign_release_directory(
    release_dir: Path,
    content_version: int,
    expected_ids: Sequence[str],
    *,
    pack_id: str = content_signature.DEFAULT_PACK_ID,
    format_gen: int = content_signature.CURRENT_FORMAT_GEN,
) -> dict[str, Any]:
    """Signs a staged release with `#miror-sig-v2` and proves rows stay unchanged."""
    canonical_pack = content_signature.validate_pack_id(pack_id)
    key_id, private_pem = content_keys.signing_key()
    signature_line = content_signature.sign_release(
        release_dir,
        content_version,
        private_pem,
        key_id,
        pack_id=canonical_pack,
        format_gen=format_gen,
    )
    content_signature.verify_release(
        release_dir,
        content_version,
        content_keys.public_keys(),
        pack_id=canonical_pack,
        format_gen=format_gen,
    )
    signed_ids = release_verifier.load_ids(release_dir / "master_index_v3_ids.txt")
    if tuple(signed_ids) != tuple(expected_ids):
        raise PipelineError("signing altered the gallery id rows")
    print(f"Signed release {canonical_pack}-v{content_version} (gen {format_gen}) with key {key_id}")
    return {
        "key_id": key_id,
        "pack_id": canonical_pack,
        "pack_version": content_version,
        "format_gen": format_gen,
        "line": signature_line,
    }


def stamp_index_metadata(database: Path, index_manifest_path: Path) -> None:
    try:
        manifest = json.loads(index_manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(f"cannot read index build manifest: {index_manifest_path} ({exc})") from exc
    model = manifest.get("model")
    outputs = manifest.get("outputs")
    contract = manifest.get("embedding_space_contract")
    if not isinstance(model, dict) or not isinstance(outputs, dict) or not isinstance(contract, dict) or not contract:
        raise PipelineError("index build manifest lacks model/output/embedding-space provenance")
    contract_bytes = json.dumps(
        contract, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    metadata = {
        "embedding_space_id": str(manifest.get("embedding_space_id") or ""),
        "embedding_space_contract_sha256": hashlib.sha256(contract_bytes).hexdigest().upper(),
        "embedding_model_sha256": str(model.get("tflite_sha256") or ""),
        "embedding_model_output_shape": json.dumps(model.get("output_shape"), separators=(",", ":")),
        "embedding_global_slice": json.dumps(model.get("global_slice"), separators=(",", ":")),
        "index_mode": str(manifest.get("mode") or ""),
        "index_rows": str(outputs.get("rows")),
        "index_dimensions": str(outputs.get("dimensions")),
        "index_bin_sha256": str(outputs.get("index_sha256") or ""),
        "index_ids_sha256": str(outputs.get("ids_sha256") or ""),
        "index_build_manifest_sha256": sha256_file(index_manifest_path),
    }
    if any(not value for value in metadata.values()):
        raise PipelineError(f"index build manifest produced incomplete DB metadata: {metadata}")

    conn = sqlite3.connect(database)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT OR REPLACE INTO content_meta(key,value) VALUES(?,?)",
            sorted(metadata.items()),
        )
        conn.commit()
        conn.execute("VACUUM")
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise PipelineError("cards.db failed integrity_check after index metadata stamp")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    with database.open("r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())


def quarantine_unscannable_new_cards(
    database: Path,
    baseline: release_verifier.DbSnapshot | None,
    gallery_ids: Sequence[str],
    catalog_only_sets: Sequence[str] = (),
) -> tuple[str, ...]:
    """Hold new DB rows until the same release can ship their embeddings."""

    before = release_verifier.read_db(database, "candidate cards.db before quarantine")
    indexed_exact_ids = {
        release_verifier.exact_id_from_gallery_id(value)
        for value in gallery_ids
    }
    baseline_ids = baseline.ids if baseline is not None else frozenset()
    unindexed_new = (before.ids - baseline_ids) - indexed_exact_ids
    approved_sets = set(catalog_only_sets)
    catalog_only_ids = sorted(
        card_id for card_id in unindexed_new if before.card_sets[card_id] in approved_sets
    )
    held = tuple(
        sorted(
            unindexed_new - set(catalog_only_ids),
            key=lambda value: (value.casefold(), value),
        )
    )
    if not held and not catalog_only_ids:
        return ()

    conn = sqlite3.connect(database)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
        }
        conn.executemany("DELETE FROM cards WHERE id=?", ((card_id,) for card_id in held))
        if held and "card_reprint_groups" in tables:
            conn.executemany(
                "DELETE FROM card_reprint_groups WHERE card_id=?",
                ((card_id,) for card_id in held),
            )
            rg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(card_reprint_groups)")}
            if "artwork_group_key" in rg_cols:
                for held_id in held:
                    old_art_key = f"pkm:art:{held_id}"
                    anchor_row = conn.execute(
                        "SELECT MIN(card_id) FROM card_reprint_groups WHERE artwork_group_key = ?",
                        (old_art_key,),
                    ).fetchone()
                    if anchor_row is not None and anchor_row[0]:
                        new_art_key = f"pkm:art:{anchor_row[0]}"
                        conn.execute(
                            "UPDATE card_reprint_groups SET artwork_group_key = ? WHERE artwork_group_key = ?",
                            (new_art_key, old_art_key),
                        )
        if held and "master_slots" in tables:
            conn.executemany(
                "DELETE FROM master_slots WHERE card_id=?",
                ((card_id,) for card_id in held),
            )
        if held and "cards_fts" in tables:
            conn.execute("INSERT INTO cards_fts(cards_fts) VALUES('rebuild')")
            conn.execute("INSERT INTO cards_fts(cards_fts) VALUES('optimize')")

        card_ids = [
            str(row[0])
            for row in conn.execute("SELECT id FROM cards ORDER BY id COLLATE BINARY")
        ]
        remaining = set(card_ids)
        missing_baseline = baseline_ids - remaining
        if missing_baseline:
            raise PipelineError(
                "quarantine attempted to remove baseline card IDs: "
                f"{sorted(missing_baseline)[:10]}"
            )
        coverage = conn.execute(
            """
            SELECT COUNT(pricingJson),COUNT(priceMarket),COUNT(priceLow),COUNT(priceHigh)
            FROM cards
            """
        ).fetchone()
        set_count = int(
            conn.execute(
                "SELECT COUNT(DISTINCT setId) FROM cards WHERE setId IS NOT NULL"
            ).fetchone()[0]
        )
        catalog_digest = hashlib.sha256()
        for card_id in sorted(card_ids, key=lambda value: (value.casefold(), value)):
            catalog_digest.update(card_id.encode("utf-8"))
            catalog_digest.update(b"\n")
        metadata = {
            "card_count": str(len(card_ids)),
            "set_count": str(set_count),
            "previous_card_count": str(len(baseline_ids)),
            "new_card_count": str(len(remaining - baseline_ids)),
            "removed_card_count": "0",
            "pricing_json_count": str(int(coverage[0])),
            "price_market_count": str(int(coverage[1])),
            "price_low_count": str(int(coverage[2])),
            "price_high_count": str(int(coverage[3])),
            "catalog_id_sha256": catalog_digest.hexdigest(),
            "quarantined_new_card_count": str(len(held)),
            "quarantined_new_card_ids": json.dumps(list(held), separators=(",", ":")),
            "quarantine_reason": "new canonical card has no release gallery embedding",
            "catalog_only_card_ids": json.dumps(catalog_only_ids, separators=(",", ":")),
        }
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='card_reprint_groups'"
        ).fetchone() is not None:
            rg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(card_reprint_groups)")}
            reprint_counts: dict[str, int] = {}
            func_counts: dict[str, int] = {}
            art_counts: dict[str, int] = {}
            has_func = "functional_group_key" in rg_cols
            has_art = "artwork_group_key" in rg_cols
            select_cols = [
                "reprint_group_key",
                "functional_group_key" if has_func else "NULL",
                "artwork_group_key" if has_art else "NULL",
            ]
            for rkey, fkey, akey in conn.execute(
                f"SELECT {', '.join(select_cols)} FROM card_reprint_groups"
            ):
                if rkey:
                    reprint_counts[str(rkey)] = reprint_counts.get(str(rkey), 0) + 1
                if fkey:
                    func_counts[str(fkey)] = func_counts.get(str(fkey), 0) + 1
                if akey:
                    art_counts[str(akey)] = art_counts.get(str(akey), 0) + 1
            metadata["reprint_group_count"] = str(len(reprint_counts))
            metadata["multi_print_group_count"] = str(sum(1 for c in reprint_counts.values() if c > 1))
            metadata["multi_print_card_count"] = str(sum(c for c in reprint_counts.values() if c > 1))
            if has_func:
                metadata["functional_group_count"] = str(len(func_counts))
                metadata["multi_functional_group_count"] = str(sum(1 for c in func_counts.values() if c > 1))
            if has_art:
                metadata["artwork_family_count"] = str(len(art_counts))
                metadata["multi_artwork_family_count"] = str(sum(1 for c in art_counts.values() if c > 1))
        conn.executemany(
            "INSERT OR REPLACE INTO content_meta(key,value) VALUES(?,?)",
            sorted(metadata.items()),
        )
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise PipelineError("cards.db failed integrity_check after unscannable-card quarantine")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    with database.open("r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    after = release_verifier.read_db(database, "candidate cards.db after quarantine")
    if baseline_ids - after.ids or any(card_id in after.ids for card_id in held):
        raise PipelineError("unscannable-card quarantine failed its post-write lineage check")
    return held


def build(args: argparse.Namespace) -> Path:
    # One release may carry several sets. Every downstream stage already accepts
    # repeated set flags, and the verifier validates the finished artifacts as a
    # whole, so batching costs no guarantee. Chaining one release per set would
    # instead mean re-baselining for each, which is more hand-offs to get wrong.
    tcgdex_set_ids = normalize_set_ids(getattr(args, "tcgdex_set_id", None))
    local_set_ids = [
        validate_local_set_id(value) for value in normalize_set_ids(args.local_set_id)
    ]
    if not local_set_ids:
        raise PipelineError("at least one --local-set-id is required")
    catalog_only_sets = normalize_set_ids(getattr(args, "catalog_only_set", None))
    if set(catalog_only_sets) - set(local_set_ids):
        raise PipelineError("catalog-only sets must also be selected local sets")
    skip_pull = bool(getattr(args, "skip_pull", False))
    # Only the pull consumes the remote ids, so a --skip-pull run may omit them.
    if not skip_pull and tcgdex_set_ids and len(tcgdex_set_ids) != len(local_set_ids):
        raise PipelineError(
            "--tcgdex-set-id and --local-set-id must be repeated the same number of "
            f"times and pair in order; got {len(tcgdex_set_ids)} and {len(local_set_ids)}"
        )
    duplicates = sorted(
        {
            set_id
            for set_id in local_set_ids
            if sum(1 for other in local_set_ids if other.casefold() == set_id.casefold()) > 1
        }
    )
    if duplicates:
        raise PipelineError(f"local set ids must be unique in one release: {duplicates}")
    maintenance_update = bool(
        args.maintenance_update
        or args.pricing_mode in ("fill-missing", "refresh")
        or catalog_only_sets
    )
    data_root = args.data_root.expanduser().resolve()
    if not data_root.is_dir():
        raise PipelineError(f"card data root does not exist: {data_root}")
    baseline_dir = args.baseline_dir.expanduser().resolve()
    baseline = require_baseline(baseline_dir)
    baseline_ids = release_verifier.load_ids(baseline["master_index_v3_ids.txt"])
    baseline_snapshot = release_verifier.read_db(baseline["cards.db"], "baseline cards.db")
    baseline_set_keys = {sid.casefold() for sid in baseline_snapshot.set_ids}
    has_new_set = any(sid.casefold() not in baseline_set_keys for sid in local_set_ids)
    allow_existing_strip_maintenance = bool(args.pricing_mode == "strip" and not has_new_set)
    release_verifier.validate_baseline_index_metadata(
        baseline_snapshot.content_meta,
        baseline,
        baseline_ids,
        allow_legacy_baseline=args.bootstrap_from_legacy_assets,
    )
    if args.bootstrap_from_legacy_assets and "index_bin_sha256" in baseline_snapshot.content_meta:
        raise PipelineError(
            "--bootstrap-from-legacy-assets was supplied for a baseline that already has canonical provenance"
        )
    release_verifier.validate_legacy_bootstrap_content_version(
        args.content_version,
        allow_legacy_baseline=args.bootstrap_from_legacy_assets,
    )
    old_version = baseline_content_version(baseline["cards.db"])
    if old_version is not None and args.content_version <= old_version:
        raise PipelineError(
            f"content version must advance beyond the immediate baseline: "
            f"{args.content_version} <= {old_version}"
        )

    pack_id = content_signature.validate_pack_id(
        getattr(args, "pack_id", content_signature.DEFAULT_PACK_ID)
    )
    format_gen = int(getattr(args, "format_gen", content_signature.CURRENT_FORMAT_GEN))
    use_pack_tag = bool(getattr(args, "use_pack_tag", False)) or pack_id != content_signature.DEFAULT_PACK_ID
    release_tag = f"{pack_id}-v{args.content_version}" if use_pack_tag else f"content-v{args.content_version}"

    output_root = args.output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    final_dir = output_root / release_tag
    if final_dir.exists():
        raise PipelineError(f"refusing to overwrite an existing release build: {final_dir}")

    if not skip_pull:
        # Each set is pulled and committed to the canonical source on its own,
        # exactly as a single-set run would. A later set failing therefore never
        # rolls back an earlier reviewed pull; the build simply stops before any
        # release artifact is produced.
        for tcgdex_set_id, local_set_id in zip(tcgdex_set_ids, local_set_ids):
            pull = [
                sys.executable,
                str(SCRIPT_DIR / "pull_tcgdex_set.py"),
                "--set-id",
                tcgdex_set_id,
                "--local-set-id",
                local_set_id,
                "--data-root",
                str(data_root),
                "--workers",
                str(args.pull_workers),
            ]
            if args.offline:
                pull.append("--offline")
            if args.require_pricing:
                pull.append("--require-pricing")
            if args.accept_scalar_corrections:
                pull.append("--accept-scalar-corrections")
            if maintenance_update or (args.pricing_mode == "strip" and local_set_id.casefold() in baseline_set_keys):
                pull.append("--allow-missing-images")
            run_stage(pull, f"Pull TCGdex set {tcgdex_set_id} -> {local_set_id}")

    set_dirs = [resolve_set_directory(data_root, set_id) for set_id in local_set_ids]
    for local_set_id in local_set_ids:
        cache_path = data_root / "_cache" / f"{local_set_id}.json"
        if not cache_path.is_file():
            raise PipelineError(f"canonical set cache is missing after pull: {cache_path}")

    temporary: Path | None = Path(
        tempfile.mkdtemp(prefix=f".{release_tag}.", dir=output_root)
    )
    try:
        release_dir = temporary / "release"
        release_dir.mkdir()
        index_dir = temporary / "index-build"

        # Discover any other canonical cache sets contributing newly added DB cards
        # BEFORE running build_v3_global_index.py so gallery-first builds never miss them.
        cache_dir = data_root / "_cache"
        contributing_set_ids: set[str] = set()
        if cache_dir.is_dir():
            for cache_file in sorted(cache_dir.glob("*.json")):
                try:
                    raw_cards = json.loads(cache_file.read_text(encoding="utf-8-sig"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(raw_cards, list):
                    continue
                for rec in raw_cards:
                    if not isinstance(rec, dict):
                        continue
                    cid = str(rec.get("id") or "").strip()
                    if cid and cid not in baseline_snapshot.ids:
                        sid = cache_file.stem
                        contributing_set_ids.add(validate_local_set_id(sid))
        # Image recovery must not grant metadata-write scope on historical sets.
        for sid in getattr(args, "embedding_set", ()) or ():
            contributing_set_ids.add(validate_local_set_id(sid))
        ordered_index_ids = list(local_set_ids)
        selected_folded = {sid.casefold() for sid in ordered_index_ids}
        ordered_index_ids.extend(
            sid for sid in sorted(contributing_set_ids, key=str.casefold)
            if sid.casefold() not in selected_folded
        )
        index_set_dirs = [resolve_set_directory(data_root, sid) for sid in ordered_index_ids]
        print(
            "Index scope: "
            + ", ".join(path.name for path in index_set_dirs)
        )

        # Build/append the V3 512-D gallery BEFORE build_cards_db_v3.py so new cards
        # participate in V3 embedding + visual reprint grouping on the very first build.
        index_command = [
            sys.executable,
            str(SCRIPT_DIR / "build_v3_global_index.py"),
            "--mode",
            args.index_mode,
            "--catalog-root",
            str(data_root),
            "--cache-dir",
            str(data_root / "_cache"),
            "--source-bin",
            str(baseline["master_index_v3.bin"]),
            "--source-ids",
            str(baseline["master_index_v3_ids.txt"]),
            "--expected-source-bin-sha256",
            sha256_file(baseline["master_index_v3.bin"]),
            "--expected-source-ids-sha256",
            # Body digest, not whole-file: the baseline is signed, and the index builder
            # hashes the rows it actually consumes.
            content_signature.sha256_ids_body_hex(
                baseline["master_index_v3_ids.txt"]
            ).upper(),
            "--threads",
            str(args.index_threads),
            "--anchor-count",
            str(args.anchor_count),
            "--output-dir",
            str(index_dir),
        ]
        for index_set_dir in index_set_dirs:
            index_command.extend(["--set-dir", index_set_dir.name])
        if getattr(args, "model", None) is not None:
            # The builder still enforces the frozen producer hash. This is a
            # path override, not permission to change embedding spaces/models.
            index_command.extend(["--model", str(args.model.expanduser().resolve())])
        if getattr(args, "export_report", None) is not None:
            index_command.extend(["--export-report", str(args.export_report.expanduser().resolve())])
        if getattr(args, "append_headless", False):
            index_command.append("--append-headless")
        if getattr(args, "anchor_manifest", None) is not None:
            index_command.extend(["--anchor-manifest", str(args.anchor_manifest.expanduser().resolve())])
        if maintenance_update:
            index_command.append("--allow-no-new-rows")
            index_command.append("--allow-missing-images")
        elif args.pricing_mode == "strip":
            if allow_existing_strip_maintenance:
                index_command.append("--allow-no-new-rows")
            for index_set_id, index_set_dir in zip(ordered_index_ids, index_set_dirs):
                if index_set_id.casefold() in baseline_set_keys:
                    index_command.extend(["--allow-missing-images-set", index_set_dir.name])
        run_stage(index_command, f"Build V3 global index ({args.index_mode})")

        copy_verified(index_dir / "master_index_v3.bin", release_dir / "master_index_v3.bin")
        copy_verified(index_dir / "master_index_v3_ids.txt", release_dir / "master_index_v3_ids.txt")
        release_ids = release_verifier.load_ids(release_dir / "master_index_v3_ids.txt")

        db_command = [
            sys.executable,
            str(SCRIPT_DIR / "build_cards_db_v3.py"),
            "--cache-dir",
            str(data_root / "_cache"),
            "--previous-db",
            str(baseline["cards.db"]),
            "--output",
            str(release_dir / "cards.db"),
            "--pack-id",
            pack_id,
            "--format-gen",
            str(format_gen),
            "--content-version",
            str(args.content_version),
            "--data-root",
            str(data_root),
            "--source-index-bin",
            str(release_dir / "master_index_v3.bin"),
            "--source-index-ids",
            str(release_dir / "master_index_v3_ids.txt"),
        ]
        if getattr(args, "artwork_feature_cache", None) is not None:
            db_command.extend(["--artwork-feature-cache", str(args.artwork_feature_cache.expanduser().resolve())])
        if getattr(args, "write_artwork_feature_cache", None) is not None:
            db_command.extend(["--write-artwork-feature-cache", str(args.write_artwork_feature_cache.expanduser().resolve())])
        if getattr(args, "pack_identity_registry", None) is not None:
            db_command.extend(["--pack-identity-registry", str(args.pack_identity_registry.expanduser().resolve())])
        for local_set_id in local_set_ids:
            db_command.extend(
                ["--require-set", local_set_id, "--metadata-update-set", local_set_id]
            )
        if args.pricing_mode == "strip":
            db_command.extend(["--pricing-mode", "strip"])
        elif args.pricing_mode != "preserve":
            db_command.extend(["--pricing-mode", args.pricing_mode])
            for local_set_id in local_set_ids:
                db_command.extend(["--pricing-update-set", local_set_id])
        run_stage(db_command, f"Build cards.db (pricing={args.pricing_mode})")

        quarantined_new_card_ids = quarantine_unscannable_new_cards(
            release_dir / "cards.db",
            baseline_snapshot,
            release_ids,
            catalog_only_sets=catalog_only_sets,
        )
        if quarantined_new_card_ids:
            print(
                "Held new canonical cards without release embeddings: "
                + ", ".join(quarantined_new_card_ids)
            )
        stamp_index_metadata(
            release_dir / "cards.db",
            index_dir / "master_index_v3_build.json",
        )

        verify_command = [
            sys.executable,
            str(SCRIPT_DIR / "verify_content_release.py"),
            "--release-dir",
            str(release_dir),
            "--baseline-dir",
            str(baseline_dir),
            "--index-manifest",
            str(index_dir / "master_index_v3_build.json"),
            "--pack-id",
            pack_id,
            "--format-gen",
            str(format_gen),
            "--content-version",
            str(args.content_version),
        ]
        for local_set_id in local_set_ids:
            verify_command.extend(
                ["--require-set", local_set_id, "--metadata-update-set", local_set_id]
            )
        for set_id in catalog_only_sets:
            verify_command.extend(["--catalog-only-set", set_id])
        if args.index_mode == "rebuild":
            verify_command.append("--allow-reembedded-prefix")
        if args.bootstrap_from_legacy_assets:
            verify_command.append("--allow-legacy-baseline")
        for local_set_id in local_set_ids:
            if maintenance_update or (args.pricing_mode == "strip" and local_set_id.casefold() in baseline_set_keys):
                verify_command.extend(["--maintenance-set", local_set_id])
        if args.pricing_mode == "strip":
            verify_command.extend(["--pricing-mode", "strip"])
        elif args.pricing_mode != "preserve":
            verify_command.extend(["--pricing-mode", args.pricing_mode])
            for local_set_id in local_set_ids:
                verify_command.extend(["--pricing-update-set", local_set_id])
        if pack_id == content_signature.DEFAULT_PACK_ID:
            verify_command.append("--require-pack-metadata")
        run_stage(verify_command, "Verify cross-artifact release contract")

        if getattr(args, "unsigned_stage", False):
            signature_manifest: dict[str, Any] = {"signed": False, "unsigned_stage": True}
        else:
            signature_manifest = sign_release_directory(
                release_dir,
                args.content_version,
                release_ids,
                pack_id=pack_id,
                format_gen=format_gen,
            )

        manifest = {
            "artifact_kind": "miror_ota_content_build",
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tag": release_tag,
            "pack_id": pack_id,
            "format_gen": format_gen,
            "content_version": args.content_version,
            "tcgdex_set_ids": tcgdex_set_ids,
            "local_set_ids": local_set_ids,
            "set_directories": [path.name for path in set_dirs],
            "indexed_set_directories": [path.name for path in index_set_dirs],
            "auto_indexed_set_ids": [
                path.name.split("_", 1)[0]
                for path in index_set_dirs
                if path.name.casefold() not in {other.name.casefold() for other in set_dirs}
            ],
            "index_mode": args.index_mode,
            "pricing_mode": args.pricing_mode,
            "pricing_update_sets": list(local_set_ids) if args.pricing_mode in ("fill-missing", "refresh") else [],
            "metadata_update_sets": list(local_set_ids),
            "maintenance_update": maintenance_update,
            "quarantined_new_card_ids": list(quarantined_new_card_ids),
            "catalog_only_sets": catalog_only_sets,
            "catalog_only_card_ids": json.loads(release_verifier.read_db(
                release_dir / "cards.db", "verified cards.db"
            ).content_meta.get("catalog_only_card_ids", "[]")),
            "legacy_baseline_bootstrap": bool(args.bootstrap_from_legacy_assets),
            "baseline": {
                "directory": str(baseline_dir),
                "content_version": old_version,
                "sha256": {name: sha256_file(path) for name, path in baseline.items()},
            },
            "source": {
                "data_root": str(data_root),
                "set_caches": {
                    set_id: {
                        "path": str(data_root / "_cache" / f"{set_id}.json"),
                        "sha256": sha256_file(data_root / "_cache" / f"{set_id}.json"),
                    }
                    for set_id in local_set_ids
                },
            },
            "release": {
                "directory": "release",
                "files": list(OTA_FILES),
                "sha256": {
                    name: sha256_file(release_dir / name)
                    for name in OTA_FILES
                },
                "signature": signature_manifest,
            },
            "index_build_manifest": "index-build/master_index_v3_build.json",
            "family_assets": {
                "delivery": "app-store release only",
                "modified": False,
                "included_in_ota": False,
            },
        }
        write_manifest(temporary / "content_build_manifest.json", manifest)
        os.replace(temporary, final_dir)
        temporary = None
        return final_dir
    finally:
        if temporary is not None and temporary.exists():
            try:
                temporary.resolve().relative_to(output_root)
            except ValueError as exc:
                raise PipelineError(f"refusing to clean unexpected temporary path: {temporary}") from exc
            shutil.rmtree(temporary)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pull one set and build a verified, staged three-file Miror OTA release.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--tcgdex-set-id",
        required=False,
        default=[],
        action="append",
        help="remote TCGdex set id, e.g. me05; repeat to put several sets in one release "
        "(pairs in order with --local-set-id; optional when --skip-pull is passed)",
    )
    parser.add_argument(
        "--local-set-id",
        required=True,
        action="append",
        help="Miror catalog set id, e.g. me5; repeat once per --tcgdex-set-id, in the same order",
    )
    parser.add_argument(
        "--pack-id",
        default=content_signature.DEFAULT_PACK_ID,
        help="canonical pack identifier (e.g. pokemon, mtg)",
    )
    parser.add_argument(
        "--format-gen",
        type=int,
        default=content_signature.CURRENT_FORMAT_GEN,
        help="pack format generation (1 = Miror 1.0 read-only pack format)",
    )
    parser.add_argument(
        "--use-pack-tag",
        action="store_true",
        help="output to <pack-id>-v<N> (e.g. pokemon-v15) instead of legacy content-v<N>",
    )
    parser.add_argument("--content-version", type=int, required=True)
    parser.add_argument(
        "--baseline-dir",
        type=Path,
        required=True,
        help="immediately previous release containing the exact three OTA assets",
    )
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--index-mode", choices=("append", "rebuild"), default="append")
    parser.add_argument("--model", type=Path, help="Location of the hash-pinned frozen OTA producer TFLite, if no longer app-bundled")
    parser.add_argument("--export-report", type=Path, default=None, help="Forward PrintLens export report path to build_v3_global_index.py")
    parser.add_argument("--embedding-set", action="append", default=[], help="Index additional recovered images only")
    parser.add_argument("--append-headless", action="store_true", help="Forward --append-headless to build_v3_global_index.py")
    parser.add_argument("--anchor-manifest", type=Path, default=None, help="Forward --anchor-manifest to build_v3_global_index.py")
    parser.add_argument("--artwork-feature-cache", type=Path, default=None, help="Forward --artwork-feature-cache to build_cards_db_v3.py")
    parser.add_argument("--write-artwork-feature-cache", type=Path, default=None, help="Forward --write-artwork-feature-cache to build_cards_db_v3.py")
    parser.add_argument("--pack-identity-registry", type=Path, default=None, help="Forward --pack-identity-registry to build_cards_db_v3.py")
    parser.add_argument(
        "--unsigned-stage",
        action="store_true",
        help="stage and verify without signing (requires --use-pack-tag and --pricing-mode strip)",
    )
    parser.add_argument(
        "--catalog-only-set", action="append", default=[], metavar="LOCAL_SET_ID",
        help="Explicitly include this selected set's new cards without images/vectors; all other sets still require embeddings",
    )
    parser.add_argument(
        "--pricing-mode",
        choices=PRICING_MODES,
        default="preserve",
        help=(
            "existing-price behavior for the selected set: preserve (routine), "
            "fill-missing, or refresh without null overwrites"
        ),
    )
    parser.add_argument(
        "--maintenance-update",
        action="store_true",
        help="allow an existing-set metadata/image update even when it adds no gallery row",
    )
    parser.add_argument("--pull-workers", type=int, default=4)
    parser.add_argument("--index-threads", type=int, default=4)
    parser.add_argument("--anchor-count", type=int, default=32)
    parser.add_argument(
        "--bootstrap-from-legacy-assets",
        action="store_true",
        help="one-time first-run acknowledgement for APK assets that predate embedded DB/index provenance",
    )
    parser.add_argument("--skip-pull", action="store_true", help="use an already reviewed canonical cache/image set")
    parser.add_argument("--offline", action="store_true", help="pull from the raw HTTP cache without network")
    parser.add_argument(
        "--require-pricing",
        action="store_true",
        help="block if normalized pricing coverage regresses for an already-priced card",
    )
    parser.add_argument(
        "--accept-scalar-corrections",
        action="store_true",
        help="explicitly stage populated scalar corrections from a fully fresh pull",
    )
    parser.add_argument(
        "--refresh-images",
        action="store_true",
        help="deprecated; routine updates cannot replace existing canonical image bytes",
    )
    args = parser.parse_args(argv)
    if args.content_version < 1:
        parser.error("--content-version must be positive")
    if args.pull_workers < 1 or args.index_threads < 1 or args.anchor_count < 1:
        parser.error("worker/thread/anchor counts must be positive")
    if args.refresh_images:
        parser.error(
            "--refresh-images is no longer supported; use a separately reviewed image migration"
        )
    if args.offline and args.accept_scalar_corrections:
        parser.error("cached/offline data cannot authorize populated scalar corrections")
    if args.skip_pull and (args.offline or args.refresh_images or args.require_pricing):
        parser.error("--offline/--refresh-images/--require-pricing have no effect with --skip-pull")
    if args.unsigned_stage and (not args.use_pack_tag or args.pricing_mode != "strip"):
        parser.error("--unsigned-stage requires --use-pack-tag and --pricing-mode strip")
    if args.append_headless and not args.anchor_manifest:
        parser.error("--append-headless requires --anchor-manifest")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        output = build(args)
    except (
        PipelineError,
        release_verifier.VerificationError,
        OSError,
        sqlite3.Error,
        ValueError,
    ) as exc:
        print(f"PIPELINE BLOCKED: {exc}", file=sys.stderr)
        return 1
    print()
    print(f"Verified local release: {output}")
    print(f"Upload exactly the three files in: {output / 'release'}")
    print("PrintLens family/detail assets were not changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
