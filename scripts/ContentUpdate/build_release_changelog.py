#!/usr/bin/env python3
"""Generate deterministic Markdown + JSON release changelogs for Miror content packs.

Diffs ``baseline/cards.db`` vs ``release/cards.db`` (+ ``master_index_v3_ids.txt``
with signature trailers stripped via ``content_signature.split_signature``) and
writes:
  - ``--json-out``: structured machine-readable diff
  - ``--markdown-out``: GitHub Releases / PR summary Markdown
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import content_signature  # noqa: E402

SCHEMA_VERSION = 1
INLINE_CARD_THRESHOLD = 40
RELEASE_FILES = ("cards.db", "master_index_v3.bin", "master_index_v3_ids.txt")
ENRICHED_METADATA_COLUMNS = (
    "artist",
    "smallImage",
    "largeImage",
    "flavorText",
    "hp",
    "rarity",
    "flavorName",
    "oracleId",
    "illustrationId",
    "oracleText",
    "tcgplayerProductId",
    "cardmarketProductId",
    "keywords",
    "oracleTags",
    "edhrecRank",
    "producedMana",
)


class ChangelogError(RuntimeError):
    """Fail-closed release changelog error."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_enriched_existing_sets(
    baseline_db: Path,
    release_db: Path,
    shared_ids: set[str],
    set_names: Mapping[str, str],
) -> tuple[list[dict[str, Any]], int]:
    if not shared_ids or not baseline_db.is_file() or not release_db.is_file():
        return [], 0
    bconn = sqlite3.connect(f"file:{baseline_db.resolve()}?mode=ro", uri=True)
    rconn = sqlite3.connect(f"file:{release_db.resolve()}?mode=ro", uri=True)
    try:
        bcols = {str(r[1]) for r in bconn.execute("PRAGMA table_info(cards)")}
        rcols = {str(r[1]) for r in rconn.execute("PRAGMA table_info(cards)")}
        tracked = [col for col in ENRICHED_METADATA_COLUMNS if col in bcols and col in rcols]
        if not tracked:
            return [], 0
        select_cols = ", ".join(["id", "setId", *tracked])
        brows = {
            str(r[0]): (str(r[1] or ""), r[2:])
            for r in bconn.execute(f"SELECT {select_cols} FROM cards")
            if str(r[0]) in shared_ids
        }
        per_set_cards: dict[str, int] = collections.Counter()
        per_set_fields: dict[str, dict[str, int]] = collections.defaultdict(collections.Counter)
        total_enriched_cards = 0
        for row in rconn.execute(f"SELECT {select_cols} FROM cards"):
            cid = str(row[0])
            base_entry = brows.get(cid)
            if base_entry is None:
                continue
            set_id = str(row[1] or "")
            old_vals = base_entry[1]
            new_vals = row[2:]
            filled_any = False
            for col, old_v, new_v in zip(tracked, old_vals, new_vals):
                old_empty = old_v is None or (isinstance(old_v, str) and not old_v.strip())
                new_nonempty = new_v is not None and (not isinstance(new_v, str) or bool(new_v.strip()))
                if old_empty and new_nonempty:
                    per_set_fields[set_id][col] += 1
                    filled_any = True
            if filled_any:
                per_set_cards[set_id] += 1
                total_enriched_cards += 1
        enriched_sets = [
            {
                "setId": sid,
                "setName": set_names.get(sid, sid),
                "enrichedCards": per_set_cards[sid],
                "fieldsFilled": dict(sorted(per_set_fields[sid].items())),
            }
            for sid in sorted(per_set_cards)
        ]
        return enriched_sets, total_enriched_cards
    finally:
        bconn.close()
        rconn.close()


def _read_cards_db(db_path: Path) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    if not db_path.is_file():
        raise ChangelogError(f"cards.db not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    try:
        cards: dict[str, dict[str, str]] = {}
        for row in conn.execute(
            "SELECT id, name, setId, setName, number, rarity, releaseDate FROM cards ORDER BY setId, number, id"
        ):
            cid = str(row[0] or "")
            cards[cid] = {
                "id": cid,
                "name": str(row[1] or ""),
                "setId": str(row[2] or ""),
                "setName": str(row[3] or ""),
                "number": str(row[4] or ""),
                "rarity": str(row[5] or ""),
                "releaseDate": str(row[6] or ""),
            }
        meta: dict[str, str] = {}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "content_meta" in tables:
            for k, v in conn.execute("SELECT key, value FROM content_meta"):
                meta[str(k)] = str(v)
        return cards, meta
    finally:
        conn.close()


def _read_gallery_ids(ids_path: Path) -> tuple[list[str], str | None]:
    if not ids_path.is_file():
        return [], None
    raw = ids_path.read_bytes()
    body, sig = content_signature.split_signature(raw)
    key_id: str | None = None
    if sig is not None:
        if sig.startswith(f"#{content_signature.SIGNATURE_TAG_V1} "):
            key_id, _ = content_signature._parse_signature_line_legacy_v1(sig)
        else:
            key_id = content_signature.parse_signature_line_v2(sig).key_id
    ids = [line.strip() for line in body.decode("utf-8").splitlines() if line.strip() and not line.strip().startswith("#")]
    return ids, key_id


def _load_file_hashes_and_key(release_dir: Path) -> tuple[dict[str, str], str | None]:
    hashes: dict[str, str] = {}
    sig_key_id: str | None = None
    for name in RELEASE_FILES:
        fp = release_dir / name
        if fp.is_file():
            hashes[name] = sha256_file(fp)
    ids_path = release_dir / "master_index_v3_ids.txt"
    if ids_path.is_file():
        _ids, sig_key_id = _read_gallery_ids(ids_path)
    return hashes, sig_key_id


def build_changelog(
    *,
    baseline_dir: Path,
    release_dir: Path,
    pack_id: str,
    version: int,
    baseline_version: int | None = None,
    detection_json: Path | None = None,
    allow_removals: bool = False,
    generated_at: str | None = None,
) -> tuple[dict[str, Any], str]:
    base_cards, base_meta = _read_cards_db(baseline_dir / "cards.db")
    rel_cards, rel_meta = _read_cards_db(release_dir / "cards.db")

    base_ids, _ = _read_gallery_ids(baseline_dir / "master_index_v3_ids.txt")
    rel_ids, sig_key_id = _read_gallery_ids(release_dir / "master_index_v3_ids.txt")
    base_id_set = set(base_ids)
    added_gallery_ids = [gid for gid in rel_ids if gid not in base_id_set]

    base_card_ids = set(base_cards)
    rel_card_ids = set(rel_cards)
    removed_ids = sorted(base_card_ids - rel_card_ids)
    if removed_ids and not allow_removals:
        raise ChangelogError(
            f"Release removes {len(removed_ids)} baseline card(s) without --allow-removals (first: {removed_ids[:5]})"
        )

    added_ids = sorted(rel_card_ids - base_card_ids, key=lambda cid: (rel_cards[cid]["setId"], rel_cards[cid]["number"], cid))
    added_cards = [rel_cards[cid] for cid in added_ids]

    base_sets: dict[str, int] = collections.Counter(c["setId"] for c in base_cards.values())
    rel_sets: dict[str, int] = collections.Counter(c["setId"] for c in rel_cards.values())
    set_names: dict[str, str] = {}
    set_releases: dict[str, str] = {}
    for c in rel_cards.values():
        set_names.setdefault(c["setId"], c["setName"] or c["setId"])
        if c["releaseDate"]:
            set_releases.setdefault(c["setId"], c["releaseDate"])

    added_by_set: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
    for card in added_cards:
        added_by_set[card["setId"]].append(card)

    sets_added: list[dict[str, Any]] = []
    sets_updated: list[dict[str, Any]] = []
    for sid in sorted(added_by_set):
        entry = {
            "setId": sid,
            "setName": set_names.get(sid, sid),
            "releaseDate": set_releases.get(sid, ""),
            "previousCards": int(base_sets.get(sid, 0)),
            "newCards": len(added_by_set[sid]),
            "totalCards": int(rel_sets.get(sid, 0)),
        }
        if sid not in base_sets:
            sets_added.append(entry)
        else:
            sets_updated.append(entry)

    resolved_base_ver = baseline_version
    if resolved_base_ver is None:
        raw_bv = base_meta.get("content_version")
        if raw_bv and raw_bv.isdigit():
            resolved_base_ver = int(raw_bv)

    tag = f"{pack_id}-v{version}"
    previous_tag = f"{pack_id}-v{resolved_base_ver}" if resolved_base_ver is not None else None
    files_sha256, file_sig_key = _load_file_hashes_and_key(release_dir)
    if sig_key_id is None:
        sig_key_id = file_sig_key

    detection_summary: dict[str, Any] | None = None
    if detection_json is not None and detection_json.is_file():
        det = json.loads(detection_json.read_text(encoding="utf-8"))
        if isinstance(det, Mapping):
            detection_summary = {
                "readySets": len(det.get("ready_sets") or []),
                "deferredSets": len(det.get("deferred_sets") or []),
                "amberReasons": len(det.get("amber_reasons") or []),
            }

    shared_ids = base_card_ids & rel_card_ids
    enriched_sets, enriched_existing_cards = _read_enriched_existing_sets(
        baseline_dir / "cards.db",
        release_dir / "cards.db",
        shared_ids,
        set_names,
    )

    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "packId": pack_id,
        "tag": tag,
        "previousTag": previous_tag,
        "signatureKeyId": sig_key_id,
        "summary": {
            "baselineCards": len(base_cards),
            "releaseCards": len(rel_cards),
            "addedCards": len(added_cards),
            "removedCards": len(removed_ids),
            "setsAdded": len(sets_added),
            "setsUpdated": len(sets_updated),
            "enrichedExistingCards": enriched_existing_cards,
            "baselineGalleryRows": len(base_ids),
            "releaseGalleryRows": len(rel_ids),
            "addedGalleryRows": len(added_gallery_ids),
        },
        "setsAdded": sets_added,
        "setsUpdated": sets_updated,
        "enrichedSets": enriched_sets,
        "addedCards": added_cards,
        "addedGalleryIds": added_gallery_ids,
        "filesSha256": files_sha256,
    }
    if generated_at is not None:
        payload["generatedAt"] = generated_at
    if detection_summary is not None:
        payload["detectionSummary"] = detection_summary
    if removed_ids:
        payload["removedCardIds"] = removed_ids

    md_lines: list[str] = [
        f"# {tag}",
        "",
        f"- **Pack**: `{pack_id}` (previous: `{previous_tag or 'genesis'}`)",
        f"- **Cards**: `{len(base_cards):,}` → `{len(rel_cards):,}` (`+{len(added_cards):,}` added, `{len(removed_ids):,}` removed)",
        f"- **Gallery rows**: `{len(base_ids):,}` → `{len(rel_ids):,}` (`+{len(added_gallery_ids):,}` added)",
        f"- **Signature key**: `{sig_key_id or 'unsigned'}`",
        "",
        "## File Digests (SHA-256)",
        "",
        "| File | SHA-256 |",
        "|------|---------|",
    ]
    for name in RELEASE_FILES:
        md_lines.append(f"| `{name}` | `{files_sha256.get(name, 'missing')}` |")

    md_lines.extend(["", "## Sets Added / Updated", ""])
    if not sets_added and not sets_updated:
        md_lines.append("_No sets added or updated._")
    else:
        md_lines.extend([
            "| Status | Set ID | Name | Release Date | Previous | Added | Total |",
            "|--------|--------|------|--------------|----------|-------|-------|",
        ])
        for row in sets_added:
            md_lines.append(
                f"| Added | `{row['setId']}` | {row['setName']} | {row['releaseDate'] or '-'} | "
                f"{row['previousCards']} | +{row['newCards']} | {row['totalCards']} |"
            )
        for row in sets_updated:
            md_lines.append(
                f"| Updated | `{row['setId']}` | {row['setName']} | {row['releaseDate'] or '-'} | "
                f"{row['previousCards']} | +{row['newCards']} | {row['totalCards']} |"
            )

    md_lines.extend(["", "## Added Cards by Set", ""])
    if not added_by_set:
        md_lines.append("_No cards added._")
    else:
        for sid in sorted(added_by_set):
            group = added_by_set[sid]
            sname = set_names.get(sid, sid)
            md_lines.append(f"### `{sid}` — {sname} (+{len(group)})")
            md_lines.append("")
            use_details = len(group) > INLINE_CARD_THRESHOLD
            if use_details:
                md_lines.append(f"<details><summary>Show all {len(group)} added cards</summary>")
                md_lines.append("")
            for card in group:
                rarity_txt = f" ({card['rarity']})" if card["rarity"] else ""
                md_lines.append(f"- `{card['id']}` — #{card['number']} {card['name']}{rarity_txt}")
            if use_details:
                md_lines.append("")
                md_lines.append("</details>")
            md_lines.append("")

    if enriched_sets:
        md_lines.extend([
            "## Enriched Existing Sets",
            "",
            "| Set ID | Name | Enriched Cards | Fields Filled |",
            "|--------|------|----------------|---------------|",
        ])
        for row in enriched_sets:
            ff = ", ".join(f"{k}:{v}" for k, v in row["fieldsFilled"].items())
            md_lines.append(f"| `{row['setId']}` | {row['setName']} | {row['enrichedCards']} | {ff} |")
        md_lines.append("")

    markdown = "\n".join(md_lines).rstrip() + "\n"
    return payload, markdown


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate deterministic Markdown and JSON changelogs for a content pack release.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--baseline-dir", type=Path, required=True)
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--pack-id", required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--baseline-version", type=int, default=None)
    parser.add_argument("--detection-json", type=Path, default=None)
    parser.add_argument("--markdown-out", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--allow-removals", action="store_true")
    parser.add_argument("--generated-at", default=None, help="Optional explicit ISO-8601 timestamp (omitted by default for deterministic retries)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        payload, markdown = build_changelog(
            baseline_dir=args.baseline_dir,
            release_dir=args.release_dir,
            pack_id=args.pack_id,
            version=args.version,
            baseline_version=args.baseline_version,
            detection_json=args.detection_json,
            allow_removals=args.allow_removals,
            generated_at=args.generated_at,
        )
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(markdown, encoding="utf-8")
        return 0
    except (ChangelogError, OSError, sqlite3.Error, ValueError, json.JSONDecodeError) as exc:
        print(f"CHANGELOG ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
