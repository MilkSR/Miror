#!/usr/bin/env python3
"""Fail-closed builder for Miror 1.0 `packs-manifest.json` and `.gz` OTA transport files.

Inspects one or more staged `#miror-sig-v2`-signed game pack release directories
(`pokemon-v15`, `mtg-v1`, future `pokemon-jp-v1`, ...), verifies ECDSA P-256
provenance (`0140a43a` / `e37bb53f`), gallery byte parity, SQLite schema = 6,
and price-stripped `format_gen = 1` invariants, produces deterministic `gzip -9`
transport objects (`*.gz`), and writes `packs-manifest.json` with dual-origin
Cloudflare R2 primary + GitHub fallback URLs (leaving `/releases/latest`
completely untouched for `0.17.x` clients).
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import shutil
import sqlite3
import sys
import zlib
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import content_keys  # noqa: E402
import content_signature  # noqa: E402

REQUIRED_FILES = ("cards.db", "master_index_v3.bin", "master_index_v3_ids.txt")
EMBEDDING_DIM = 512
ROW_BYTES = EMBEDDING_DIM * 2
EXPECTED_SCHEMA_VERSION = 6
EXPECTED_FORMAT_GEN = 1
MAX_PACK_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
LEGACY_POKEMON_FLOOR = 14

DEFAULT_PRIMARY_BASE_URL = "https://cdn.miror.dog"
DEFAULT_FALLBACK_RELEASE_BASE_URL = "https://github.com/MilkSR/Miror/releases/download"
DEFAULT_PRICES_PRIMARY_URL = "https://cdn.miror.dog/prices/prices.json"
DEFAULT_PRICES_FALLBACK_URL = "https://raw.githubusercontent.com/MilkSR/Miror/web-prices/prices.json"
DEFAULT_MANIFEST_FALLBACK_URL = "https://raw.githubusercontent.com/MilkSR/Miror/web-prices/packs-manifest.json"

KNOWN_PACK_METADATA: dict[str, dict[str, str]] = {
    "pokemon": {
        "displayName": "Pokémon",
        "subtitle": "1999 Base Set through Scarlet & Violet and Mega Evolution",
    },
    "mtg": {
        "displayName": "Magic: The Gathering",
        "subtitle": "1993 Alpha through modern paper English releases",
    },
    "pokemon-jp": {
        "displayName": "Pokémon (Japanese)",
        "subtitle": "Japanese Pokémon TCG expansions and promos",
    },
}


class ManifestBuildError(RuntimeError):
    """Raised when a staged pack violates the 1.0 manifest or signature contract."""


def sha256_hex_lower(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def write_deterministic_gzip(src: Path, dst: Path) -> tuple[int, str]:
    """Stream-compress `src` with deterministic header (`mtime=0`, `level=9`) to `dst`."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    hasher = hashlib.sha256()
    written = 0
    try:
        with src.open("rb") as fin, tmp.open("wb") as raw_out:
            with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=raw_out, mtime=0) as gz_out:
                for chunk in iter(lambda: fin.read(1 << 20), b""):
                    gz_out.write(chunk)
        with tmp.open("rb") as check_in:
            for chunk in iter(lambda: check_in.read(1 << 20), b""):
                written += len(chunk)
                hasher.update(chunk)
        tmp.replace(dst)
        return written, hasher.hexdigest().lower()
    finally:
        tmp.unlink(missing_ok=True)


def verify_gzip_matches_raw(gz_path: Path, expected_raw_bytes: int, expected_raw_sha256: str) -> bool:
    if not gz_path.is_file() or gz_path.stat().st_size <= 0:
        return False
    hasher = hashlib.sha256()
    total = 0
    try:
        with gzip.open(gz_path, "rb") as fin:
            for chunk in iter(lambda: fin.read(1 << 20), b""):
                total += len(chunk)
                if total > expected_raw_bytes:
                    return False
                hasher.update(chunk)
    except (OSError, EOFError, zlib.error):
        return False
    return total == expected_raw_bytes and hasher.hexdigest().lower() == expected_raw_sha256


def inspect_and_verify_pack(
    release_dir: Path,
    *,
    public_keys: Mapping[str, bytes | str] | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of a `#miror-sig-v2` release folder."""
    resolved = release_dir.expanduser().resolve()
    if not resolved.is_dir():
        raise ManifestBuildError(f"pack release directory does not exist: {resolved}")

    observed = {entry.name for entry in resolved.iterdir() if not entry.name.startswith(".")}
    if observed != set(REQUIRED_FILES):
        raise ManifestBuildError(
            f"release directory {resolved} must contain exactly {list(REQUIRED_FILES)}; got {sorted(observed)}"
        )
    for name in REQUIRED_FILES:
        file_path = resolved / name
        if file_path.is_symlink() or not file_path.is_file() or file_path.stat().st_size <= 0:
            raise ManifestBuildError(f"missing or empty required pack file: {file_path}")
    if sum((resolved / name).stat().st_size for name in REQUIRED_FILES) > MAX_PACK_BYTES:
        raise ManifestBuildError(f"pack exceeds the supported client size: {resolved}")

    ids_path = resolved / "master_index_v3_ids.txt"
    _, sig_line = content_signature.split_signature(ids_path.read_bytes())
    if sig_line is None:
        raise ManifestBuildError(f"unsigned pack rejected: {ids_path}")
    if sig_line.startswith(f"#{content_signature.SIGNATURE_TAG_V1} "):
        raise ManifestBuildError(
            f"legacy #{content_signature.SIGNATURE_TAG_V1} signature rejected for 1.0 pack manifest: {ids_path}"
        )

    try:
        trailer = content_signature.parse_signature_line_v2(sig_line)
    except content_signature.ContentSignatureError as exc:
        raise ManifestBuildError(f"malformed v2 signature trailer in {ids_path}: {exc}") from exc
    pack_id, version, format_gen = trailer.pack_id, trailer.pack_version, trailer.format_gen
    if pack_id == "pokemon" and version <= LEGACY_POKEMON_FLOOR:
        raise ManifestBuildError(f"Pokémon releases must exceed the 0.17 floor v{LEGACY_POKEMON_FLOOR}")
    if format_gen != EXPECTED_FORMAT_GEN:
        raise ManifestBuildError(f"unsupported pack format_gen {format_gen} (expected {EXPECTED_FORMAT_GEN})")

    keys = content_keys.public_keys() if public_keys is None else public_keys
    try:
        verified_key = content_signature.verify_release(
            resolved,
            version,
            keys,
            pack_id=pack_id,
            format_gen=format_gen,
        )
    except content_signature.ContentSignatureError as exc:
        raise ManifestBuildError(f"v2 signature verification failed for {resolved}: {exc}") from exc

    ids = content_signature.parse_ids(ids_path.read_text(encoding="utf-8"))
    if not ids or len(set(ids)) != len(ids):
        raise ManifestBuildError(f"empty or duplicate gallery rows in {ids_path}")
    bin_bytes = (resolved / "master_index_v3.bin").stat().st_size
    if bin_bytes != len(ids) * ROW_BYTES:
        raise ManifestBuildError(
            f"gallery byte mismatch in {resolved}: {bin_bytes} != {len(ids) * ROW_BYTES}"
        )

    db_uri = (resolved / "cards.db").as_uri() + "?mode=ro&immutable=1"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ManifestBuildError(f"SQLite integrity check failed in {resolved}")
        schema = conn.execute("PRAGMA user_version").fetchone()[0]
        if schema != EXPECTED_SCHEMA_VERSION:
            raise ManifestBuildError(f"unexpected SQLite user_version {schema} in {resolved / 'cards.db'}")
        meta = dict(conn.execute("SELECT key, value FROM content_meta").fetchall())
        if meta.get("content_version") != str(version):
            raise ManifestBuildError(
                f"content_meta.content_version={meta.get('content_version')!r} != {version}"
            )
        if meta.get("pack_id") != pack_id:
            raise ManifestBuildError(
                f"content_meta.pack_id={meta.get('pack_id')!r} != {pack_id!r}"
            )
        if meta.get("format_gen") != str(format_gen):
            raise ManifestBuildError(
                f"content_meta.format_gen={meta.get('format_gen')!r} != {format_gen}"
            )
        priced_rows = conn.execute(
            "SELECT COUNT(*) FROM cards WHERE priceMarket IS NOT NULL OR priceLow IS NOT NULL OR priceHigh IS NOT NULL"
        ).fetchone()[0]
        if priced_rows != 0:
            raise ManifestBuildError(
                f"format_gen=1 pack {pack_id}-v{version} has {priced_rows} non-stripped scalar price rows"
            )
        card_count = int(conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0])
        if card_count <= 0:
            raise ManifestBuildError(f"empty cards table in {resolved / 'cards.db'}")
        set_count = int(
            conn.execute("SELECT COUNT(DISTINCT COALESCE(NULLIF(setId, ''), setName)) FROM cards").fetchone()[0]
        )
    finally:
        conn.close()

    return {
        "release_dir": resolved,
        "pack_id": pack_id,
        "version": version,
        "tag": f"{pack_id}-v{version}",
        "format_gen": format_gen,
        "signature_key_id": verified_key,
        "signature_line": sig_line,
        "card_count": card_count,
        "set_count": set_count,
        "gallery_row_count": len(ids),
    }


def build_packs_manifest(
    release_dirs: Sequence[Path],
    *,
    output_manifest: Path,
    transport_staging_root: Path | None = None,
    primary_base_url: str = DEFAULT_PRIMARY_BASE_URL,
    fallback_release_base_url: str = DEFAULT_FALLBACK_RELEASE_BASE_URL,
    prices_primary_url: str | None = None,
    prices_fallback_url: str = DEFAULT_PRICES_FALLBACK_URL,
    manifest_fallback_url: str = DEFAULT_MANIFEST_FALLBACK_URL,
    generated_at: str | None = None,
    public_keys: Mapping[str, bytes | str] | None = None,
    copy_raw_to_staging: bool = False,
    retain_existing_manifest: Path | None = None,
) -> dict[str, Any]:
    if not 1 <= len(release_dirs) <= 64:
        raise ManifestBuildError("between 1 and 64 pack release directories are required")

    primary_root = primary_base_url.rstrip("/")
    fallback_root = fallback_release_base_url.rstrip("/")
    prices_primary_url = prices_primary_url or f"{primary_root}/prices/prices.json"
    for url in (primary_root, fallback_root, prices_primary_url, prices_fallback_url, manifest_fallback_url):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.query or parts.fragment:
            raise ManifestBuildError(f"expected an HTTPS origin or path without credentials, query or fragment: {url!r}")
    packs_out: dict[str, Any] = {}
    retained_prior: dict[str, Any] = {}
    if retain_existing_manifest is not None:
        prior_path = retain_existing_manifest.expanduser().resolve()
        if not prior_path.is_file() or prior_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ManifestBuildError(f"missing or oversized retained manifest: {prior_path}")
        try:
            prior_doc = json.loads(prior_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ManifestBuildError(f"invalid retained manifest JSON: {prior_path}") from exc
        if (
            not isinstance(prior_doc, dict)
            or prior_doc.get("schemaVersion") != 1
            or not isinstance(prior_doc.get("packs"), dict)
        ):
            raise ManifestBuildError(f"invalid retained manifest schema: {prior_path}")
        retained_prior = {str(k): v for k, v in prior_doc["packs"].items()}

    for raw_dir in release_dirs:
        info = inspect_and_verify_pack(raw_dir, public_keys=public_keys)
        pack_id = info["pack_id"]
        if pack_id in packs_out:
            raise ManifestBuildError(f"duplicate pack_id supplied to manifest builder: {pack_id}")

        tag = info["tag"]
        release_dir: Path = info["release_dir"]
        pack_stage_dir = (
            (transport_staging_root.expanduser().resolve() / "packs" / tag)
            if transport_staging_root is not None
            else (release_dir.parent / "ota-transport")
        )
        pack_stage_dir.mkdir(parents=True, exist_ok=True)

        files_entries: list[dict[str, Any]] = []
        total_raw_bytes = 0
        total_transfer_bytes = 0

        for name in REQUIRED_FILES:
            raw_file = release_dir / name
            raw_bytes = raw_file.stat().st_size
            raw_sha256 = sha256_hex_lower(raw_file)
            gz_name = f"{name}.gz"
            gz_path = pack_stage_dir / gz_name

            if verify_gzip_matches_raw(gz_path, raw_bytes, raw_sha256):
                gz_bytes = gz_path.stat().st_size
                gz_sha256 = sha256_hex_lower(gz_path)
            else:
                gz_bytes, gz_sha256 = write_deterministic_gzip(raw_file, gz_path)

            if copy_raw_to_staging or gz_bytes >= raw_bytes:
                staged_raw = pack_stage_dir / name
                if not staged_raw.is_file() or sha256_hex_lower(staged_raw) != raw_sha256:
                    shutil.copy2(raw_file, staged_raw)

            use_gzip = gz_bytes < raw_bytes
            transfer_encoding = "gzip" if use_gzip else "identity"
            transfer_name = gz_name if use_gzip else name
            transfer_bytes = gz_bytes if use_gzip else raw_bytes
            transfer_sha256 = gz_sha256 if use_gzip else raw_sha256

            total_raw_bytes += raw_bytes
            total_transfer_bytes += transfer_bytes

            files_entries.append(
                {
                    "name": name,
                    "rawBytes": raw_bytes,
                    "rawSha256": raw_sha256,
                    "transferEncoding": transfer_encoding,
                    "transferName": transfer_name,
                    "transferBytes": transfer_bytes,
                    "transferSha256": transfer_sha256,
                    "primaryUrl": f"{primary_root}/packs/{tag}/{transfer_name}",
                    "fallbackUrl": f"{fallback_root}/{tag}/{transfer_name}",
                    **({
                        "rawPrimaryUrl": f"{primary_root}/packs/{tag}/{name}",
                        "rawFallbackUrl": f"{fallback_root}/{tag}/{name}",
                    } if copy_raw_to_staging or not use_gzip else {}),
                }
            )

        known_meta = KNOWN_PACK_METADATA.get(
            pack_id,
            {
                "displayName": pack_id.replace("-", " ").title(),
                "subtitle": f"{info['card_count']:,} cards",
            },
        )
        packs_out[pack_id] = {
            "packId": pack_id,
            "displayName": known_meta["displayName"],
            "subtitle": known_meta["subtitle"],
            "version": info["version"],
            "tag": tag,
            "formatGen": info["format_gen"],
            "cardCount": info["card_count"],
            "setCount": info["set_count"],
            "galleryRowCount": info["gallery_row_count"],
            "totalBytes": total_raw_bytes,
            "compressedBytes": total_transfer_bytes,
            "totalRawBytes": total_raw_bytes,
            "totalTransferBytes": total_transfer_bytes,
            "signatureKeyId": info["signature_key_id"],
            "files": files_entries,
        }

    for prior_pack_id, prior_entry in retained_prior.items():
        if prior_pack_id not in packs_out:
            packs_out[prior_pack_id] = prior_entry

    stamp = generated_at or dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "generatedAt": stamp,
        "origins": {
            "primaryBaseUrl": primary_root,
            "fallbackReleaseBaseUrl": fallback_root,
            "manifestPrimaryUrl": f"{primary_root}/packs/packs-manifest.json",
            "manifestFallbackUrl": manifest_fallback_url,
            "pricesPrimaryUrl": prices_primary_url,
            "pricesFallbackUrl": prices_fallback_url,
        },
        "packs": packs_out,
    }

    output_manifest = output_manifest.expanduser().resolve()
    output_manifest.parent.mkdir(parents=True, exist_ok=True)
    serialized = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(serialized) > MAX_MANIFEST_BYTES:
        raise ManifestBuildError("manifest exceeds the 256 KiB client limit")
    tmp_manifest = output_manifest.with_suffix(".json.tmp")
    tmp_manifest.write_bytes(serialized)
    tmp_manifest.replace(output_manifest)

    if transport_staging_root is not None:
        staged_manifest = transport_staging_root.expanduser().resolve() / "packs" / "packs-manifest.json"
        staged_manifest.parent.mkdir(parents=True, exist_ok=True)
        if staged_manifest != output_manifest:
            staged_manifest.write_bytes(serialized)

    return manifest


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pack-release",
        dest="pack_releases",
        action="append",
        type=Path,
        required=True,
        help="Path to a signed pack release directory (repeatable, e.g. build/pokemon-v15/release).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output path for packs-manifest.json.",
    )
    parser.add_argument(
        "--staging-root",
        type=Path,
        default=None,
        help="Optional R2/GitHub upload staging directory (receives packs/<tag>/*.gz and packs/packs-manifest.json).",
    )
    parser.add_argument("--primary-base-url", default=DEFAULT_PRIMARY_BASE_URL)
    parser.add_argument("--fallback-release-base-url", default=DEFAULT_FALLBACK_RELEASE_BASE_URL)
    parser.add_argument("--prices-primary-url", help="Defaults to <primary-base-url>/prices/prices.json")
    parser.add_argument("--prices-fallback-url", default=DEFAULT_PRICES_FALLBACK_URL)
    parser.add_argument("--manifest-fallback-url", default=DEFAULT_MANIFEST_FALLBACK_URL)
    parser.add_argument(
        "--retain-existing-manifest",
        type=Path,
        default=None,
        help="Optional prior packs-manifest.json whose unchanged games are preserved.",
    )
    parser.add_argument("--copy-raw-to-staging", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        manifest = build_packs_manifest(
            args.pack_releases,
            output_manifest=args.output,
            transport_staging_root=args.staging_root,
            primary_base_url=args.primary_base_url,
            fallback_release_base_url=args.fallback_release_base_url,
            prices_primary_url=args.prices_primary_url,
            prices_fallback_url=args.prices_fallback_url,
            manifest_fallback_url=args.manifest_fallback_url,
            copy_raw_to_staging=args.copy_raw_to_staging,
            retain_existing_manifest=args.retain_existing_manifest,
        )
    except (ManifestBuildError, content_signature.ContentSignatureError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1

    for pack_id, entry in manifest["packs"].items():
        mb_tx = entry["totalTransferBytes"] / (1024 * 1024)
        mb_raw = entry["totalRawBytes"] / (1024 * 1024)
        print(
            f"  OK   {entry['tag']} ({entry['cardCount']:,} cards, {entry['galleryRowCount']:,} vectors): "
            f"{mb_tx:.2f} MiB transfer / {mb_raw:.2f} MiB raw [key {entry['signatureKeyId']}]"
        )
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
