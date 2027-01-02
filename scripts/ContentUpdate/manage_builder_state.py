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
import urllib.error
import urllib.request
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
        if (
            isinstance(anchor_info.get("idsSha256"), str)
            and anchor_info["idsSha256"]
            and isinstance(am_doc.get("idsSha256"), str)
            and am_doc["idsSha256"]
            and am_doc["idsSha256"] != anchor_info["idsSha256"]
        ):
            raise BuilderStateError(f"Inconsistent anchor idsSha256: {am_path}")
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


def _receipt_core(doc):
    return {k: v for k, v in doc.items() if k != "createdAt"}


def write_promotion_receipt(
    *,
    storage_dir: Path,
    game: str,
    baseline_version: int,
    version: int,
    candidate_sha256: str,
    candidate_bundle_key: str,
    manifest_path: Path,
    reuse_receipt_from: Path | None = None,
) -> dict[str, Any]:
    """Write a digest-bound promotion receipt into ``<storage_dir>/<game>/promotion_receipt.json``."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pack_entry = (manifest.get("packs") or {}).get(game)
    if not isinstance(pack_entry, Mapping):
        raise BuilderStateError(f"Manifest missing pack entry for {game}: {manifest_path}")
    if int(pack_entry.get("version") or 0) != version:
        raise BuilderStateError(
            f"Manifest {game} version {pack_entry.get('version')} does not match receipt version {version}"
        )
    pack_files: dict[str, dict[str, Any]] = {}
    for item in pack_entry.get("files") or ():
        if not isinstance(item, Mapping) or not item.get("name"):
            continue
        sha = str(item.get("rawSha256") or item.get("sha256") or "").strip().lower()
        size = int(item.get("rawBytes") or item.get("bytes") or 0)
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or size <= 0:
            raise BuilderStateError(
                f"Invalid digest/size in manifest for {game}/{item.get('name')}: sha={sha!r} size={size}"
            )
        pack_files[str(item["name"])] = {
            "sha256": sha,
            "bytes": size,
        }
    if not pack_files:
        raise BuilderStateError(f"Manifest {game} entry has no pack files: {manifest_path}")
    receipt = {
        "schemaVersion": 1,
        "game": game,
        "baselineVersion": int(baseline_version),
        "version": int(version),
        "candidateSha256": str(candidate_sha256).lower(),
        "candidateBundleKey": str(candidate_bundle_key),
        "packFiles": pack_files,
        "createdAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    game_dir = storage_dir.resolve() / game
    game_dir.mkdir(parents=True, exist_ok=True)
    if reuse_receipt_from and reuse_receipt_from.is_file():
        prior = json.loads(reuse_receipt_from.read_bytes())
        created = prior.get("createdAt")
        if isinstance(created, str) and created.strip() and _receipt_core(prior) == _receipt_core(receipt):
            receipt["createdAt"] = created
    atomic_write_json(game_dir / "promotion_receipt.json", receipt)
    return receipt


def select_live_manifest(
    urls: Sequence[str],
    output_path: Path,
    *,
    status_json: Path | None = None,
    timeout: int = 30,
    require_all: bool = False,
) -> dict[str, Any]:
    """Fetch all reachable ``packs-manifest.json`` origins and select the highest version per game.

    Prevents an interrupted publication (GitHub ``web-prices`` updated while R2 CDN still lags)
    from making ``reconcile`` or ``guard-pending`` believe the older version is still live.
    """
    loaded: list[tuple[str, dict[str, Any]]] = []
    errors: dict[str, str] = {}
    for url in urls:
        clean = str(url or "").strip()
        if not clean:
            continue
        try:
            req = urllib.request.Request(
                clean,
                headers={"User-Agent": "MirorBuilderState/1.0", "Cache-Control": "no-cache"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
            if not isinstance(doc, Mapping) or int(doc.get("schemaVersion") or 0) != 1 or not isinstance(doc.get("packs"), Mapping):
                raise ValueError("invalid packs-manifest.json envelope")
            loaded.append((clean, dict(doc)))
        except Exception as exc:  # noqa: BLE001
            errors[clean] = f"{type(exc).__name__}: {exc}"
    if not loaded or (require_all and (errors or len({url for url, _ in loaded}) < 2)):
        raise BuilderStateError(f"Required packs-manifest.json origins unavailable: {errors}")

    merged = json.loads(json.dumps(loaded[0][1]))
    merged_packs: dict[str, Any] = dict(merged.get("packs") or {})
    selected_from: dict[str, str] = {
        g: loaded[0][0] for g in merged_packs if isinstance(merged_packs.get(g), Mapping)
    }
    for origin_url, doc in loaded[1:]:
        for game, entry in (doc.get("packs") or {}).items():
            if not isinstance(entry, Mapping):
                continue
            cur = merged_packs.get(game)
            cur_ver = int(cur.get("version") or 0) if isinstance(cur, Mapping) else -1
            cand_ver = int(entry.get("version") or 0)
            if cand_ver == cur_ver and cur.get("files") != entry.get("files"):
                raise BuilderStateError(f"Conflicting immutable {game}-v{cand_ver} manifest files")
            if cand_ver > cur_ver:
                merged_packs[game] = dict(entry)
                selected_from[game] = origin_url
    merged["packs"] = merged_packs

    origins_behind: dict[str, list[str]] = {}
    for game, best_entry in merged_packs.items():
        if not isinstance(best_entry, Mapping):
            continue
        best_ver = int(best_entry.get("version") or 0)
        behind: list[str] = []
        for origin_url, doc in loaded:
            e = (doc.get("packs") or {}).get(game)
            e_ver = int(e.get("version") or 0) if isinstance(e, Mapping) else 0
            if e_ver < best_ver:
                behind.append(origin_url)
        for failed_url in errors:
            if failed_url not in behind:
                behind.append(failed_url)
        if behind:
            origins_behind[game] = behind

    atomic_write_json(output_path, merged)
    status = {
        "selectedFrom": selected_from,
        "versions": {g: int(e.get("version") or 0) for g, e in merged_packs.items() if isinstance(e, Mapping)},
        "originsBehind": origins_behind,
        "errors": errors,
    }
    if status_json is not None:
        atomic_write_json(status_json, status)
    return status


def repair_primary_manifest(urls: Sequence[str], output: Path, bucket: str) -> None:
    """Finish the last public PUT before private reconciliation, with CDN-only credentials."""
    import ci_candidate

    if len(urls) != 2 or not all(urls):
        raise BuilderStateError("Expected primary and fallback manifest URLs")
    primary, fallback = urls
    primary = primary.strip()
    fallback = fallback.strip()
    key = "packs/packs-manifest.json"
    aws = ["aws", "s3api", "--endpoint-url", os.environ["R2_ENDPOINT_URL"], "--bucket", bucket]

    def api(operation, object_key, *args):
        result = subprocess.run([*aws[:2], operation, *aws[2:], "--key", object_key, *args],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        current = root / "current.json"
        etag = api("get-object", key, str(current))["ETag"]
        # Check the object itself as well as both public endpoints. A cached CDN
        # response must never let us overwrite a newer object or lose a sibling.
        status = select_live_manifest([fallback, primary, current.as_uri()], output, require_all=True)
        if status["errors"]:
            raise BuilderStateError("Both public origins must be reachable")
        behind = status["originsBehind"]
        if any(fallback in lag for lag in behind.values()):
            raise BuilderStateError("GitHub manifest behind primary; refusing promotion")
        changed = [game for game, lag in behind.items() if current.as_uri() in lag]
        if not changed:
            return
        # Restore the exact published bytes, including generation metadata. Abort on a race.
        proposed = json.loads(output.read_bytes())
        with urllib.request.urlopen(urllib.request.Request(fallback, headers={"User-Agent": "MirorBuilderState/1.0"}),
                                    timeout=30) as response:
            published = response.read()
        if json.loads(published) != proposed:
            raise BuilderStateError("GitHub manifest changed during recovery")
        atomic_write_bytes(output, published)
        for game in changed:
            entry = proposed["packs"][game]
            if game not in ("pokemon", "mtg") or entry["tag"] != f"{game}-v{entry['version']}":
                raise BuilderStateError("Unexpected pack identity during repair")
            for f in entry["files"]:
                obj = "packs/" + entry["tag"] + "/" + f["transferName"]
                if f["primaryUrl"] != primary.removesuffix(key) + obj:
                    raise BuilderStateError("Unexpected primary asset URL")
                meta = api("head-object", obj)
                if (meta["ContentLength"] != f["transferBytes"]
                        or meta["Metadata"]["sha256"] != f["transferSha256"]):
                    raise BuilderStateError(f"Invalid primary asset {obj}")
            ci_candidate.baseline(output, root / game, game, entry["version"])
        api("put-object", key, "--body", str(output), "--if-match", etag,
            "--content-type", "application/json", "--cache-control", "public, max-age=60, must-revalidate",
            "--metadata", "sha256=" + sha256_file(output))
        verified = root / "verified.json"
        api("get-object", key, str(verified))
        if verified.read_bytes() != output.read_bytes():
            raise BuilderStateError("R2 manifest readback mismatch; retaining pending state")


def _pending_payload(pending: Path, receipt: Mapping[str, Any]) -> Path:
    digest = str(receipt.get("candidateSha256") or "")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise BuilderStateError("Invalid pending candidate digest")
    # Older receipts stored the payload directly under pending-vN.
    key = str(receipt.get("candidateBundleKey") or "")
    return pending / digest if key.endswith(f"/{digest}/candidate-bundle.tar.gz") else pending


def guard_pending_state(
    *,
    storage_dir: Path,
    game: str,
    version: int,
    candidate_sha256: str,
    live_manifest_path: Path | None = None,
    github_repo: str | None = None,
    github_token: str | None = None,
) -> dict[str, Any]:
    """Refuse to overwrite ``pending-v<version>`` with a conflicting candidate once published or receipted."""
    expected_sha = str(candidate_sha256).strip().lower()
    game_dir = storage_dir.resolve() / game
    if len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha):
        raise BuilderStateError("Invalid candidate digest")
    receipt_path = game_dir / f"pending-v{version}" / "promotion_receipt.json"
    resume = False
    if receipt_path.is_file():
        existing = json.loads(receipt_path.read_text(encoding="utf-8"))
        existing_sha = str(existing.get("candidateSha256") or "").strip().lower()
        bundle = _pending_payload(receipt_path.parent, existing) / "candidate-bundle.tar.gz"
        # A missing/corrupt bundle can be superseded only after a privileged, dual-origin
        # and release-tag check. Each payload and its own receipt stay under its digest.
        unusable = not bundle.is_file() or sha256_file(bundle) != existing_sha
        resume = (
            existing_sha == expected_sha and not unusable and live_manifest_path is not None
            and existing.get("game") == game and existing.get("version") == version
            and existing.get("baselineVersion") == version - 1 and bool(existing.get("packFiles"))
            and _receipt_core(json.loads((bundle.parent / "promotion_receipt.json").read_bytes())) == _receipt_core(existing)
        )
        if existing_sha != expected_sha and not (unusable and github_repo and live_manifest_path):
            raise BuilderStateError(
                f"Refusing to overwrite pending-v{version} for {game}: "
                f"existing receipt candidateSha256={existing_sha} != {expected_sha}"
            )
    if live_manifest_path is not None:
        live_manifest = json.loads(live_manifest_path.read_text(encoding="utf-8"))
        live_entry = (live_manifest.get("packs") or {}).get(game)
        if not isinstance(live_entry, Mapping) or int(live_entry.get("version") or 0) != version - 1:
            raise BuilderStateError(f"Refusing to stage {game}-v{version}: public baseline mismatch")
        latest = json.loads((game_dir / "latest.json").read_bytes())
        if int(latest.get("version") or 0) != version - 1:
            raise BuilderStateError(
                f"Refusing to stage pending-v{version} for {game}: builder baseline mismatch"
            )
    if github_repo:
        tag = f"{game}-v{version}"
        url = f"https://api.github.com/repos/{github_repo.strip('/')}/releases/tags/{tag}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "MirorBuilderState/1.0"}
        if github_token:
            headers["Authorization"] = f"Bearer {github_token}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                # The publisher separately checks every existing asset and never clobbers it.
                if resp.status != 200 or not resume:
                    raise BuilderStateError(
                        f"Refusing to overwrite pending-v{version} for {game}: GitHub release {tag} already exists"
                    )
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise BuilderStateError(f"Could not verify GitHub release absence for {tag}: HTTP {exc.code}") from exc
    return {"ok": True, "game": game, "version": version, "candidateSha256": expected_sha}


def reconcile_pending_state(
    *,
    storage_dir: Path,
    game: str,
    live_manifest_path: Path,
    r2_bucket: str | None = None,
    pending_candidate_out: Path | None = None,
    verify_live_signature: bool = True,
    r2_write: bool = True,
) -> dict[str, Any]:
    """Reconcile an interrupted promotion between private builder state and live public manifest.

    If live public manifest is already at ``local_ver + 1`` AND ``pending-v{local_ver + 1}`` exists
    with a digest-bound ``promotion_receipt.json`` matching the live signed pack files, promotes
    ``pending-v{live_ver}`` into ``<storage_dir>/<game>/`` (and R2 when writable).

    If live public manifest is still at ``local_ver`` and ``pending-v{local_ver + 1}/promotion_receipt.json``
    exists, emits the receipt to ``pending_candidate_out`` so Job 1 can reuse the exact candidate
    bundle instead of rebuilding volatile timestamps.
    """
    game_dir = storage_dir.resolve() / game
    latest_path = game_dir / "latest.json"
    if not latest_path.is_file():
        return {"action": "skip", "reason": "no_local_latest", "game": game}
    local_latest = json.loads(latest_path.read_text(encoding="utf-8"))
    local_ver = int(local_latest.get("version") or 0)
    if not live_manifest_path.is_file():
        return {"action": "skip", "reason": "no_live_manifest", "game": game, "localVersion": local_ver}
    live_manifest = json.loads(live_manifest_path.read_text(encoding="utf-8"))
    live_entry = (live_manifest.get("packs") or {}).get(game)
    if not isinstance(live_entry, Mapping):
        return {"action": "skip", "reason": "game_absent_in_live_manifest", "game": game, "localVersion": local_ver}
    live_ver = int(live_entry.get("version") or 0)
    pending_ver = local_ver + 1
    pending_dir = game_dir / f"pending-v{pending_ver}"
    receipt_path = pending_dir / "promotion_receipt.json"

    if live_ver == local_ver:
        if receipt_path.is_file() and pending_candidate_out is not None:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            if (
                receipt.get("game") == game
                and int(receipt.get("baselineVersion") or 0) == local_ver
                and int(receipt.get("version") or 0) == pending_ver
                and receipt.get("candidateSha256")
                and receipt.get("candidateBundleKey")
            ):
                payload = _pending_payload(pending_dir, receipt)
                atomic_write_json(pending_candidate_out, {**receipt, "localBundle": str(payload / "candidate-bundle.tar.gz")})
                return {
                    "action": "reuse_candidate",
                    "game": game,
                    "localVersion": local_ver,
                    "pendingVersion": pending_ver,
                    "candidateSha256": receipt["candidateSha256"],
                    "candidateBundleKey": receipt["candidateBundleKey"],
                }
        return {"action": "noop", "game": game, "localVersion": local_ver, "liveVersion": live_ver}

    if live_ver != pending_ver:
        return {
            "action": "divergent",
            "game": game,
            "localVersion": local_ver,
            "liveVersion": live_ver,
        }
    if not receipt_path.is_file():
        return {
            "action": "missing_pending_receipt",
            "game": game,
            "localVersion": local_ver,
            "liveVersion": live_ver,
        }

    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if (
        receipt.get("game") != game
        or int(receipt.get("baselineVersion") or 0) != local_ver
        or int(receipt.get("version") or 0) != live_ver
    ):
        raise BuilderStateError(f"Pending promotion receipt mismatch for {game}-v{live_ver}")

    payload_dir = _pending_payload(pending_dir, receipt)
    if payload_dir != pending_dir and _receipt_core(json.loads((payload_dir / "promotion_receipt.json").read_bytes())) != _receipt_core(receipt):
        raise BuilderStateError("Pending pointer does not match digest-bound receipt")
    if int(json.loads((payload_dir / "latest.json").read_bytes()).get("version") or 0) != live_ver:
        raise BuilderStateError("Pending builder version mismatch")
    live_files: dict[str, dict[str, Any]] = {}
    for f in live_entry.get("files") or ():
        if not isinstance(f, Mapping) or not f.get("name"):
            continue
        sha = str(f.get("rawSha256") or f.get("sha256") or "").strip().lower()
        size = int(f.get("rawBytes") or f.get("bytes") or 0)
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or size <= 0:
            raise BuilderStateError(
                f"Invalid digest/size in live manifest for {game}/{f.get('name')}: sha={sha!r} size={size}"
            )
        live_files[str(f["name"])] = {"sha256": sha, "bytes": size}
    expected_files = receipt.get("packFiles") or {}
    if not expected_files or live_files != expected_files:
        raise BuilderStateError(
            f"Live manifest pack files for {game}-v{live_ver} do not match pending promotion receipt"
        )

    # Verify the pending state directory is complete and self-consistent.
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        shutil.copytree(payload_dir, tmp_root / game)
        verify_local_state(tmp_root, game, require_anchors=True)
        if verify_live_signature:
            import ci_candidate

            ci_candidate.baseline(live_manifest_path, tmp_root / "live_pack", game, live_ver)

    # Promote files locally (latest.json last, excluding promotion_receipt.json).
    pending_files = [
        p for p in sorted(payload_dir.rglob("*"), key=lambda p: (p.name == "latest.json", p))
        if p.is_file() and p.name not in {"promotion_receipt.json", "candidate-bundle.tar.gz"}
        and len(p.relative_to(payload_dir).parts[0]) != 64
    ]
    for src in pending_files:
        rel = src.relative_to(payload_dir)
        dest = game_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    shutil.rmtree(pending_dir, ignore_errors=True)
    verify_local_state(storage_dir, game, require_anchors=True)

    r2_promoted = False
    if r2_bucket and r2_write:
        env = dict(os.environ)
        env.setdefault("AWS_DEFAULT_REGION", "auto")
        env.setdefault("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
        endpoint = env.get("R2_ENDPOINT_URL")
        if not (endpoint and env.get("AWS_ACCESS_KEY_ID") and env.get("AWS_SECRET_ACCESS_KEY")):
            raise BuilderStateError("Missing dedicated builder state credentials or endpoint")
        else:
            base_prefix = f"s3://{r2_bucket.strip('/')}/builder-state/{game}"
            for src in pending_files:
                rel = src.relative_to(payload_dir).as_posix()
                p = game_dir / rel
                subprocess.run(
                    ["aws", "s3", "cp", str(p), f"{base_prefix}/{rel}", "--endpoint-url", endpoint],
                    check=True,
                    env=env,
                )
            subprocess.run(
                ["aws", "s3", "rm", f"{base_prefix}/pending-v{live_ver}/", "--recursive", "--endpoint-url", endpoint],
                check=True,
                env=env,
            )
            r2_promoted = True

    print(f"Reconciled builder state for {game} from v{local_ver} to already-published v{live_ver}", file=sys.stderr)
    return {
        "action": "reconciled",
        "game": game,
        "fromVersion": local_ver,
        "toVersion": live_ver,
        "r2Promoted": r2_promoted,
        "candidateSha256": receipt["candidateSha256"],
    }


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

    p_rec_w = sub.add_parser("write-receipt", help="Write digest-bound promotion_receipt.json for pre-publish staging")
    p_rec_w.add_argument("--storage-dir", type=Path, required=True)
    p_rec_w.add_argument("--game", required=True)
    p_rec_w.add_argument("--baseline-version", type=int, required=True)
    p_rec_w.add_argument("--version", type=int, required=True)
    p_rec_w.add_argument("--candidate-sha256", required=True)
    p_rec_w.add_argument("--candidate-bundle-key", required=True)
    p_rec_w.add_argument("--reuse-receipt-from", type=Path)
    p_rec_w.add_argument("--manifest", type=Path, required=True)

    p_reconcile = sub.add_parser("reconcile", help="Reconcile pending-v<N+1> state against live packs-manifest.json")
    p_reconcile.add_argument("--storage-dir", type=Path, required=True)
    p_reconcile.add_argument("--game", required=True)
    p_reconcile.add_argument("--live-manifest", type=Path, required=True)
    p_reconcile.add_argument("--r2-bucket", default=None)
    p_reconcile.add_argument("--pending-candidate-out", type=Path, default=None)
    p_reconcile.add_argument("--result-json", type=Path, default=None)
    p_reconcile.add_argument("--skip-live-signature", action="store_true")
    p_reconcile.add_argument("--local-only", action="store_true")

    p_sel = sub.add_parser("select-live-manifest", help="Merge reachable packs-manifest.json origins by highest version")
    p_sel.add_argument("--url", action="append", required=True, dest="urls")
    p_sel.add_argument("--output", type=Path, required=True)
    p_sel.add_argument("--status-json", type=Path, default=None)
    p_sel.add_argument("--require-all", action="store_true")
    p_sel.add_argument("--repair-r2", metavar="CDN_BUCKET")

    p_guard = sub.add_parser("guard-pending", help="Refuse overwriting pending-vN bound to a different/published candidate")
    p_guard.add_argument("--storage-dir", type=Path, required=True)
    p_guard.add_argument("--game", required=True)
    p_guard.add_argument("--version", type=int, required=True)
    p_guard.add_argument("--candidate-sha256", required=True)
    p_guard.add_argument("--live-manifest", type=Path, default=None)
    p_guard.add_argument("--github-repo", default=None)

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
        if args.command == "write-receipt":
            res = write_promotion_receipt(
                reuse_receipt_from=args.reuse_receipt_from,
                storage_dir=args.storage_dir,
                game=args.game,
                baseline_version=args.baseline_version,
                version=args.version,
                candidate_sha256=args.candidate_sha256,
                candidate_bundle_key=args.candidate_bundle_key,
                manifest_path=args.manifest,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "reconcile":
            res = reconcile_pending_state(
                storage_dir=args.storage_dir,
                game=args.game,
                live_manifest_path=args.live_manifest,
                r2_bucket=args.r2_bucket,
                pending_candidate_out=args.pending_candidate_out,
                verify_live_signature=not args.skip_live_signature,
                r2_write=not args.local_only,
            )
            if args.result_json is not None:
                atomic_write_json(args.result_json, res)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "select-live-manifest":
            if args.repair_r2:
                if not args.require_all:
                    raise BuilderStateError("Repair requires --require-all")
                repair_primary_manifest(args.urls, args.output, args.repair_r2)
                return 0
            res = select_live_manifest(args.urls, args.output, status_json=args.status_json, require_all=args.require_all)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "guard-pending":
            res = guard_pending_state(
                storage_dir=args.storage_dir,
                game=args.game,
                version=args.version,
                candidate_sha256=args.candidate_sha256,
                live_manifest_path=args.live_manifest,
                github_repo=args.github_repo,
                github_token=os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        raise BuilderStateError(f"Unknown command: {args.command}")
    except (BuilderStateError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"STATE ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
