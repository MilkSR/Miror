#!/usr/bin/env python3
"""Verify and publish signed Miror game packs, the directory and optional daily prices.

Use --dry-run for a local-only receipt. A live run requires AWS CLI v2 configured
for R2 and gh authenticated for the target repository. Versioned assets are
immutable. Publish discovery files only after both copies of each pack exist.
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_packs_manifest as manifest_builder  # noqa: E402
import content_signature  # noqa: E402

IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
MANIFEST_CACHE_CONTROL = "public, max-age=60, must-revalidate"
R2_CORS_POLICY = [
    {
        "AllowedOrigins": ["*"],
        "AllowedMethods": ["GET", "HEAD"],
        "AllowedHeaders": ["Range", "If-None-Match", "If-Range", "If-Modified-Since"],
        "ExposeHeaders": ["ETag", "Content-Length", "Content-Range", "Accept-Ranges"],
        "MaxAgeSeconds": 86400,
    }
]


class PublishError(RuntimeError):
    """Raised on an unsafe or invalid publish operation."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise PublishError(message)


def _check_file(path: Path, size: int, digest: str) -> None:
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size == size
        and manifest_builder.sha256_hex_lower(path) == digest,
        f"missing staged artifact or digest/size mismatch: {path}",
    )


def _verify_pack(staging: Path, pack_id: str, pack: dict, primary: str, fallback: str) -> list[Path]:
    """Reconstruct exactly what the client receives, even for a gzip-only staging tree."""
    content_signature.validate_pack_id(pack_id)
    version = pack["version"]
    tag = f"{pack_id}-v{version}"
    require(
        type(version) is int and 0 < version <= 0x7fffffff
        and pack["packId"] == pack_id and pack["tag"] == tag
        and not tag.startswith("content-v") and type(pack["formatGen"]) is int and pack["formatGen"] == 1
        and isinstance(pack["displayName"], str) and 1 <= len(pack["displayName"]) <= 96,
        f"invalid game, version or reserved legacy release tag for {pack_id}",
    )
    directory = staging / "packs" / tag
    require(directory.resolve() == directory and directory.is_dir(), f"invalid staging directory for {tag}")
    files = pack["files"]
    require(len(files) == 3 and {item["name"] for item in files} == set(manifest_builder.REQUIRED_FILES),
            f"expected the signed file trio for {tag}")
    raw_total = sum(item["rawBytes"] for item in files)
    tx_total = sum(item["transferBytes"] for item in files)
    require(0 < raw_total <= manifest_builder.MAX_PACK_BYTES and raw_total == pack["totalBytes"]
            and tx_total == pack["compressedBytes"] and raw_total == pack.get("totalRawBytes", raw_total)
            and tx_total == pack.get("totalTransferBytes", tx_total)
            and all(type(pack[key]) is int for key in ("totalBytes", "compressedBytes", "cardCount", "galleryRowCount")),
            f"pack size or count mismatch for {tag}")
    assets = []
    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        release = Path(tmp)
        for item in files:
            name = item["name"]
            encoded = item["transferEncoding"] == "gzip"
            tx = name + ".gz" if encoded else name
            require(
                item["transferEncoding"] in ("gzip", "identity") and item["transferName"] == tx
                and item["primaryUrl"] == f"{primary}/packs/{tag}/{tx}"
                and item["fallbackUrl"] == f"{fallback}/{tag}/{tx}",
                f"invalid transport path for {tag}/{name}",
            )
            size = item["rawBytes"]
            require(type(size) is int and type(item["transferBytes"]) is int
                    and 0 < item["transferBytes"] <= size, f"invalid sizes for {tag}/{name}")
            transport = directory / tx
            _check_file(transport, item["transferBytes"], item["transferSha256"])
            assets.append(transport)
            raw = release / name
            with (gzip.open if encoded else open)(transport, "rb") as src, raw.open("wb") as dst:
                while chunk := src.read(1 << 20):
                    require(dst.tell() + len(chunk) <= size, f"oversized transport for {tag}/{name}")
                    dst.write(chunk)
            _check_file(raw, size, item["rawSha256"])
            if "rawPrimaryUrl" in item or "rawFallbackUrl" in item:
                require(item.get("rawPrimaryUrl") == f"{primary}/packs/{tag}/{name}"
                        and item.get("rawFallbackUrl") == f"{fallback}/{tag}/{name}",
                        f"invalid raw path for {tag}/{name}")
                if encoded:
                    _check_file(directory / name, size, item["rawSha256"])
                    assets.append(directory / name)

        verified = manifest_builder.inspect_and_verify_pack(release)
        for field, key in (("packId", "pack_id"), ("version", "version"), ("formatGen", "format_gen"),
                           ("cardCount", "card_count"), ("galleryRowCount", "gallery_row_count"),
                           ("signatureKeyId", "signature_key_id")):
            require(pack[field] == verified[key], f"signed metadata mismatch for {tag}: {field}")
    return assets


def _upload(path: Path, key: str, immutable: bool = False) -> dict:
    mime = "application/json; charset=utf-8"
    if immutable:
        mime = "application/gzip" if path.suffix == ".gz" else "application/octet-stream"
    return {
        "localPath": str(path),
        "r2Key": key,
        "cacheControl": IMMUTABLE_CACHE_CONTROL if immutable else MANIFEST_CACHE_CONTROL,
        "contentType": mime,
        "bytes": path.stat().st_size,
        "sha256": manifest_builder.sha256_hex_lower(path),
    }


def _pack_matches_prior(pack: dict[str, Any], prior_pack: dict[str, Any]) -> bool:
    keys = ("packId", "tag", "version", "formatGen", "signatureKeyId", "cardCount", "galleryRowCount")
    if any(pack.get(k) != prior_pack.get(k) for k in keys):
        return False
    def _file_sig(entry: dict[str, Any]) -> list[tuple[Any, ...]]:
        return sorted(
            (
                item.get("name"),
                item.get("rawBytes"),
                item.get("rawSha256"),
                item.get("transferEncoding"),
                item.get("transferName"),
                item.get("transferBytes"),
                item.get("transferSha256"),
                item.get("primaryUrl"),
                item.get("fallbackUrl"),
            )
            for item in entry.get("files", [])
        )
    return _file_sig(pack) == _file_sig(prior_pack)


def build_publish_plan(
    *,
    manifest_path: Path,
    staging_root: Path,
    r2_bucket: str,
    r2_endpoint_url: str,
    github_repo: str = "MilkSR/Miror",
    prices_json_path: Path | None = None,
    retain_existing_manifest: Path | None = None,
) -> dict[str, Any]:
    manifest_file = manifest_path.expanduser().resolve()
    staging = staging_root.expanduser().resolve()
    require(manifest_file.is_file() and manifest_file.stat().st_size <= manifest_builder.MAX_MANIFEST_BYTES,
            "missing or oversized packs-manifest.json")
    require(bool(re.fullmatch(r"[\w.-]+/[\w.-]+", github_repo)), "invalid GitHub repository")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    require(isinstance(manifest, dict) and type(manifest.get("schemaVersion")) is int
            and manifest["schemaVersion"] == 1 and isinstance(manifest.get("packs"), dict)
            and 1 <= len(manifest["packs"]) <= 64, "invalid packs-manifest.json schema")
    origin = manifest["origins"]
    primary = origin["primaryBaseUrl"]
    fallback = f"https://github.com/{github_repo}/releases/download"
    parsed = urlsplit(primary)
    require(parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
            and not parsed.query and not parsed.fragment
            and origin["fallbackReleaseBaseUrl"] == fallback
            and origin["manifestPrimaryUrl"] == f"{primary}/packs/packs-manifest.json"
            and origin["pricesPrimaryUrl"] == f"{primary}/prices/prices.json"
            and origin["pricesFallbackUrl"] == f"https://raw.githubusercontent.com/{github_repo}/web-prices/prices.json"
            and origin["manifestFallbackUrl"] == f"https://raw.githubusercontent.com/{github_repo}/web-prices/packs-manifest.json",
            "manifest origins do not match publication targets")
    prior_packs: dict[str, Any] = {}
    if retain_existing_manifest is not None:
        prior_file = retain_existing_manifest.expanduser().resolve()
        require(prior_file.is_file() and prior_file.stat().st_size <= manifest_builder.MAX_MANIFEST_BYTES,
                f"missing or oversized retained manifest: {prior_file}")
        prior_doc = json.loads(prior_file.read_text(encoding="utf-8"))
        require(isinstance(prior_doc, dict) and prior_doc.get("schemaVersion") == 1
                and isinstance(prior_doc.get("packs"), dict),
                "invalid retained packs-manifest.json schema")
        _guard_directory(prior_doc, manifest)
        prior_packs = prior_doc["packs"]

    uploads = []
    releases = []
    retained_packs: list[dict[str, Any]] = []
    for pack_id, pack in manifest["packs"].items():
        tag = pack["tag"]
        staged_dir = staging / "packs" / tag
        prior_pack = prior_packs.get(pack_id)
        if prior_pack is not None and _pack_matches_prior(pack, prior_pack) and not staged_dir.is_dir():
            retained_packs.append({
                "packId": pack_id,
                "tag": tag,
                "repo": github_repo,
                "files": [
                    {
                        "r2Key": f"packs/{tag}/{item['transferName']}",
                        "sha256": item["transferSha256"],
                        "bytes": item["transferBytes"],
                        "name": item["transferName"],
                    }
                    for item in pack["files"]
                ],
            })
            continue
        assets = _verify_pack(staging, pack_id, pack, primary, fallback)
        uploads.extend(_upload(path, f"packs/{tag}/{path.name}", immutable=True) for path in assets)
        releases.append({
            "repo": github_repo,
            "tag": tag,
            "title": f"Miror 1.0 Card Pack — {pack['displayName']} v{pack['version']}",
            "latest": False,
            "assets": [str(path) for path in assets],
        })

    branch_files = {"packs-manifest.json": str(manifest_file)}
    if prices_json_path is not None:
        path = prices_json_path.expanduser().resolve()
        prices = json.loads(path.read_text(encoding="utf-8"))
        require(prices.get("schemaVersion") == 1 and prices.get("contentVersion", 0) > 0
                and set(prices.get("updated", {})) == {"USD", "EUR"}
                and isinstance(prices.get("cards"), dict) and bool(prices["cards"]),
                "invalid daily price snapshot")
        for day in prices["updated"].values():
            datetime.date.fromisoformat(day)
        uploads.append(_upload(path, "prices/prices.json"))
        branch_files["prices.json"] = str(path)
    uploads.append(_upload(manifest_file, "packs/packs-manifest.json"))
    return {
        "githubRepo": github_repo,
        "r2Bucket": r2_bucket,
        "r2EndpointUrl": r2_endpoint_url,
        "r2CorsPolicy": R2_CORS_POLICY,
        "r2Uploads": uploads,
        "githubReleases": releases,
        "retainedPacks": retained_packs,
        "githubWebPricesBranchFiles": branch_files,
        "stagingRoot": str(staging),
        "preservesLegacy017LatestRelease": True,
    }


def _guard_directory(previous: dict, proposed: dict) -> None:
    """A full-directory publish must retain the other games and all immutable versions."""
    for game, old in previous["packs"].items():
        new = proposed["packs"].get(game)
        require(new is not None and new["version"] >= old["version"], f"missing pack or downgrade: {game}")
        if old["version"] == new["version"]:
            def digests(entry: dict) -> dict:
                return {item["name"]: (item["rawSha256"], item["transferSha256"]) for item in entry["files"]}
            require(digests(old) == digests(new), f"cannot replace immutable version: {old['tag']}")


def _publish_release(release: dict, gh: str, scratch: Path) -> None:
    repo = release["repo"]
    tag = release["tag"]
    notes_file = release.get("notesFile")
    all_assets = list(release["assets"]) + list(release.get("extraAssets") or [])
    notes_args = (
        ["--notes-file", str(notes_file)]
        if notes_file and Path(notes_file).is_file()
        else ["--notes", f"Signed Miror game pack {tag}."]
    )
    result = subprocess.run([gh, "release", "view", tag, "-R", repo, "--json", "assets,isDraft"],
                            capture_output=True, text=True)
    if result.returncode:
        require("release not found" in result.stderr.lower() or "HTTP 404" in result.stderr,
                f"cannot inspect release {tag}: {result.stderr}")
        subprocess.run([gh, "release", "create", tag, *all_assets, "-R", repo,
                        "--title", release["title"], *notes_args,
                        "--latest=false"], check=True)
        return

    existing = json.loads(result.stdout)
    is_draft = bool(existing.get("isDraft"))
    by_name = {asset["name"]: asset for asset in existing["assets"]}
    missing = []
    for filename in all_assets:
        local = Path(filename)
        remote = by_name.get(local.name)
        if not remote:
            missing.append(filename)
            continue
        digest = manifest_builder.sha256_hex_lower(local)
        if remote.get("digest"):
            matches = remote["digest"] == f"sha256:{digest}"
        else:
            target = scratch / tag
            (target / local.name).unlink(missing_ok=True)
            subprocess.run([gh, "release", "download", tag, "-R", repo, "--pattern", local.name,
                            "--dir", str(target)], check=True)
            matches = manifest_builder.sha256_hex_lower(target / local.name) == digest
        if not matches:
            if not is_draft:
                raise PublishError(f"conflicting GitHub asset {tag}/{local.name}")
            subprocess.run([gh, "release", "delete-asset", tag, local.name, "-R", repo, "--yes"], check=True)
            missing.append(filename)
    if missing:
        subprocess.run([gh, "release", "upload", tag, *missing, "-R", repo], check=True)
    if is_draft:
        subprocess.run([gh, "release", "edit", tag, "-R", repo, "--draft=false", "--latest=false",
                        "--title", release["title"], *notes_args], check=True)
        result = subprocess.run([gh, "release", "view", tag, "-R", repo, "--json", "assets,isDraft"],
                                capture_output=True, text=True, check=True)
        public = json.loads(result.stdout)
        names = {item["name"] for item in public["assets"]}
        require(public["isDraft"] is False and all(Path(name).name in names for name in all_assets),
                f"incomplete public release {tag}")


def _publish_r2(item: dict, args: list[str]) -> None:
    key = item["r2Key"]
    command = [*args, "--key", key]
    immutable = item["cacheControl"] == IMMUTABLE_CACHE_CONTROL
    if immutable:
        head = subprocess.run([*command[:2], "head-object", *command[2:]], capture_output=True, text=True)
        if not head.returncode:
            metadata = json.loads(head.stdout)
            require(metadata.get("Metadata", {}).get("sha256") == item["sha256"]
                    and metadata.get("ContentLength") == item["bytes"], f"conflicting R2 object {key}")
            return
        require("404" in head.stderr or "Not Found" in head.stderr, f"cannot inspect {key}: {head.stderr}")
    # A single PUT preserves range support and a strong ETag on these sub-512 MiB objects.
    subprocess.run([*command[:2], "put-object", *command[2:], "--body", item["localPath"],
                    "--cache-control", item["cacheControl"], "--content-type", item["contentType"],
                    "--metadata", "sha256=" + item["sha256"],
                    *(["--if-none-match", "*"] if immutable else [])], check=True)


def execute_publish_plan(plan: dict[str, Any], *, aws_cli: str = "aws", gh_cli: str = "gh") -> None:
    endpoint = plan["r2EndpointUrl"]
    bucket = plan["r2Bucket"]
    require(bool(re.fullmatch(r"https://[a-zA-Z0-9.-]+\.r2\.cloudflarestorage\.com/?", endpoint)),
            "a Cloudflare R2 S3 endpoint is required for live uploads")
    require(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket)), "invalid R2 bucket")
    files = plan["githubWebPricesBranchFiles"]
    uploads = plan["r2Uploads"]
    for item in uploads:
        _check_file(Path(item["localPath"]), item["bytes"], item["sha256"])
    with tempfile.TemporaryDirectory(dir=plan["stagingRoot"]) as tmp:
        branch = Path(tmp) / "web-prices"
        repo = plan.get("githubRepo") or plan["githubReleases"][0]["repo"]
        subprocess.run([gh_cli, "repo", "clone", repo, str(branch), "--", "--depth=1",
                        "--branch=web-prices", "--single-branch"], check=True)
        prior = branch / "packs-manifest.json"
        require(not prior.is_symlink(), f"unexpected symlink on web-prices: {prior.name}")
        if prior.exists():
            _guard_directory(json.loads(prior.read_text(encoding="utf-8")),
                             json.loads(Path(files[prior.name]).read_text(encoding="utf-8")))
        args = [aws_cli, "s3api", "--endpoint-url", endpoint, "--bucket", bucket]
        for retained in plan.get("retainedPacks", ()):
            rtag = retained["tag"]
            gh_check = subprocess.run(
                [gh_cli, "release", "view", rtag, "-R", retained["repo"], "--json", "isDraft,assets"],
                capture_output=True, text=True,
            )
            require(gh_check.returncode == 0, f"retained GitHub release missing for {rtag}: {gh_check.stderr}")
            gh_meta = json.loads(gh_check.stdout)
            require(not gh_meta.get("isDraft"), f"retained GitHub release {rtag} is draft")
            gh_assets = {asset["name"]: asset for asset in gh_meta.get("assets", [])}
            for fitem in retained["files"]:
                remote_asset = gh_assets.get(fitem["name"])
                require(remote_asset is not None, f"retained GitHub asset missing: {rtag}/{fitem['name']}")
                if remote_asset.get("size") is not None:
                    require(
                        int(remote_asset["size"]) == int(fitem["bytes"]),
                        f"retained GitHub asset size mismatch: {rtag}/{fitem['name']}",
                    )
                if remote_asset.get("digest"):
                    require(
                        remote_asset["digest"] == f"sha256:{fitem['sha256']}",
                        f"retained GitHub asset digest mismatch: {rtag}/{fitem['name']}",
                    )
                head = subprocess.run([*args[:2], "head-object", *args[2:], "--key", fitem["r2Key"]], capture_output=True, text=True)
                require(head.returncode == 0, f"retained R2 object missing: {fitem['r2Key']}")
                rmeta = json.loads(head.stdout)
                require(rmeta.get("ContentLength") == fitem["bytes"], f"retained R2 size mismatch: {fitem['r2Key']}")
                require(
                    rmeta.get("Metadata", {}).get("sha256") == fitem["sha256"],
                    f"retained R2 sha256 metadata mismatch: {fitem['r2Key']}",
                )
        for name, path in files.items():
            require(not (branch / name).is_symlink(), f"unexpected symlink on web-prices: {name}")
            shutil.copyfile(path, branch / name)
        for release in plan["githubReleases"]:
            _publish_release(release, gh_cli, Path(tmp))
        for item in uploads[:-1]:
            _publish_r2(item, args)

        # Normal fast-forward only with bounded retry if daily price sync concurrently advances web-prices.
        for attempt in range(1, 5):
            attempt_branch = branch if attempt == 1 else (Path(tmp) / f"web-prices-{attempt}")
            if attempt > 1:
                time.sleep(2 * (attempt - 1))
                subprocess.run([gh_cli, "repo", "clone", repo, str(attempt_branch), "--", "--depth=1",
                                "--branch=web-prices", "--single-branch"], check=True)
                prior_retry = attempt_branch / "packs-manifest.json"
                require(not prior_retry.is_symlink(), f"unexpected symlink on web-prices: {prior_retry.name}")
                if prior_retry.exists():
                    _guard_directory(json.loads(prior_retry.read_text(encoding="utf-8")),
                                     json.loads(Path(files[prior_retry.name]).read_text(encoding="utf-8")))
                for name, path in files.items():
                    require(not (attempt_branch / name).is_symlink(), f"unexpected symlink on web-prices: {name}")
                    shutil.copyfile(path, attempt_branch / name)
            git = ["git", "-C", str(attempt_branch)]
            subprocess.run([*git, "add", "--", *files], check=True)
            changes = subprocess.run([*git, "diff", "--cached", "--quiet"])
            require(changes.returncode in (0, 1), "cannot inspect pending web-prices changes")
            if changes.returncode == 0:
                break
            subprocess.run([*git, "-c", "user.name=github-actions[bot]", "-c",
                            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                            "commit", "-m", "Publish signed game pack directory"], check=True)
            push = subprocess.run([*git, "-c", "credential.helper=", "-c",
                                   f"credential.helper=!{gh_cli} auth git-credential",
                                   "push", "origin", "HEAD:refs/heads/web-prices"],
                                  capture_output=True, text=True)
            if push.returncode == 0:
                break
            if attempt == 4:
                raise RuntimeError(f"failed to push web-prices after {attempt} attempts: {push.stderr}")
        _publish_r2(uploads[-1], args)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, help="Path to packs-manifest.json")
    parser.add_argument("--staging-root", type=Path, required=True, help="Root holding packs/<tag>/*")
    parser.add_argument("--r2-bucket", default=os.environ.get("R2_BUCKET", "miror-cdn"))
    parser.add_argument("--r2-endpoint-url", default=os.environ.get("R2_ENDPOINT_URL", ""))
    parser.add_argument("--github-repo", default="MilkSR/Miror")
    parser.add_argument("--prices-json", type=Path, default=None)
    parser.add_argument(
        "--retain-existing-manifest",
        type=Path,
        default=None,
        help="Prior packs-manifest.json allowing unchanged retained packs to skip local re-staging",
    )
    parser.add_argument(
        "--release-notes-file",
        type=Path,
        default=None,
        help="Optional Markdown file passed to gh release create --notes-file",
    )
    parser.add_argument(
        "--extra-release-asset",
        action="append",
        default=[],
        help="Additional asset file to attach to newly created GitHub release (repeatable)",
    )
    parser.add_argument("--plan-output", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Validate & emit plan without uploading")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        plan = build_publish_plan(
            manifest_path=args.manifest,
            staging_root=args.staging_root,
            r2_bucket=args.r2_bucket,
            r2_endpoint_url=args.r2_endpoint_url,
            github_repo=args.github_repo,
            prices_json_path=args.prices_json,
            retain_existing_manifest=args.retain_existing_manifest,
        )
        if args.release_notes_file is not None or args.extra_release_asset:
            notes_str = str(args.release_notes_file.resolve()) if args.release_notes_file is not None else None
            extra_strs = [str(Path(p).resolve()) for p in args.extra_release_asset]
            for rel in plan.get("githubReleases", []):
                if notes_str:
                    rel["notesFile"] = notes_str
                if extra_strs:
                    rel["extraAssets"] = extra_strs
        if args.plan_output is not None:
            args.plan_output.parent.mkdir(parents=True, exist_ok=True)
            args.plan_output.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        if args.dry_run:
            print(
                f"Dry-run publish plan verified: {len(plan['r2Uploads'])} R2 objects, "
                f"{len(plan['githubReleases'])} GitHub Releases (--latest=false)."
            )
            return 0
        execute_publish_plan(plan)
    except (PublishError, manifest_builder.ManifestBuildError, content_signature.ContentSignatureError,
            OSError, EOFError, ValueError, KeyError, TypeError, sqlite3.Error, zlib.error,
            subprocess.CalledProcessError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print("Dual-origin R2 + GitHub publish complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
