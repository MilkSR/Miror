#!/usr/bin/env python3
"""Strictly fill-only on-build catalog metadata enrichment for Miror content packs.

Guarantees:
  - ONLY fills empty/missing values (`not _has_value(existing) and _has_value(incoming)`).
  - NEVER overwrites any populated value (zero scalar corrections).
  - NEVER modifies canonical `id`, `set.id`, or `number`.
  - NEVER adds or removes cards.
  - Atomic JSON writes via `pull_tcgdex_set.atomic_write_json`.
"""

from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import detect_upstream_updates as detector  # noqa: E402
import pull_mtg_scryfall as mtg_puller  # noqa: E402
import pull_tcgdex_set as tcgdex_puller  # noqa: E402

TCGDEX_REPO_URL = "https://github.com/tcgdex/cards-database.git"
DEFAULT_MAX_URL_PROBES = 250


class EnrichmentError(RuntimeError):
    """Fail-closed catalog enrichment error."""


def _has_value(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return value is True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) > 0
    return True


def _fill_field(record: dict[str, Any], key: str, incoming: Any) -> bool:
    if _has_value(record.get(key)) or not _has_value(incoming):
        return False
    record[key] = incoming
    return True


def _load_tcgdex_ts_reader():
    candidates = [
        SCRIPT_DIR.parents[1] / ".github" / "scripts",
        SCRIPT_DIR / "miror_web_mirror" / ".github" / "scripts",
    ]
    for cand in candidates:
        if (cand / "sync_web_prices.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            import sync_web_prices  # type: ignore
            return sync_web_prices
    raise EnrichmentError("Could not locate sync_web_prices.py for safe TCGdex TS parsing")


def _clone_tcgdex_repo(dest: Path) -> Path:
    subprocess.run(
        ["git", "clone", "--depth=1", "--filter=blob:none", "--sparse", TCGDEX_REPO_URL, str(dest)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    subprocess.run(
        ["git", "-C", str(dest), "sparse-checkout", "set", "data"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    return dest


def _extract_tcgdex_name(raw_name: Any) -> str:
    if isinstance(raw_name, Mapping):
        return str(raw_name.get("en") or "")
    return str(raw_name or "")


def _extract_tcgdex_text(raw: Any) -> str:
    if isinstance(raw, Mapping):
        return str(raw.get("en") or "")
    return str(raw or "")


def _series_id_for_card_path(card_ts: Path, reader: Any) -> str:
    # Layout: <repo>/data/<Series>/<set_file_stem>/<local_id>.ts
    try:
        series_dir = card_ts.parent.parent
        series_ts = series_dir.parent / f"{series_dir.name}.ts"
        if series_ts.is_file():
            sid = reader.read_data(series_ts).get("id")
            if isinstance(sid, str) and sid.strip():
                return sid.strip()
        return series_dir.name
    except Exception:
        return ""


def _remote_set_id_for_card_path(card_ts: Path, reader: Any) -> str:
    try:
        set_ts = card_ts.parent.parent / f"{card_ts.parent.name}.ts"
        if set_ts.is_file():
            sid = reader.read_data(set_ts).get("id")
            if isinstance(sid, str) and sid.strip():
                return sid.strip()
    except Exception:
        pass
    return card_ts.parent.name


def enrich_pokemon_catalog(
    *,
    cache_dir: Path,
    registry_path: Path | None = None,
    tcgdex_repo: Path | None = None,
    skip_sets: Sequence[str] = (),
    probe_missing_urls: bool = False,
    max_url_probes: int = DEFAULT_MAX_URL_PROBES,
    image_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    if not cache_dir.is_dir():
        raise EnrichmentError(f"cache_dir does not exist: {cache_dir}")
    registry = (
        tcgdex_puller.load_pack_registry(registry_path)
        if registry_path and registry_path.is_file()
        else {"set_id_map": {}, "deck_set_abbrev_map": {}}
    )
    set_id_map = dict(registry.get("set_id_map") or {})
    deck_abbrev_map = dict(registry.get("deck_set_abbrev_map") or {})
    skip = {str(s).strip().lower() for s in skip_sets if str(s).strip()}
    reader = _load_tcgdex_ts_reader()
    probe = image_probe if image_probe is not None else detector.default_image_probe

    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    try:
        if tcgdex_repo is not None and tcgdex_repo.is_dir():
            repo_root = tcgdex_repo
        else:
            temp_dir = tempfile.TemporaryDirectory(prefix="tcgdex-enrich-")
            repo_root = _clone_tcgdex_repo(Path(temp_dir.name) / "cards-database")

        paths = reader.remote_paths(repo_root)
        sets_enriched = 0
        cards_enriched = 0
        urls_backfilled = 0
        fields_filled: dict[str, int] = collections.Counter()
        url_probes_used = 0

        for cache_path in sorted(cache_dir.glob("*.json")):
            local_set_id = cache_path.stem
            if local_set_id.lower() in skip:
                continue
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(payload, list):
                continue

            modified = False
            set_had_enrichment = False
            curated_abbrev = str(deck_abbrev_map.get(local_set_id) or "").strip()

            for card in payload:
                if not isinstance(card, dict):
                    continue
                cid = str(card.get("id") or "")
                if not cid:
                    continue
                card_changed = False

                # Curated deck abbreviation fill
                if curated_abbrev:
                    set_obj = card.get("set")
                    if isinstance(set_obj, dict) and _fill_field(set_obj, "ptcgoCode", curated_abbrev):
                        fields_filled["set.ptcgoCode"] += 1
                        card_changed = True

                cpath = reader.card_path(cid, set_id_map, paths)
                if cpath is not None and cpath.is_file():
                    raw = reader.read_data(cpath)
                    local_name = reader.name_key(str(card.get("name") or ""))
                    remote_name = reader.name_key(_extract_tcgdex_name(raw.get("name")))
                    if local_name and remote_name and local_name == remote_name:
                        for dest_key, src_key in (
                            ("artist", "illustrator"),
                            ("rarity", "rarity"),
                        ):
                            val = _extract_tcgdex_text(raw.get(src_key))
                            if _fill_field(card, dest_key, val):
                                fields_filled[dest_key] += 1
                                card_changed = True
                        hp_raw = raw.get("hp")
                        if hp_raw is not None and _fill_field(card, "hp", str(hp_raw)):
                            fields_filled["hp"] += 1
                            card_changed = True
                        for dest_key, src_key in (
                            ("flavorText", "description"),
                            ("evolvesFrom", "evolveFrom"),
                        ):
                            val = _extract_tcgdex_text(raw.get(src_key))
                            if _fill_field(card, dest_key, val):
                                fields_filled[dest_key] += 1
                                card_changed = True

                        # Optional HTTP-verified display URL backfill when BOTH small & large are empty.
                        if probe_missing_urls and url_probes_used < max_url_probes:
                            imgs = card.get("images")
                            if not isinstance(imgs, dict):
                                imgs = {}
                                card["images"] = imgs
                            if not _has_value(imgs.get("small")) and not _has_value(imgs.get("large")):
                                serie_id = _series_id_for_card_path(cpath, reader)
                                remote_set_id = _remote_set_id_for_card_path(cpath, reader)
                                raw_local_id = cpath.stem
                                if serie_id and remote_set_id and raw_local_id:
                                    base = (
                                        "https://assets.tcgdex.net/en/"
                                        f"{urllib.parse.quote(serie_id, safe='')}/"
                                        f"{urllib.parse.quote(remote_set_id, safe='')}/"
                                        f"{urllib.parse.quote(raw_local_id, safe='')}"
                                    )
                                    low_url = f"{base}/low.png"
                                    high_url = f"{base}/high.png"
                                    url_probes_used += 1
                                    if probe(low_url) and probe(high_url):
                                        imgs["small"] = low_url
                                        imgs["large"] = high_url
                                        urls_backfilled += 1
                                        fields_filled["images.small"] += 1
                                        fields_filled["images.large"] += 1
                                        card_changed = True

                if card_changed:
                    cards_enriched += 1
                    modified = True
                    set_had_enrichment = True

            if modified:
                tcgdex_puller.atomic_write_json(cache_path, payload)
            if set_had_enrichment:
                sets_enriched += 1

        return {
            "game": "pokemon",
            "sets_enriched": sets_enriched,
            "cards_enriched": cards_enriched,
            "urls_backfilled": urls_backfilled,
            "url_probes_used": url_probes_used,
            "fields_filled": dict(sorted(fields_filled.items())),
        }
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def enrich_mtg_catalog(
    *,
    cache_dir: Path,
    bulk_jsonl: Path,
    skip_sets: Sequence[str] = (),
) -> dict[str, Any]:
    if not cache_dir.is_dir():
        raise EnrichmentError(f"cache_dir does not exist: {cache_dir}")
    if not bulk_jsonl.is_file():
        raise EnrichmentError(f"bulk_jsonl does not exist: {bulk_jsonl}")
    skip = {str(s).strip().lower() for s in skip_sets if str(s).strip()}

    # Load index of existing card IDs per set file so we only retain matching bulk records.
    needed_ids_by_set: dict[str, set[str]] = {}
    payloads: dict[str, list[dict[str, Any]]] = {}
    for cache_path in sorted(cache_dir.glob("*.json")):
        set_code = cache_path.stem.lower()
        if set_code in skip:
            continue
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            continue
        ids = {str(c.get("id") or "") for c in payload if isinstance(c, Mapping) and c.get("id")}
        if ids:
            needed_ids_by_set[set_code] = ids
            payloads[set_code] = payload

    incoming_by_id: dict[str, dict[str, Any]] = {}
    for raw in mtg_puller.iter_bulk_cards(bulk_jsonl):
        if raw.get("digital") or "paper" not in (raw.get("games") or []):
            continue
        if raw.get("lang") != "en":
            continue
        sc = str(raw.get("set") or "").strip().lower()
        needed = needed_ids_by_set.get(sc)
        if not needed:
            continue
        cnum = mtg_puller.normalize_mtg_collector_number(raw.get("collector_number"))
        cid = f"mtg:{sc}-{cnum}"
        if cid in needed:
            incoming_by_id[cid] = raw

    sets_enriched = 0
    cards_enriched = 0
    urls_backfilled = 0
    fields_filled: dict[str, int] = collections.Counter()

    for set_code in sorted(payloads):
        payload = payloads[set_code]
        modified = False
        set_had_enrichment = False
        for card in payload:
            if not isinstance(card, dict):
                continue
            cid = str(card.get("id") or "")
            raw = incoming_by_id.get(cid)
            if raw is None:
                continue
            card_changed = False

            faces = raw.get("card_faces") if isinstance(raw.get("card_faces"), list) else []
            first_face = faces[0] if faces and isinstance(faces[0], Mapping) else {}

            oracle_text = raw.get("oracle_text")
            if not oracle_text and faces:
                face_texts = [
                    str(f.get("oracle_text") or "").strip()
                    for f in faces
                    if isinstance(f, Mapping) and str(f.get("oracle_text") or "").strip()
                ]
                oracle_text = "\n//\n".join(face_texts) if face_texts else None

            mana_cost = raw.get("mana_cost")
            if (mana_cost is None or mana_cost == "") and faces:
                face_costs = [
                    str(f.get("mana_cost") or "").strip()
                    for f in faces
                    if isinstance(f, Mapping) and str(f.get("mana_cost") or "").strip()
                ]
                mana_cost = " // ".join(face_costs) if face_costs else None
            if mana_cost == "":
                mana_cost = None

            artist = raw.get("artist") or first_face.get("artist")
            flavor_text = raw.get("flavor_text") or first_face.get("flavor_text")
            flavor_name = raw.get("flavor_name") or first_face.get("flavor_name")
            oracle_id = raw.get("oracle_id") or first_face.get("oracle_id")
            illustration_id = raw.get("illustration_id") or first_face.get("illustration_id")
            tcg_id = str(raw["tcgplayer_id"]) if raw.get("tcgplayer_id") is not None else None
            tcg_etched_id = str(raw["tcgplayer_etched_id"]) if raw.get("tcgplayer_etched_id") is not None else None

            converted = {
                "artist": artist,
                "flavorText": flavor_text,
                "flavorName": str(flavor_name).strip() if flavor_name else None,
                "oracleId": str(oracle_id).strip().lower() if oracle_id else None,
                "illustrationId": str(illustration_id).strip().lower() if illustration_id else None,
                "oracleText": oracle_text,
                "manaCost": mana_cost,
                "tcgplayerProductId": tcg_id or tcg_etched_id,
                "tcgplayerEtchedProductId": tcg_etched_id,
                "cardmarketProductId": str(raw["cardmarket_id"]) if raw.get("cardmarket_id") is not None else None,
                "keywords": raw.get("keywords"),
                "producedMana": raw.get("produced_mana"),
                "edhrecRank": int(raw["edhrec_rank"]) if isinstance(raw.get("edhrec_rank"), int) and raw["edhrec_rank"] > 0 else None,
            }
            for key, val in converted.items():
                if _fill_field(card, key, val):
                    fields_filled[key] += 1
                    card_changed = True

            # Blank image URL backfill only when image_status is not missing/placeholder
            # and the URL is a non-placeholder allowlisted Scryfall CDN URL.
            def _valid_scryfall_img(url_val: Any) -> str | None:
                if not isinstance(url_val, str) or not url_val.strip():
                    return None
                cleaned = url_val.strip()
                if "placeholder" in cleaned.lower():
                    return None
                try:
                    return mtg_puller.validate_scryfall_https_url(
                        cleaned,
                        mtg_puller.SCRYFALL_CDN_ALLOWED_HOSTS,
                    )
                except mtg_puller.MtgPullError:
                    return None

            img_status = str(raw.get("image_status") or "").strip().lower()
            if img_status not in {"missing", "placeholder"}:
                uris = raw.get("image_uris") if isinstance(raw.get("image_uris"), Mapping) else None
                if uris is None and first_face:
                    f_uris = first_face.get("image_uris")
                    if isinstance(f_uris, Mapping):
                        uris = f_uris
                if uris:
                    imgs = card.get("images")
                    if not isinstance(imgs, dict):
                        imgs = {}
                        card["images"] = imgs
                    small_url = _valid_scryfall_img(uris.get("small")) or _valid_scryfall_img(uris.get("normal"))
                    large_url = _valid_scryfall_img(uris.get("large")) or _valid_scryfall_img(uris.get("normal"))
                    if _fill_field(imgs, "small", small_url):
                        fields_filled["images.small"] += 1
                        urls_backfilled += 1
                        card_changed = True
                    if _fill_field(imgs, "large", large_url):
                        fields_filled["images.large"] += 1
                        card_changed = True

            if card_changed:
                cards_enriched += 1
                modified = True
                set_had_enrichment = True

        if modified:
            tcgdex_puller.atomic_write_json(cache_dir / f"{set_code}.json", payload)
        if set_had_enrichment:
            sets_enriched += 1

    return {
        "game": "mtg",
        "sets_enriched": sets_enriched,
        "cards_enriched": cards_enriched,
        "urls_backfilled": urls_backfilled,
        "fields_filled": dict(sorted(fields_filled.items())),
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Strictly fill-only on-build catalog metadata enrichment.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--game", required=True, choices=("pokemon", "mtg"))
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--registry", type=Path, default=None)
    parser.add_argument("--tcgdex-repo", type=Path, default=None)
    parser.add_argument("--bulk-jsonl", type=Path, default=None)
    parser.add_argument("--skip-set", action="append", default=[])
    parser.add_argument("--probe-missing-urls", action="store_true")
    parser.add_argument("--max-url-probes", type=int, default=DEFAULT_MAX_URL_PROBES)
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.game == "pokemon":
            summary = enrich_pokemon_catalog(
                cache_dir=args.cache_dir,
                registry_path=args.registry,
                tcgdex_repo=args.tcgdex_repo,
                skip_sets=args.skip_set,
                probe_missing_urls=args.probe_missing_urls,
                max_url_probes=max(0, args.max_url_probes),
            )
        else:
            if args.bulk_jsonl is None:
                raise EnrichmentError("--bulk-jsonl is required for --game mtg")
            summary = enrich_mtg_catalog(
                cache_dir=args.cache_dir,
                bulk_jsonl=args.bulk_jsonl,
                skip_sets=args.skip_set,
            )
        text = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        return 0
    except (EnrichmentError, OSError, ValueError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
        print(f"ENRICHMENT ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
