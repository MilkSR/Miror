"""Reconcile the builder's working data with a verified, published game pack."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pull_tcgdex_set as pull


def prepare_inventory(baseline: Path, state: Path, game: str) -> None:
    """Called after v2 verification. Never alter the restored archive or its original cache."""
    from verify_content_release import exact_id_from_gallery_id, load_ids

    gallery = {}
    if game == "pokemon":
        for row in load_ids(baseline / "master_index_v3_ids.txt"):
            cid = exact_id_from_gallery_id(row)
            if cid in gallery:
                raise ValueError(f"Duplicate Pokémon gallery identity {cid}")
            gallery[cid] = row
    uri = (baseline / "cards.db").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute("SELECT id, setId, name, number, setName FROM cards")
        shipped = {}
        missing = {}
        for cid, sid, name, number, set_name in rows:
            shipped[cid] = sid
            if game == "pokemon" and gallery.pop(cid, None) is None:
                missing[cid] = dict(id=cid, set_id=sid, name=name, number=number, set_name=set_name)

    # Detection and assembly use exactly the same IDs. Unpublished rows must
    # neither suppress upstream retries nor enter the index without a pull.
    work = state / "published-cache"
    work.mkdir()
    deferred = {}
    for path in sorted((state / "_cache").glob("*.json")):
        keep, held = [], []
        for row in json.loads(path.read_text(encoding="utf-8-sig")):
            cid = row["id"]
            if cid not in shipped:
                held.append(row)
                continue
            if shipped.pop(cid) != path.stem:
                raise ValueError(f"Published card {cid} is in the wrong cached set")
            keep.append(row)
        if keep:
            pull.atomic_write_json(work / path.name, keep)
        if held:
            deferred[path.name] = held
    if shipped:
        raise ValueError(f"Builder cache lacks {len(shipped)} signed cards, including {sorted(shipped)[:5]}")
    pull.atomic_write_json(state / "held.json", deferred)
    pull.atomic_write_json(state / "missing-embeddings.json", missing)
    # Remaining signed gallery rows need metadata, not a replacement vector.
    pull.atomic_write_json(state / "gallery-only.json", gallery)
    print(f"{game}: {sum(map(len, deferred.values()))} unpublished cache rows held for retry, "
          f"{len(missing)} Pokémon embeddings to check")


def preserve_held(state: Path, next_cache: Path) -> None:
    """Retain unselected source records only in private state, never over a fresh pull."""
    for filename, held in json.loads((state / "held.json").read_bytes()).items():
        path = next_cache / filename
        rows = json.loads(path.read_bytes()) if path.is_file() else []
        current = {row["id"] for row in rows}
        rows.extend(row for row in held if row["id"] not in current)
        pull.atomic_write_json(path, rows)


def recover_images(root: Path, missing: dict, available: dict, registry: dict,
                   *, recovered_ids: list[str] | None = None) -> list[str]:
    """Add images only for signed DB rows. No catalog metadata or card IDs are edited."""
    client = pull.CachedHttpClient(
        pull.DEFAULT_API_BASE, root / "_http", retries=2, timeout_seconds=10,
        request_interval=0.1, offline=False, stale_fallback=False,
        allowed_hosts=pull.TCGDEX_ASSET_HOSTS | {pull.SCRYDEX_IMAGE_HOST},
    )
    recovered = set()
    for cid, image_base in available.items():
        card = missing[cid]
        sid = pull.validate_local_set_id(card["set_id"])
        _, alternate = pull.scrydex_image_candidates(
            cid, sid, card["number"], scrydex_aliases=registry.get("scrydex_aliases"),
        )
        fetched = client.fetch_verified_image(pull.image_candidates(image_base) + alternate, strict_decode=True)
        if fetched is None:
            print(f"Image unavailable for {cid}, retaining existing database entry")
            continue
        payload, _, ext = fetched
        folder = pull.find_set_directory(root, sid, card["set_name"]) / "images"
        folder.mkdir(parents=True, exist_ok=True)
        filename = Path(pull.card_filename(card)).with_suffix(ext)
        pull.atomic_write_bytes(folder / filename, payload)
        recovered.add(sid)
        if recovered_ids is not None:
            recovered_ids.append(cid)
    return sorted(recovered)


def verify_repairs(baseline: Path, release: Path, reused: set[str], recovered: set[str]) -> None:
    """Require every selected metadata repair and decoded image to land exactly once."""
    from verify_content_release import exact_id_from_gallery_id, load_ids

    def inventory(folder):
        with closing(sqlite3.connect((folder / "cards.db").resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            cards = {row[0] for row in db.execute("SELECT id FROM cards")}
        rows = load_ids(folder / "master_index_v3_ids.txt")
        ids = {exact_id_from_gallery_id(row) for row in rows}
        if len(ids) != len(rows):
            raise ValueError("Duplicate Pokémon gallery identity")
        return cards, ids, rows

    old_cards, old_ids, old_rows = inventory(baseline)
    cards, ids, rows = inventory(release)
    if rows[:len(old_rows)] != old_rows:
        raise ValueError("Existing Pokémon gallery order changed")
    if not reused <= (old_ids - old_cards) or not recovered <= (old_cards - old_ids):
        raise ValueError("Repair request does not match signed baseline gaps")
    gaps = (reused | recovered) - (cards & ids)
    if gaps:
        raise ValueError(f"Missing Pokémon repairs: {sorted(gaps)}")
    print(f"Verified {len(reused)} database repairs and {len(recovered)} recovered Pokémon fronts")
