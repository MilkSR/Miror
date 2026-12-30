#!/usr/bin/env python3
"""Canonical one-command producer for a staged, signed Miror MTG content release (#5, #6, #17).

Orchestrates:
  1. `pull_mtg_scryfall.py` — Scryfall bulk / live paper EN catalog & `cards.scryfall.io` images
     into Content Studio layout (`<data_root>/_cache/*.json` + `<set_code>_<Name>/images/`).
  2. `build_cards_db_v3.py` — Price-stripped `format_gen = 1` read-only `cards.db` with `camelCase`
     columns, pre-built `cards_fts`, filter B-tree indexes, `card_reprint_groups`, `master_slots`,
     `ANALYZE`, and `VACUUM`.
  3. `build_v3_global_index.py` — 512-D FP16 V3 visual matching gallery (`master_index_v3.bin` +
     `master_index_v3_ids.txt`) indexing front faces and distinct playable/token DFC back faces.
  4. `update_content.py` helpers — `quarantine_unscannable_new_cards` + `stamp_index_metadata` +
     `VACUUM` + `#miror-sig-v2` ECDSA P-256 signing.
  5. `verify_content_release.py` — Cross-artifact lineage, frozen Sigil codec sweep, price-strip
     invariance, and `--require-signature` verification.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import content_signature  # noqa: E402
import pull_mtg_scryfall  # noqa: E402
import update_content as pipeline  # noqa: E402
import verify_content_release as release_verifier  # noqa: E402


def build_mtg_release(args: argparse.Namespace) -> Path:
    pack_id = content_signature.validate_pack_id(args.pack_id)
    format_gen = int(args.format_gen)
    genesis = args.baseline_dir is None
    if genesis and args.content_version != 1:
        raise pipeline.PipelineError(f"genesis MTG build requires --content-version 1, got {args.content_version}")

    data_root = args.data_root.expanduser().resolve()
    output_root = args.output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    release_tag = f"{pack_id}-v{args.content_version}"
    final_dir = output_root / release_tag
    if final_dir.exists():
        raise pipeline.PipelineError(f"refusing to overwrite an existing release build: {final_dir}")

    if not args.skip_pull:
        pull_cmd = [
            sys.executable,
            str(SCRIPT_DIR / "pull_mtg_scryfall.py"),
            "--data-root",
            str(data_root),
            "--bulk-jsonl",
            str(args.bulk_jsonl.expanduser().resolve()),
            "--sets-cache",
            str(args.sets_cache.expanduser().resolve()),
            "--workers",
            str(args.pull_workers),
        ]
        for sc in args.set_code:
            pull_cmd.extend(["--set-code", sc])
        if args.offline:
            pull_cmd.append("--offline")
        pipeline.run_stage(pull_cmd, "Ingest Scryfall MTG catalog & CDN images")

    if not (data_root / "_cache").is_dir():
        raise pipeline.PipelineError(f"MTG canonical cache directory missing: {data_root / '_cache'}")

    baseline: dict[str, Path] | None = None
    baseline_snapshot: release_verifier.DbSnapshot | None = None
    if not genesis:
        assert args.baseline_dir is not None
        baseline_dir = args.baseline_dir.expanduser().resolve()
        baseline = pipeline.require_baseline(baseline_dir)
        baseline_ids = release_verifier.load_ids(baseline["master_index_v3_ids.txt"])
        baseline_snapshot = release_verifier.read_db(baseline["cards.db"], "baseline mtg cards.db")
        release_verifier.validate_baseline_index_metadata(
            baseline_snapshot.content_meta,
            baseline,
            baseline_ids,
            allow_legacy_baseline=False,
        )
        old_ver = pipeline.baseline_content_version(baseline["cards.db"])
        if old_ver is not None and args.content_version <= old_ver:
            raise pipeline.PipelineError(f"content version must advance beyond baseline: {args.content_version} <= {old_ver}")

    catalog_only_sets = [pull_mtg_scryfall.validate_set_code(s) for s in args.catalog_only_set]

    temporary: Path | None = Path(
        tempfile.mkdtemp(prefix=f".{release_tag}.", dir=output_root)
    )
    try:
        release_dir = temporary / "release"
        release_dir.mkdir()
        index_dir = temporary / "index-build"

        index_cmd = [
            sys.executable,
            str(SCRIPT_DIR / "build_v3_global_index.py"),
            "--mode",
            "rebuild" if genesis else args.index_mode,
            "--catalog-root",
            str(data_root),
            "--cache-dir",
            str(data_root / "_cache"),
            "--threads",
            str(args.index_threads),
            "--workers",
            str(args.index_workers),
            "--anchor-count",
            str(args.anchor_count),
            "--progress-every",
            str(args.progress_every),
            "--output-dir",
            str(index_dir),
        ]
        if genesis:
            index_cmd.extend(["--genesis", "--all-new"])
            if catalog_only_sets:
                index_cmd.append("--allow-missing-images")
        else:
            assert baseline is not None
            index_cmd.extend([
                "--source-bin",
                str(baseline["master_index_v3.bin"]),
                "--source-ids",
                str(baseline["master_index_v3_ids.txt"]),
                "--expected-source-bin-sha256",
                pipeline.sha256_file(baseline["master_index_v3.bin"]),
                "--expected-source-ids-sha256",
                content_signature.sha256_ids_body_hex(baseline["master_index_v3_ids.txt"]).upper(),
            ])
            if args.set_code:
                for sc in args.set_code:
                    set_dir = pipeline.resolve_set_directory(data_root, pull_mtg_scryfall.validate_set_code(sc))
                    index_cmd.extend(["--set-dir", set_dir.name])
                if catalog_only_sets:
                    index_cmd.append("--allow-missing-images")
            else:
                index_cmd.append("--all-new")
        if args.model is not None:
            index_cmd.extend(["--model", str(args.model.expanduser().resolve())])
        if getattr(args, "export_report", None) is not None:
            index_cmd.extend(["--export-report", str(args.export_report.expanduser().resolve())])
        if getattr(args, "append_headless", False):
            index_cmd.append("--append-headless")
        if getattr(args, "anchor_manifest", None) is not None:
            index_cmd.extend(["--anchor-manifest", str(args.anchor_manifest.expanduser().resolve())])
        pipeline.run_stage(index_cmd, f"Build {release_tag} V3 512-D FP16 gallery")

        pipeline.copy_verified(index_dir / "master_index_v3.bin", release_dir / "master_index_v3.bin")
        pipeline.copy_verified(index_dir / "master_index_v3_ids.txt", release_dir / "master_index_v3_ids.txt")
        release_ids = release_verifier.load_ids(release_dir / "master_index_v3_ids.txt")

        db_cmd = [
            sys.executable,
            str(SCRIPT_DIR / "build_cards_db_v3.py"),
            "--cache-dir",
            str(data_root / "_cache"),
            "--output",
            str(release_dir / "cards.db"),
            "--pack-id",
            pack_id,
            "--format-gen",
            str(format_gen),
            "--content-version",
            str(args.content_version),
            "--pricing-mode",
            "strip",
            "--data-root",
            str(data_root),
            "--source-index-bin",
            str(release_dir / "master_index_v3.bin"),
            "--source-index-ids",
            str(release_dir / "master_index_v3_ids.txt"),
        ]
        if genesis:
            db_cmd.append("--genesis")
        else:
            assert baseline is not None
            db_cmd.extend(["--previous-db", str(baseline["cards.db"])])
        if getattr(args, "artwork_feature_cache", None) is not None:
            db_cmd.extend(["--artwork-feature-cache", str(args.artwork_feature_cache.expanduser().resolve())])
        if getattr(args, "write_artwork_feature_cache", None) is not None:
            db_cmd.extend(["--write-artwork-feature-cache", str(args.write_artwork_feature_cache.expanduser().resolve())])
        for sc in args.set_code:
            norm_sc = pull_mtg_scryfall.validate_set_code(sc)
            db_cmd.extend(["--require-set", norm_sc, "--metadata-update-set", norm_sc])
        pipeline.run_stage(db_cmd, f"Build {release_tag} cards.db (price-stripped format_gen={format_gen})")

        quarantined_ids = pipeline.quarantine_unscannable_new_cards(
            release_dir / "cards.db",
            baseline_snapshot,
            release_ids,
            catalog_only_sets=catalog_only_sets,
        )
        if quarantined_ids:
            print(f"Quarantined {len(quarantined_ids)} unscannable new cards: {quarantined_ids[:10]}")
        pipeline.stamp_index_metadata(
            release_dir / "cards.db",
            index_dir / "master_index_v3_build.json",
        )

        verify_cmd = [
            sys.executable,
            str(SCRIPT_DIR / "verify_content_release.py"),
            "--release-dir",
            str(release_dir),
            "--index-manifest",
            str(index_dir / "master_index_v3_build.json"),
            "--pack-id",
            pack_id,
            "--format-gen",
            str(format_gen),
            "--content-version",
            str(args.content_version),
            "--pricing-mode",
            "strip",
        ]
        if genesis:
            verify_cmd.append("--genesis-release")
        else:
            assert args.baseline_dir is not None
            verify_cmd.extend(["--baseline-dir", str(args.baseline_dir.expanduser().resolve())])
            if args.index_mode == "rebuild":
                verify_cmd.append("--allow-reembedded-prefix")
        for sc in args.set_code:
            norm_sc = pull_mtg_scryfall.validate_set_code(sc)
            verify_cmd.extend(["--require-set", norm_sc, "--metadata-update-set", norm_sc])
        for sc in catalog_only_sets:
            verify_cmd.extend(["--catalog-only-set", sc])
        pipeline.run_stage(verify_cmd, f"Verify {release_tag} cross-artifact contract")

        if getattr(args, "unsigned_stage", False):
            signature_manifest: dict[str, Any] = {"signed": False, "unsigned_stage": True}
        else:
            signature_manifest = pipeline.sign_release_directory(
                release_dir,
                args.content_version,
                release_ids,
                pack_id=pack_id,
                format_gen=format_gen,
            )

            signed_verify_cmd = [*verify_cmd, "--require-signature"]
            pipeline.run_stage(signed_verify_cmd, f"Verify {release_tag} #miror-sig-v2 signature")

        verified_db = release_verifier.read_db(release_dir / "cards.db", "verified mtg cards.db")
        manifest: dict[str, Any] = {
            "artifact_kind": "miror_ota_content_build",
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tag": release_tag,
            "pack_id": pack_id,
            "format_gen": format_gen,
            "content_version": args.content_version,
            "genesis_release": genesis,
            "pricing_mode": "strip",
            "catalog_only_sets": catalog_only_sets,
            "catalog_only_card_ids": json.loads(verified_db.content_meta.get("catalog_only_card_ids", "[]")),
            "quarantined_new_card_ids": list(quarantined_ids),
            "source": {
                "data_root": str(data_root),
                "bulk_jsonl": str(args.bulk_jsonl.expanduser().resolve()),
            },
            "release": {
                "directory": "release",
                "files": list(pipeline.OTA_FILES),
                "sha256": {
                    name: pipeline.sha256_file(release_dir / name)
                    for name in pipeline.OTA_FILES
                },
                "ota_sizes": {
                    name: {
                        "raw_bytes": (release_dir / name).stat().st_size,
                        "gzip9_bytes": release_verifier.gzip9_file_size(release_dir / name),
                    }
                    for name in pipeline.OTA_FILES
                },
                "signature": signature_manifest,
            },
            "index_build_manifest": "index-build/master_index_v3_build.json",
        }
        pipeline.write_manifest(temporary / "content_build_manifest.json", manifest)
        os.replace(temporary, final_dir)
        temporary = None
        return final_dir
    finally:
        if temporary is not None and temporary.exists():
            shutil.rmtree(temporary)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build, verify, and #miror-sig-v2-sign a staged Miror MTG content pack.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--pack-id", default="mtg")
    parser.add_argument("--format-gen", type=int, default=1)
    parser.add_argument("--content-version", type=int, default=1)
    parser.add_argument("--baseline-dir", type=Path, default=None, help="omit for v1 genesis release")
    parser.add_argument("--data-root", type=Path, default=pull_mtg_scryfall.DEFAULT_MTG_DATA_ROOT)
    parser.add_argument("--bulk-jsonl", type=Path, default=pull_mtg_scryfall.DEFAULT_BULK_JSONL)
    parser.add_argument("--sets-cache", type=Path, default=pull_mtg_scryfall.DEFAULT_SETS_CACHE)
    parser.add_argument("--output-root", type=Path, default=pipeline.DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--set-code", action="append", default=[], help="optional set code filter")
    parser.add_argument(
        "--catalog-only-set",
        action="append",
        default=[],
        help="approve sets containing upstream missing-image rows (e.g. astx, amh2)",
    )
    parser.add_argument("--index-mode", choices=("append", "rebuild"), default="append")
    parser.add_argument("--model", type=Path, default=None)
    parser.add_argument("--export-report", type=Path, default=None)
    parser.add_argument("--append-headless", action="store_true")
    parser.add_argument("--anchor-manifest", type=Path, default=None)
    parser.add_argument("--artwork-feature-cache", type=Path, default=None)
    parser.add_argument("--write-artwork-feature-cache", type=Path, default=None)
    parser.add_argument("--unsigned-stage", action="store_true", help="stage and verify without signing")
    parser.add_argument("--pull-workers", type=int, default=40)
    parser.add_argument("--index-workers", type=int, default=12)
    parser.add_argument("--index-threads", type=int, default=4)
    parser.add_argument("--anchor-count", type=int, default=16)
    parser.add_argument("--progress-every", type=int, default=5000)
    parser.add_argument("--skip-pull", action="store_true")
    parser.add_argument("--offline", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        output = build_mtg_release(args)
    except (
        pipeline.PipelineError,
        release_verifier.VerificationError,
        pull_mtg_scryfall.MtgPullError,
        OSError,
        ValueError,
    ) as exc:
        print(f"MTG PIPELINE BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(f"\nVerified signed MTG release: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
