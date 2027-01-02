"""Shared private builder steps. No signing or publication credentials required."""

import argparse
import json
import shutil
import sys
import tarfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _scripts_dir in (
    _HERE / "miror_web_mirror" / ".github" / "scripts",
    _HERE.parents[1] / ".github" / "scripts",
):
    if _scripts_dir.is_dir():
        sys.path.insert(0, str(_scripts_dir))
import sync_web_catalog as catalog


def unpack(bundle, dest):
    """Extract untrusted candidates into a fresh directory, without links or special files."""
    if dest.exists() and any(dest.iterdir()):
        raise ValueError("Candidate extraction requires an empty directory")
    with tarfile.open(bundle, "r:gz") as archive:
        for item in archive:
            if not (item.isfile() or item.isdir()) or ".." in Path(item.name).parts or Path(item.name).is_absolute():
                raise ValueError(f"Unsafe candidate member: {item.name!r}")
            archive.extract(item, dest, filter="data")


def baseline(manifest_path, dest, game, version):
    manifest = json.loads(manifest_path.read_bytes())
    entry = manifest["packs"][game]
    if entry["packId"] != game or entry["version"] != version or entry["formatGen"] != 1:
        raise ValueError("Live baseline differs from expected game, version or format")
    dest.mkdir(parents=True, exist_ok=True)
    _, downloaded = catalog.download_pack_release(manifest, dest, pack_id=game)
    if downloaded != version:
        raise ValueError("Baseline tag version mismatch")
    verified = catalog.verify_release(dest, downloaded, pack_id=game, format_gen=1)
    if verified["scheme"] != "v2":
        raise ValueError("Expected a signed v2 baseline")


def stage(build_root, candidate, detection, game, version):
    report = json.loads(detection.read_bytes())
    if report["game"] != game or not report["ready_sets"]:
        raise ValueError("Missing or mismatched detection report")
    built = build_root / f"{game}-v{version + 1}"
    shutil.copytree(built / "release", candidate / "unsigned-release")
    index = Path("index-build/master_index_v3_build.json")
    (candidate / index.parent).mkdir()
    shutil.copyfile(built / index, candidate / index)
    ready_keys = {item[key] for item in report["ready_sets"]
                  for key in ("set_id", "remote_set_id") if item.get(key)}
    meta = {
        "game": game, "baseline_version": version, "next_version": version + 1,
        "ready_set_ids": [item["set_id"] for item in report["ready_sets"]],
        "amber_reasons": [
            r for r in report["amber_reasons"]
            if not (isinstance(r, dict) and r.get("excluded_from_candidate")
                    and r.get("set_id") not in ready_keys and r.get("remote_set_id") not in ready_keys)
        ],
        "batch_only": all(item.get("is_open_ended") for item in report["ready_sets"]),
        "full_set_expected_counts": {
            str(item["set_id"]): int(item["scannable_cards"])
            for item in report["ready_sets"]
            if not item.get("is_open_ended") and int(item.get("scannable_cards") or 0) > 0
        },
    }
    from detect_upstream_updates import VOLUME_REASON
    if any(item.get("reason") == VOLUME_REASON for item in report["ready_sets"]):
        meta["volume_eligible_ids"] = sorted({
            cid for item in report["ready_sets"] for cid in item["volume_eligible_ids"]
            if cid in item["new_card_ids"]
        })
    (candidate / "candidate_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def verify(candidate, baseline_dir, game, version, verdict, digest):
    import verify_content_release as verifier

    meta = json.loads((candidate / "candidate_meta.json").read_bytes())
    if (meta["game"], meta["baseline_version"], meta["next_version"]) != (game, version, version + 1):
        raise ValueError("Candidate game or version mismatch")
    args = [
        "--release-dir", str(candidate / "unsigned-release"), "--baseline-dir", str(baseline_dir),
        "--index-manifest", str(candidate / "index-build/master_index_v3_build.json"),
        "--pack-id", game, "--format-gen", "1", "--content-version", str(version + 1),
        "--pricing-mode", "strip", "--verdict-json", str(verdict),
    ]
    if game == "pokemon":
        args.append("--require-pack-metadata")
    for sid in meta["ready_set_ids"]:
        args.extend([f"--require-set={sid}", f"--metadata-update-set={sid}"])
        if game == "pokemon":
            # Matches the strip-mode builder. Only inherited image gaps qualify.
            args.append(f"--maintenance-set={sid}")
    # Detection can require review, never override a verifier failure.
    for reason in meta["amber_reasons"]:
        args.append("--amber-flag=" + json.dumps(reason, sort_keys=True))
    # The workflow can inspect the verdict after a failed process. Never
    # expose an intermediate GREEN before the materialized batch is checked.
    intermediate = verdict.with_suffix(".checking.json")
    args[args.index("--verdict-json") + 1] = str(intermediate)
    verdict.unlink(missing_ok=True)
    try:
        rc = verifier.main(args)
        result = json.loads(intermediate.read_bytes())
    finally:
        intermediate.unlink(missing_ok=True)
    if rc and result["verdict"] != "RED":
        raise ValueError("Verifier failed without a RED verdict")
    # Count actual new database identities against the verified baseline. Preserve
    # full-set piggybacking and compatibility with pending pre-marker bundles.
    if result["verdict"] in ("GREEN", "AMBER"):
        from detect_upstream_updates import DEFAULT_MIN_PROMO_BATCH_CARDS, VOLUME_THRESHOLD
        after_db = None
        if "volume_eligible_ids" in meta:
            # A detector count alone is insufficient: the builder can quarantine
            # unscannable rows. Only count qualifying IDs actually added.
            before = verifier.read_db(baseline_dir / "cards.db", "volume baseline")
            after_db = verifier.read_db(candidate / "unsigned-release/cards.db", "volume candidate")
            eligible = len((after_db.ids - before.ids).intersection(meta["volume_eligible_ids"]))
            if eligible < VOLUME_THRESHOLD:
                result["verdict"] = "RED"
                result["reasons"].append(f"Only {eligible} qualifying additions; expected >= {VOLUME_THRESHOLD}")
                rc = 1
        expected_full = meta.get("full_set_expected_counts") or {}
        if expected_full:
            if after_db is None:
                after_db = verifier.read_db(candidate / "unsigned-release/cards.db", "full-set candidate")
            counts_by_set: dict[str, int] = {}
            for sid in after_db.card_sets.values():
                key = sid.casefold()
                counts_by_set[key] = counts_by_set.get(key, 0) + 1
            for sid, expected_min in sorted(expected_full.items()):
                actual = counts_by_set.get(str(sid).casefold(), 0)
                if actual < int(expected_min):
                    result["verdict"] = "RED"
                    result["reasons"].append(
                        f"Full set {sid!r} materialized only {actual} cards; expected >= {expected_min}"
                    )
                    rc = 1
        minimum = DEFAULT_MIN_PROMO_BATCH_CARDS if meta.get("batch_only") else 1
        if result["new_cards"] < minimum:
            result["verdict"] = "RED"
            result["reasons"].append(f"Only {result['new_cards']} new cards against baseline; expected >= {minimum}")
            rc = 1
    result["candidate_sha256"] = digest
    verdict.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return rc


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "unpack":
        unpack(Path(sys.argv[2]), Path(sys.argv[3]))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("baseline", "stage", "verify"))
    parser.add_argument("game", choices=("pokemon", "mtg"))
    parser.add_argument("version", type=int, help="Expected baseline version")
    parser.add_argument("source", type=Path, help="Manifest, build root or candidate")
    parser.add_argument("dest", type=Path, help="Baseline directory or staging destination")
    parser.add_argument("--prepare-state", type=Path)
    parser.add_argument("--detection", type=Path)
    parser.add_argument("--verdict-json", type=Path)
    parser.add_argument("--digest")
    args = parser.parse_args()
    if args.command == "baseline":
        baseline(args.source, args.dest, args.game, args.version)
        if args.prepare_state:
            from publisher_inventory import prepare_inventory
            prepare_inventory(args.dest, args.prepare_state, args.game)
    elif args.command == "stage":
        if not args.detection:
            parser.error("stage requires --detection")
        stage(args.source, args.dest, args.detection, args.game, args.version)
    else:
        if not args.verdict_json or not args.digest:
            parser.error("verify requires --verdict-json and --digest")
        return verify(args.source, args.dest, args.game, args.version, args.verdict_json, args.digest)


if __name__ == "__main__":
    sys.exit(main())
