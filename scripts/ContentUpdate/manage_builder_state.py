#!/usr/bin/env python3
"""Bootstrap and update ``miror-builder-private`` CI state bundles.

Supports both offline local storage (``--storage-dir <local_path>``) and future
R2/S3 CLI usage (``--r2-bucket <bucket>``). Never touches the network during
tests or ``--dry-run``.

Each versioned game state bundle stores:
  - ``<game>/anchor_manifest.json`` + ``<game>/anchors/<files>`` (fixed 32-row
    regression anchor set sampled deterministically from ``master_index_v3_ids.txt``).
  - ``<game>/catalog-state-v<N>.tar.zst`` (or ``.tar.gz`` fallback if ``zstandard``
    is not installed) containing:
      * ``_cache/*.json``
      * ``pack_identity_registry.json``
      * ``pokemon_verified_artwork_seeds.tsv``
      * ``pending_backlog.json``
  - ``<game>/artwork-feats-v<N>.npz`` (lossless feature cache for fast
    ``reprint_groups.py --artwork-feature-cache`` rebuilds).
  - ``<game>/latest.json`` (conditionally updated using expected baseline version/sha256
    for optimistic concurrency).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

ANCHOR_COUNT = 32
SCHEMA_VERSION = 1

try:
    import zstandard as _zstd  # type: ignore
except ImportError:
    _zstd = None


class BuilderStateError(RuntimeError):
    """Fail-closed builder state management error."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_bytes(path, text.encode("utf-8"))


def _tar_extension() -> str:
    return ".tar.zst" if _zstd is not None else ".tar.gz"


def create_catalog_archive(
    archive_path: Path,
    *,
    cache_dir: Path | None = None,
    registry_path: Path | None = None,
    artwork_seeds_path: Path | None = None,
    pending_backlog_path: Path | None = None,
) -> dict[str, Any]:
    """Pack catalog state files into a deterministic .tar.zst (or .tar.gz fallback) archive."""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    members: list[tuple[str, Path]] = []

    if cache_dir is not None and cache_dir.is_dir():
        for json_file in sorted(cache_dir.glob("*.json")):
            if json_file.is_file():
                members.append((f"_cache/{json_file.name}", json_file))
    if registry_path is not None and registry_path.is_file():
        members.append(("pack_identity_registry.json", registry_path))
    if artwork_seeds_path is not None and artwork_seeds_path.is_file():
        members.append(("pokemon_verified_artwork_seeds.tsv", artwork_seeds_path))
    if pending_backlog_path is not None and pending_backlog_path.is_file():
        members.append(("pending_backlog.json", pending_backlog_path))

    if not members:
        raise BuilderStateError("Refusing to create empty catalog-state archive")

    raw_tar_buf = io.BytesIO()
    with tarfile.open(fileobj=raw_tar_buf, mode="w") as tf:
        for arcname, src in members:
            data = src.read_bytes()
            info = tarfile.TarInfo(name=arcname)
            info.size = len(data)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    raw_tar = raw_tar_buf.getvalue()

    if archive_path.name.endswith(".tar.zst") and _zstd is not None:
        compressor = _zstd.ZstdCompressor(level=3)
        payload = compressor.compress(raw_tar)
        compression = "zstd"
    else:
        import gzip
        payload = gzip.compress(raw_tar, mtime=0)
        compression = "gzip"

    atomic_write_bytes(archive_path, payload)
    return {
        "file": archive_path.name,
        "compression": compression,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "sizeBytes": len(payload),
        "memberCount": len(members),
    }


def extract_catalog_archive(archive_path: Path, dest_dir: Path) -> list[str]:
    """Safely extract a catalog-state archive (blocks path traversal)."""
    if not archive_path.is_file():
        raise BuilderStateError(f"Catalog archive not found: {archive_path}")
    raw = archive_path.read_bytes()
    if archive_path.name.endswith(".tar.zst"):
        if _zstd is None:
            raise BuilderStateError("zstandard package is required to extract .tar.zst archives")
        tar_bytes = _zstd.ZstdDecompressor().decompress(raw)
    else:
        import gzip
        tar_bytes = gzip.decompress(raw)

    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            target = (dest_root / member.name).resolve()
            if dest_root not in target.parents and target != dest_root:
                raise BuilderStateError(f"Refusing path traversal entry in archive: {member.name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            fobj = tf.extractfile(member)
            if fobj is not None:
                atomic_write_bytes(target, fobj.read())
                extracted.append(member.name)
    return sorted(extracted)


def build_anchor_manifest(
    *,
    game: str,
    pack_dir: Path,
    output_dir: Path,
    images_root: Path | None = None,
    anchor_count: int = ANCHOR_COUNT,
    reuse_anchors_from: Path | None = None,
) -> dict[str, Any]:
    """Build a deterministic fixed-size (default 32-row) anchor manifest from a pack release."""
    ids_candidates = [
        pack_dir / "release" / "master_index_v3_ids.txt",
        pack_dir / "master_index_v3_ids.txt",
        pack_dir / "index-build" / "master_index_v3_ids.txt",
    ]
    ids_path = next((p for p in ids_candidates if p.is_file()), None)
    if ids_path is None:
        raise BuilderStateError(f"Could not find master_index_v3_ids.txt under {pack_dir}")

    raw_text = ids_path.read_text(encoding="utf-8")
    # Strip `#miror-sig-v1` / `#miror-sig-v2` signature trailer canonically before counting rows.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import content_signature  # noqa: E402

        body_bytes, _sig = content_signature.split_signature(raw_text.encode("utf-8"))
        body_text = body_bytes.decode("utf-8")
    except Exception:
        body_text = raw_text
    all_ids = [line.strip() for line in body_text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not all_ids:
        raise BuilderStateError(f"master_index_v3_ids.txt is empty: {ids_path}")

    anchors_dir = output_dir / "anchors"
    anchors_dir.mkdir(parents=True, exist_ok=True)

    # Reuse prior verified anchors when all rows still match the new gallery and SHA-256 checksums.
    if reuse_anchors_from is not None:
        prior_manifest_path = reuse_anchors_from / "anchor_manifest.json"
        if prior_manifest_path.is_file():
            prior_doc = json.loads(prior_manifest_path.read_text(encoding="utf-8"))
            prior_rows = prior_doc.get("anchors") if isinstance(prior_doc, Mapping) else None
            if isinstance(prior_rows, list) and prior_rows:
                reusable: list[tuple[dict[str, Any], Path | None]] = []
                all_valid = True
                for entry in prior_rows:
                    if not isinstance(entry, Mapping):
                        all_valid = False
                        break
                    ridx = entry.get("row_index")
                    gid = entry.get("gallery_id")
                    img_file = entry.get("image_file")
                    img_sha = entry.get("image_sha256")
                    if not isinstance(ridx, int) or ridx < 0 or ridx >= len(all_ids):
                        all_valid = False
                        break
                    if not isinstance(gid, str) or all_ids[ridx] != gid:
                        all_valid = False
                        break
                    if not isinstance(img_file, str) or not img_file.strip() or not isinstance(img_sha, str):
                        all_valid = False
                        break
                    src = (reuse_anchors_from / img_file).resolve()
                    reuse_root = reuse_anchors_from.resolve()
                    if reuse_root not in src.parents or not src.is_file():
                        all_valid = False
                        break
                    if sha256_file(src).lower() != img_sha.lower():
                        all_valid = False
                        break
                    reusable.append((
                        {
                            "row_index": ridx,
                            "gallery_id": gid,
                            "image_file": img_file,
                            "image_sha256": img_sha.lower(),
                        },
                        src,
                    ))
                if all_valid and reusable:
                    copied_rows: list[dict[str, Any]] = []
                    for row_entry, src in reusable:
                        assert src is not None
                        dest = (output_dir / row_entry["image_file"]).resolve()
                        out_root = output_dir.resolve()
                        if out_root not in dest.parents:
                            raise BuilderStateError(f"Unsafe anchor destination path: {row_entry['image_file']!r}")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if src != dest:
                            shutil.copy2(src, dest)
                        copied_rows.append(row_entry)
                    manifest = {
                        "schemaVersion": SCHEMA_VERSION,
                        "game": game,
                        "anchorCount": len(copied_rows),
                        "galleryTotalRows": len(all_ids),
                        "idsSha256": sha256_file(ids_path),
                        "anchors": copied_rows,
                    }
                    atomic_write_json(output_dir / "anchor_manifest.json", manifest)
                    return manifest

    n = min(anchor_count, len(all_ids))
    # Evenly spaced deterministic indices across the gallery
    if n == 1:
        indices = [0]
    else:
        indices = sorted({round(i * (len(all_ids) - 1) / (n - 1)) for i in range(n)})

    rows: list[dict[str, Any]] = []
    for idx in indices:
        gallery_id = all_ids[idx]
        image_file: str | None = None
        image_sha256: str | None = None
        if images_root is not None and images_root.is_dir():
            # On-disk MTG filenames substitute `_mtg:` with `_mtg__`
            disk_rel = gallery_id.replace("_mtg:", "_mtg__")
            src = images_root / disk_rel
            if not src.is_file():
                src = images_root / gallery_id
            if src.is_file():
                safe_name = f"row_{idx:06d}_{src.name}"
                dest = anchors_dir / safe_name
                shutil.copy2(src, dest)
                image_file = f"anchors/{safe_name}"
                image_sha256 = sha256_file(dest)
        if not image_file or not image_sha256:
            raise BuilderStateError(f"Missing anchor image for row {idx}: {gallery_id}")
        rows.append({
            "row_index": idx,
            "gallery_id": gallery_id,
            "image_file": image_file,
            "image_sha256": image_sha256,
        })

    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "game": game,
        "anchorCount": len(rows),
        "galleryTotalRows": len(all_ids),
        "idsSha256": sha256_file(ids_path),
        "anchors": rows,
    }
    atomic_write_json(output_dir / "anchor_manifest.json", manifest)
    return manifest


def write_artwork_features_cache(
    output_path: Path,
    features_npz: Path | None = None,
    *,
    card_ids: Sequence[str] = (),
    features: np.ndarray | None = None,
) -> dict[str, Any]:
    """Copy or write a lossless .npz artwork feature cache."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if features_npz is not None:
        if not features_npz.is_file():
            raise BuilderStateError(f"Artwork feature cache not found: {features_npz}")
        data = features_npz.read_bytes()
        atomic_write_bytes(output_path, data)
    elif features is not None:
        buf = io.BytesIO()
        np.savez_compressed(buf, ids=np.asarray(list(card_ids), dtype=str), features=features)
        atomic_write_bytes(output_path, buf.getvalue())
    else:
        raise BuilderStateError("Either features_npz or features array is required")
    return {
        "file": output_path.name,
        "sha256": sha256_file(output_path),
        "sizeBytes": output_path.stat().st_size,
    }


def conditional_update_latest(
    latest_path: Path,
    new_state: Mapping[str, Any],
    *,
    expected_version: int | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Update ``latest.json`` only if existing baseline matches expected version/sha256."""
    if latest_path.is_file():
        current = json.loads(latest_path.read_text(encoding="utf-8"))
        current_ver = int(current.get("version") or 0)
        if expected_version is not None and current_ver != expected_version:
            raise BuilderStateError(
                f"Optimistic concurrency mismatch for {latest_path}: "
                f"expected version {expected_version}, found {current_ver}"
            )
        if expected_sha256 is not None:
            current_sha = str(current.get("catalogArchive", {}).get("sha256") or "")
            if current_sha != expected_sha256:
                raise BuilderStateError(
                    f"Optimistic concurrency mismatch for {latest_path}: "
                    f"expected archive sha256 {expected_sha256}, found {current_sha}"
                )
    elif expected_version not in (None, 0):
        raise BuilderStateError(
            f"Expected existing latest.json at version {expected_version}, but file does not exist: {latest_path}"
        )

    final = {
        "schemaVersion": SCHEMA_VERSION,
        "updatedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        **dict(new_state),
    }
    atomic_write_json(latest_path, final)
    return final


def upload_to_r2_dry_run_or_cli(
    local_dir: Path,
    r2_bucket: str,
    prefix: str,
    *,
    dry_run: bool = True,
) -> list[str]:
    """Plan or execute S3/R2 CLI uploads (never touches network when dry_run=True)."""
    planned: list[str] = []
    env = dict(os.environ)
    env.setdefault("AWS_DEFAULT_REGION", "auto")
    env.setdefault("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
    if not env.get("AWS_ACCESS_KEY_ID") and env.get("R2_ACCESS_KEY_ID"):
        env["AWS_ACCESS_KEY_ID"] = env["R2_ACCESS_KEY_ID"]
    if not env.get("AWS_SECRET_ACCESS_KEY") and env.get("R2_SECRET_ACCESS_KEY"):
        env["AWS_SECRET_ACCESS_KEY"] = env["R2_SECRET_ACCESS_KEY"]
    for path in sorted(local_dir.rglob("*"), key=lambda p: (p.name == "latest.json", p)):
        if not path.is_file():
            continue
        rel = path.relative_to(local_dir).as_posix()
        target = f"s3://{r2_bucket.strip('/')}/{prefix.strip('/')}/{rel}"
        planned.append(target)
        if not dry_run:
            cmd = ["aws", "s3", "cp", str(path), target]
            endpoint = env.get("R2_ENDPOINT_URL")
            if endpoint:
                cmd.extend(["--endpoint-url", endpoint])
            subprocess.run(cmd, check=True, env=env)
    return planned


def bootstrap_local_state(
    *,
    storage_dir: Path,
    game: str,
    version: int,
    pack_dir: Path | None = None,
    images_root: Path | None = None,
    reuse_anchors_from: Path | None = None,
    cache_dir: Path | None = None,
    registry_path: Path | None = None,
    artwork_seeds_path: Path | None = None,
    pending_backlog_path: Path | None = None,
    artwork_feats_npz: Path | None = None,
    expected_version: int | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    game_dir = storage_dir.resolve() / game
    game_dir.mkdir(parents=True, exist_ok=True)

    state: dict[str, Any] = {
        "game": game,
        "version": version,
    }

    if pack_dir is not None:
        anchor_manifest = build_anchor_manifest(
            game=game,
            pack_dir=pack_dir,
            output_dir=game_dir,
            images_root=images_root,
            reuse_anchors_from=reuse_anchors_from,
        )
        state["anchorManifest"] = {
            "file": "anchor_manifest.json",
            "anchorCount": anchor_manifest["anchorCount"],
            "idsSha256": anchor_manifest["idsSha256"],
        }

    ext = _tar_extension()
    archive_path = game_dir / f"catalog-state-v{version}{ext}"
    state["catalogArchive"] = create_catalog_archive(
        archive_path,
        cache_dir=cache_dir,
        registry_path=registry_path,
        artwork_seeds_path=artwork_seeds_path,
        pending_backlog_path=pending_backlog_path,
    )

    if artwork_feats_npz is not None:
        feats_dest = game_dir / f"artwork-feats-v{version}.npz"
        state["artworkFeatures"] = write_artwork_features_cache(feats_dest, features_npz=artwork_feats_npz)

    return conditional_update_latest(
        game_dir / "latest.json",
        state,
        expected_version=expected_version,
        expected_sha256=expected_sha256,
    )


def verify_local_state(storage_dir: Path, game: str, *, require_anchors: bool = False) -> dict[str, Any]:
    game_dir = storage_dir.resolve() / game
    latest_path = game_dir / "latest.json"
    if not latest_path.is_file():
        raise BuilderStateError(f"Missing latest.json: {latest_path}")
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    arch_info = latest.get("catalogArchive") or {}
    arch_path = game_dir / str(arch_info.get("file") or "")
    if not arch_path.is_file():
        raise BuilderStateError(f"Missing catalog archive: {arch_path}")
    actual_sha = sha256_file(arch_path)
    if actual_sha != arch_info.get("sha256"):
        raise BuilderStateError(f"Archive SHA-256 mismatch: expected {arch_info.get('sha256')}, got {actual_sha}")
    feats_info = latest.get("artworkFeatures")
    if isinstance(feats_info, Mapping) and feats_info.get("file"):
        fp = game_dir / str(feats_info["file"])
        if not fp.is_file() or sha256_file(fp) != feats_info.get("sha256"):
            raise BuilderStateError(f"Artwork features checksum mismatch: {fp}")
    anchor_info = latest.get("anchorManifest")
    if require_anchors or "anchorManifest" in latest:
        if not isinstance(anchor_info, Mapping) or anchor_info.get("file") != "anchor_manifest.json":
            raise BuilderStateError("Missing or invalid anchor manifest reference")
        am_path = game_dir / "anchor_manifest.json"
        if not am_path.is_file():
            raise BuilderStateError(f"Missing anchor_manifest.json: {am_path}")
        am_doc = json.loads(am_path.read_text(encoding="utf-8"))
        anchors = am_doc.get("anchors") if isinstance(am_doc, Mapping) else None
        if not isinstance(anchors, list) or len(anchors) <= 0:
            raise BuilderStateError(f"anchor_manifest.json has zero anchors: {am_path}")
        if am_doc.get("anchorCount") != len(anchors) or anchor_info.get("anchorCount") != len(anchors):
            raise BuilderStateError(f"Inconsistent anchor count: {am_path}")
        total = am_doc.get("galleryTotalRows")
        seen = set()
        for entry in anchors:
            if not isinstance(entry, Mapping):
                raise BuilderStateError(f"Invalid anchor entry in {am_path}")
            row = entry.get("row_index")
            gallery_id = entry.get("gallery_id")
            if (type(row) is not int or type(total) is not int or not 0 <= row < total or row in seen
                    or not isinstance(gallery_id, str) or not gallery_id.strip()):
                raise BuilderStateError(f"Invalid anchor row in {am_path}")
            seen.add(row)
            img_file = entry.get("image_file")
            if not isinstance(img_file, str) or not img_file.strip():
                raise BuilderStateError(f"Missing anchor image for row {row}")
            img_path = (game_dir / img_file).resolve()
            if game_dir not in img_path.parents or not img_path.is_file():
                raise BuilderStateError(f"Missing anchor image under {game_dir}: {img_file!r}")
            expected = entry.get("image_sha256")
            if not isinstance(expected, str) or sha256_file(img_path) != expected.lower():
                raise BuilderStateError(f"Anchor image SHA-256 mismatch for {img_file!r}")
    return {"ok": True, "game": game, "version": latest.get("version"), "archiveSha256": actual_sha}


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Manage miror-builder-private state bundles (local or R2).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_boot = sub.add_parser("bootstrap", help="Create or update a versioned game state bundle")
    p_boot.add_argument("--storage-dir", type=Path, required=True)
    p_boot.add_argument("--game", required=True)
    p_boot.add_argument("--version", type=int, required=True)
    p_boot.add_argument("--pack-dir", type=Path, default=None)
    p_boot.add_argument("--images-root", type=Path, default=None)
    p_boot.add_argument("--reuse-anchors-from", type=Path, default=None)
    p_boot.add_argument("--cache-dir", type=Path, default=None)
    p_boot.add_argument("--registry", type=Path, default=None)
    p_boot.add_argument("--artwork-seeds", type=Path, default=None)
    p_boot.add_argument("--pending-backlog", type=Path, default=None)
    p_boot.add_argument("--artwork-feats-npz", type=Path, default=None)
    p_boot.add_argument("--expected-version", type=int, default=None)
    p_boot.add_argument("--expected-sha256", default=None)
    p_boot.add_argument("--r2-bucket", default=None)
    p_boot.add_argument("--dry-run", action="store_true")

    p_ver = sub.add_parser("verify", help="Verify checksums in a local state bundle")
    p_ver.add_argument("--storage-dir", type=Path, required=True)
    p_ver.add_argument("--game", required=True)
    p_ver.add_argument("--require-anchors", action="store_true", help="Require self-contained headless state")

    p_ext = sub.add_parser("extract", help="Extract the latest catalog-state archive to a directory")
    p_ext.add_argument("--storage-dir", type=Path, required=True)
    p_ext.add_argument("--game", required=True)
    p_ext.add_argument("--dest-dir", type=Path, required=True)

    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "bootstrap":
            res = bootstrap_local_state(
                storage_dir=args.storage_dir,
                game=args.game,
                version=args.version,
                pack_dir=args.pack_dir,
                images_root=args.images_root,
                reuse_anchors_from=args.reuse_anchors_from,
                cache_dir=args.cache_dir,
                registry_path=args.registry,
                artwork_seeds_path=args.artwork_seeds,
                pending_backlog_path=args.pending_backlog,
                artwork_feats_npz=args.artwork_feats_npz,
                expected_version=args.expected_version,
                expected_sha256=args.expected_sha256,
            )
            if args.r2_bucket:
                res["r2UploadPlan"] = upload_to_r2_dry_run_or_cli(
                    args.storage_dir / args.game,
                    args.r2_bucket,
                    f"builder-state/{args.game}",
                    dry_run=args.dry_run,
                )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "verify":
            print(json.dumps(verify_local_state(args.storage_dir, args.game, require_anchors=args.require_anchors), ensure_ascii=False, indent=2))
            return 0
        if args.command == "extract":
            game_dir = args.storage_dir.resolve() / args.game
            latest = json.loads((game_dir / "latest.json").read_text(encoding="utf-8"))
            arch_path = game_dir / str(latest["catalogArchive"]["file"])
            extracted = extract_catalog_archive(arch_path, args.dest_dir)
            print(json.dumps({"extracted": extracted, "count": len(extracted)}, ensure_ascii=False, indent=2))
            return 0
        raise BuilderStateError(f"Unknown command: {args.command}")
    except (BuilderStateError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"STATE ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
