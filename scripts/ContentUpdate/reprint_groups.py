"""Deterministic catalog-backed reprint, functional-card, and artwork grouping for Miror cards.db.

Adds and populates the sidecar SQLite table `card_reprint_groups` without altering
Room-managed tables (`cards`, `user_collections`) or `PRAGMA user_version` (6).

Supports both Pokemon (TCGdex 1999 through modern SV/ME/30thc) and Magic: The Gathering
(Scryfall full schema including multi-face `card_faces[*].illustration_id`, `oracle_id`,
`flavor_name` reskins, Universes Beyond, Etched/Surge/Textured foils, and retro frames).

Three relationship tiers:
  1. `artwork_group_key`    — exact shared illustration/painting
  2. `functional_group_key` — exact playable card (rules identity / MTG `oracle_id`)
  3. `reprint_group_key`    — complete card-name family (errata/subtitle-folded / MTG `oracle_id`)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

TABLE_NAME = "card_reprint_groups"
ARTWORK_FEATURE_PREPROCESS_VERSION = 2
_ALLOWED_REMOTE_IMAGE_HOSTS = frozenset({"assets.tcgdex.net", "images.scrydex.com"})
_REMOTE_IMAGE_TIMEOUT_SECONDS = 10
_REMOTE_IMAGE_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_VERIFIED_SEEDS_PATH = (
    Path(__file__).resolve().parent / "data" / "pokemon_verified_artwork_seeds.tsv"
)

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS card_reprint_groups (
    card_id TEXT PRIMARY KEY,
    reprint_group_key TEXT NOT NULL,
    functional_group_key TEXT,
    artwork_group_key TEXT,
    set_id TEXT,
    release_year INTEGER,
    frame_badge TEXT,
    stamp_badges TEXT
);
CREATE INDEX IF NOT EXISTS idx_card_reprint_groups_reprint
    ON card_reprint_groups(reprint_group_key);
CREATE INDEX IF NOT EXISTS idx_card_reprint_groups_functional
    ON card_reprint_groups(functional_group_key);
CREATE INDEX IF NOT EXISTS idx_card_reprint_groups_artwork
    ON card_reprint_groups(artwork_group_key);
"""

_MTG_THE_LIST_SETS = frozenset({"plst", "plist"})
_MTG_MYSTERY_SETS = frozenset({"mb1", "mb2", "cmb1", "cmb2", "fmb1"})
_POKEMON_NO_FIRST_ED_SETS = frozenset({"base4", "base6", "si1"})
_POKEMON_RETRO_REPRINT_SETS = frozenset(
    {"dp7", "pl1", "pl2", "pl3", "pl4", "xy12", "cel25c", "30thc"}
)
_CEL25_FULL_ART_IDS = frozenset({"cel25-5", "cel25-25"})
_POKEMON_PROMO_SETS = frozenset(
    {"basep", "np", "dpp", "hsp", "bwp", "xyp", "smp", "swshp", "svp", "mep", "bp"}
)
_FULL_ART_RARITIES = frozenset({
    "ultra rare",
    "illustration rare",
    "special illustration rare",
    "hyper rare",
    "rare ultra",
    "rare secret",
    "rare rainbow",
    "shiny ultra rare",
    "rare shiny gx",
    "rare shiny",
    "amazing rare",
    "double rare",
    "secret rare",
})
_STRICT_FULL_ART_RARITIES = frozenset({
    "ultra rare",
    "illustration rare",
    "special illustration rare",
    "hyper rare",
    "rare ultra",
    "rare secret",
    "rare rainbow",
    "shiny ultra rare",
})

_WHITESPACE_RE = re.compile(r"\s+")
_LEADING_INT_RE = re.compile(r"(\d+)")
_ECARD_H_NUMBER_RE = re.compile(r"^H\d+$", re.IGNORECASE)
_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_NAME_BLOCK_SUFFIX_TOKENS = frozenset({
    "ex", "gx", "v", "vmax", "vstar", "break", "delta", "prism", "star",
    "lv", "x", "lv.x", "gl", "c", "fb", "sp", "g", "4", "e4", "legend", "prime",
})
_NON_ALNUM_SPACE_RE = re.compile(r"[^a-z0-9' ]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_ARTIST_SPLIT_RE = re.compile(r"[+,/&]")
_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]+")

_POKEMON_ERRATA_MAP = {
    "imposter professor oak": "impostor professor oak",
    "imposter oak's revenge": "impostor oak's revenge",
}
_ATTACK_TYPO_MAP = {
    "pinmissle": "pinmissile",
    "minimized": "minimize",
    "honeclawsscratch": "honeclaws,scratch",
    "hydropump": "hydropump",
    "psychicfang": "psychicfangs",
    "fastenclaw": "fastenclaws",
    "sootingscent": "soothingscent",
}
_DIGITS_ONLY_RE = re.compile(r"[^0-9]+")
_SUPPORTER_SUBTITLE_BASES = (
    "boss's orders",
    "professor's research",
)

# Multi-scale art-only window calibration (192x264)
_ART_W = 192
_ART_H = 264
_REGULAR_ART_BOX = (0.15, 0.14, 0.85, 0.44)
_FULL_ART_BOX = (0.14, 0.16, 0.86, 0.70)
_ART_SCALES = (0.86, 0.93, 1.0, 1.08, 1.16)
_ART_DYS = (-12, -6, 0, 6, 12)
_ART_DXS = (-6, 0, 6)

E38_VISUAL_TWIN_MIN = 0.88
E38_TRAINER_ARTIST_MIN = 0.85
PIXEL_PKM_ARTIST_COMB_MIN = 0.31
PIXEL_PKM_ARTIST_EDGE_MIN = 0.30
PIXEL_TRAINER_ARTIST_COMB_MIN = 0.48
PIXEL_CROSS_TIER_COMB_MIN = 0.50
PIXEL_CROSS_TIER_EDGE_MIN = 0.42
PIXEL_RELAXED_SAME_TIER_COMB_MIN = 0.41
PIXEL_RELAXED_SAME_TIER_EDGE_MIN = 0.41
PIXEL_HOLO_INVERT_EDGE_MIN = 0.50
PIXEL_ARTIST_TYPO_COMB_MIN = 0.90
PIXEL_ARTIST_TYPO_EDGE_MIN = 0.86
E38_ARTIST_TYPO_OVERRIDE_MIN = 0.93
PIXEL_MISSING_ARTIST_COMB_MIN = 0.72
PIXEL_MISSING_ARTIST_EDGE_MIN = 0.68


def artist_tokens(raw: str | None) -> frozenset[str]:
    """Normalize co-illustrators, Kanji suffixes, and studio names into matchable tokens."""
    if not raw:
        return frozenset()
    text = unicodedata.normalize("NFKC", str(raw)).lower()
    text = _NON_ASCII_RE.sub(" ", text)
    out: set[str] = set()
    for part in _ARTIST_SPLIT_RE.split(text):
        cleaned = _WHITESPACE_RE.sub(" ", part).strip()
        if not cleaned:
            continue
        out.add(cleaned)
        if cleaned.startswith("planeta "):
            out.add("planeta")
    return frozenset(out)


def artists_compatible(a_raw: str | None, b_raw: str | None) -> bool:
    """True when either artist is missing or they share at least one normalized artist/studio token."""
    ta = artist_tokens(a_raw)
    tb = artist_tokens(b_raw)
    if not ta or not tb:
        return True
    return bool(ta & tb)


def normalize_pokemon_name_block(canon_name: str, supertype: str | None = None) -> str:
    """Blocking key that strips trailing mechanic suffixes while keeping owner/form prefixes."""
    st = normalize_text(supertype)
    if st in ("trainer", "energy"):
        return canonicalize_trainer_or_energy_base(canon_name, supertype)
    tokens = canon_name.split()
    while len(tokens) > 1 and tokens[-1] in _NAME_BLOCK_SUFFIX_TOKENS:
        tokens.pop()
    return " ".join(tokens)


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).strip().lower()
    return _WHITESPACE_RE.sub(" ", text)


def _fold_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def canonicalize_pokemon_card_name(name: str | None, supertype: str | None = None) -> str:
    """Normalize Pokemon card names across eras, symbols, hyphens, accents, and known errata."""
    if not name:
        return ""
    text = unicodedata.normalize("NFKC", str(name)).strip().lower()
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    text = text.replace("δ", " delta ")
    text = text.replace("◇", " prism ")
    text = text.replace("☆", " star ").replace("★", " star ")
    text = text.replace("♀", " f").replace("♂", " m")
    text = _fold_accents(text)
    # Normalize "-EX" / "-GX" / "-V" / "-VMAX" / "-VSTAR" / "-BREAK" / "-FB" / "-SP" etc.
    # so "Charizard-EX" and "Charizard ex" align cleanly under the same card-name family.
    text = re.sub(r"-(ex|gx|v|vmax|vstar|break)\b", r" \1", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if text in _POKEMON_ERRATA_MAP:
        text = _POKEMON_ERRATA_MAP[text]
    return text


def canonicalize_trainer_or_energy_base(canon_name: str, supertype: str | None) -> str:
    """Strip Supporter parenthetical subtitles and 'basic ' energy prefix for functional grouping."""
    st = normalize_text(supertype)
    base = canon_name
    if st == "trainer" or any(base.startswith(prefix) for prefix in _SUPPORTER_SUBTITLE_BASES):
        stripped = _TRAILING_PAREN_RE.sub("", base).strip()
        if stripped:
            base = stripped
        base = _POKEMON_ERRATA_MAP.get(base, base)
    elif st == "energy":
        base = re.sub(r"^basic\s+", "", base).strip()
    return base


def _compact_token(value: str | None) -> str:
    if not value:
        return ""
    return _NON_ALNUM_RE.sub("", _fold_accents(unicodedata.normalize("NFKC", str(value)).lower()))


def _normalize_attack_token(name: str | None) -> str:
    token = _compact_token(name)
    return _ATTACK_TYPO_MAP.get(token, token)


def _merge_cache_row(row: Mapping[str, Any], cache_card: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not cache_card:
        return row
    merged = dict(row)
    for field in ("supertype", "subtypes", "hp", "types", "abilities", "attacks", "rarity", "artist", "number"):
        if merged.get(field) is None and cache_card.get(field) is not None:
            merged[field] = cache_card.get(field)
    if merged.get("printedTotal") is None and merged.get("printed_total") is None:
        set_obj = cache_card.get("set")
        if isinstance(set_obj, Mapping) and set_obj.get("printedTotal") is not None:
            merged["printedTotal"] = set_obj.get("printedTotal")
    if not merged.get("releaseDate") and not merged.get("release_date"):
        set_obj = cache_card.get("set")
        if isinstance(set_obj, Mapping) and set_obj.get("releaseDate"):
            merged["releaseDate"] = set_obj.get("releaseDate")
    return merged


def _extract_abilities_attacks(row: Mapping[str, Any]) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    raw_abils = row.get("abilities")
    raw_atks = row.get("attacks")
    if isinstance(raw_abils, str):
        try:
            raw_abils = json.loads(raw_abils)
        except ValueError:
            raw_abils = None
    if isinstance(raw_atks, str):
        try:
            raw_atks = json.loads(raw_atks)
        except ValueError:
            raw_atks = None
    abils = [a for a in (raw_abils or []) if isinstance(a, Mapping)]
    atks = [a for a in (raw_atks or []) if isinstance(a, Mapping)]
    return abils, atks


def compute_pokemon_functional_key(row: Mapping[str, Any]) -> str:
    """Compute functional playable-card identity (`oracle_id` equivalent for Pokemon).

    Unites Double Rare / Ultra Rare / IR / SIR / Hyper Rare Gold / Shiny / Promo
    printings of the exact same playable card while separating different eras' cards
    that merely share a Pokemon species name.
    """
    card_id = str(row.get("id") or row.get("card_id") or "").strip()
    supertype = normalize_text(str(row.get("supertype") or ""))
    canon_name = canonicalize_pokemon_card_name(row.get("name"), supertype)
    if not canon_name:
        return f"pkm:func:id:{card_id}"
    if supertype == "trainer":
        base = canonicalize_trainer_or_energy_base(canon_name, supertype)
        return f"pkm:func:trainer:{base}"
    if supertype == "energy":
        base = canonicalize_trainer_or_energy_base(canon_name, supertype)
        return f"pkm:func:energy:{base}"

    abils, atks = _extract_abilities_attacks(row)
    hp = normalize_text(str(row.get("hp") or "")) if row.get("hp") is not None else ""
    has_rules = bool(hp or abils or atks)
    if has_rules:
        ab_sig = ",".join(sorted(_normalize_attack_token(a.get("name")) for a in abils if a.get("name")))
        atk_sig = ",".join(
            sorted(
                f"{_normalize_attack_token(a.get('name'))}:{_DIGITS_ONLY_RE.sub('', str(a.get('damage') or ''))}"
                for a in atks
                if a.get("name")
            )
        )
        return f"pkm:func:pkm:{canon_name}|hp={hp}|ab={ab_sig}|atk={atk_sig}"
    return f"pkm:name:{canon_name}"


def compute_pokemon_rules_lineage(row: Mapping[str, Any]) -> str:
    """Relaxed rules lineage for artwork-family blocking (ignores HP/damage & minor typos).

    Aligns retro homage reprints (e.g. Base Set -> XY12 Evolutions Charizard where
    HP/damage were scaled up) and 1-char upstream typos (`Pin Missle`, `Minimized`).
    """
    card_id = str(row.get("id") or row.get("card_id") or "").strip()
    supertype = normalize_text(str(row.get("supertype") or ""))
    canon_name = canonicalize_pokemon_card_name(row.get("name"), supertype)
    if not canon_name:
        return f"id:{card_id}"
    if supertype == "trainer":
        return f"trainer:{canonicalize_trainer_or_energy_base(canon_name, supertype)}"
    if supertype == "energy":
        return f"energy:{canonicalize_trainer_or_energy_base(canon_name, supertype)}"

    abils, atks = _extract_abilities_attacks(row)
    if not abils and not atks:
        return f"pkm:{canon_name}"
    ab_sig = ",".join(sorted(_normalize_attack_token(a.get("name")) for a in abils if a.get("name")))
    # Expand known concatenated attack typo ("honeclawsscratch" -> ["honeclaws", "scratch"])
    atk_tokens: list[str] = []
    for a in atks:
        tok = _normalize_attack_token(a.get("name"))
        if not tok:
            continue
        if "," in tok:
            atk_tokens.extend(t for t in tok.split(",") if t)
        else:
            atk_tokens.append(tok)
    atk_sig = ",".join(sorted(atk_tokens))
    return f"pkm:{canon_name}|ab={ab_sig}|atk={atk_sig}"


def parse_release_year(release_date: str | None) -> int | None:
    if not release_date:
        return None
    head = str(release_date).strip()[:4]
    if len(head) == 4 and head.isdigit():
        return int(head)
    return None


def _parse_leading_int(value: str | None) -> int | None:
    if not value:
        return None
    match = _LEADING_INT_RE.search(str(value))
    return int(match.group(1)) if match else None


def _parse_printed_total(row: Mapping[str, Any]) -> int | None:
    raw = row.get("printedTotal")
    if raw is None:
        raw = row.get("printed_total")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _is_secret_number(row: Mapping[str, Any]) -> bool:
    number_val = _parse_leading_int(row.get("number"))
    printed_total = _parse_printed_total(row)
    return number_val is not None and printed_total is not None and printed_total > 0 and number_val > printed_total


def _is_holo_rarity(rarity: str | None) -> bool:
    return "holo" in normalize_text(rarity)


def _is_plain_rarity(rarity: str | None) -> bool:
    return normalize_text(rarity) in {"common", "uncommon", "rare"}


def is_modern_full_art(
    row: Mapping[str, Any],
    set_id: str | None = None,
    release_year: int | None = None,
) -> bool:
    """True for modern Full-Art / VMAX / VSTAR / Ultra / IR / SIR / Hyper Rare cards.

    Pre-2011 secret-numbered cards (e.g. Neo Shining Magikarp #66/64, Shining Celebi #106/105,
    Aquapolis Crystal Lugia #149/147) use classic framed boxes unless they are LEGEND cards.
    Retro reprint sets (`cel25c`, `30thc`) keep their per-card tier unblocked via cross-tier matching.
    """
    cid = normalize_text(str(row.get("id") or row.get("card_id") or ""))
    if cid in _CEL25_FULL_ART_IDS:
        return True
    eff_set = normalize_text(set_id if set_id is not None else str(row.get("setId") or row.get("set_id") or ""))
    year = release_year if release_year is not None else parse_release_year(row.get("releaseDate") or row.get("release_date"))
    canon_name = canonicalize_pokemon_card_name(row.get("name"), row.get("supertype"))
    subtypes = normalize_text(str(row.get("subtypes") or ""))
    rarity = normalize_text(row.get("rarity"))

    if eff_set in _POKEMON_RETRO_REPRINT_SETS:
        return False
    if year is not None and year < 2011 and "legend" not in subtypes and not canon_name.endswith(" legend"):
        return False
    if "vmax" in rarity or "vstar" in rarity or "vmax" in subtypes or "vstar" in subtypes:
        return True
    if canon_name.endswith(" vmax") or canon_name.endswith(" vstar"):
        return True
    if eff_set.endswith("tg") or eff_set.endswith("gg"):
        return True
    if _is_secret_number(row):
        return True
    if rarity in _STRICT_FULL_ART_RARITIES:
        return True
    return False


def pokemon_finish_palette(
    row: Mapping[str, Any],
    set_id: str | None = None,
    release_year: int | None = None,
) -> str:
    """Classify visual finish palette so Rainbow / Gold / Shiny / BW-monochrome never merge with standard."""
    cid = normalize_text(str(row.get("id") or row.get("card_id") or ""))
    eff_set = normalize_text(set_id if set_id is not None else str(row.get("setId") or row.get("set_id") or ""))
    if not eff_set and "-" in cid:
        eff_set = normalize_text(cid.split("-", 1)[0])
    year = release_year if release_year is not None else parse_release_year(row.get("releaseDate") or row.get("release_date"))
    rar = normalize_text(row.get("rarity"))
    if "rainbow" in rar:
        return "rainbow"
    if "shiny" in rar or eff_set in {"sma", "swsh45sv"}:
        return "shiny"
    if rar == "black white rare":
        return "monochrome_bw"
    if rar in {"hyper rare", "mega hyper rare"} or cid == "cel25-25":
        return "gold_secret"
    if rar == "rare secret" and year is not None and year >= 2011 and eff_set not in {"xy12"}:
        return "gold_secret"
    return "standard"


def pokemon_types_set(row: Mapping[str, Any]) -> frozenset[str]:
    """Parse Pokemon energy `types` from list, JSON array string, or comma-separated string."""
    raw = row.get("types")
    if raw is None:
        return frozenset()
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return frozenset()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, list):
                return frozenset(normalize_text(str(t)) for t in parsed if t and normalize_text(str(t)))
        return frozenset(normalize_text(t) for t in stripped.split(",") if normalize_text(t))
    if isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset(normalize_text(str(t)) for t in raw if t and normalize_text(str(t)))
    return frozenset()


def pokemon_types_compatible(
    row_a: Mapping[str, Any],
    row_b: Mapping[str, Any],
    *,
    set_a: str | None = None,
    set_b: str | None = None,
) -> bool:
    """Require exact energy-type match when both cards declare non-empty types.

    Allows upstream dual-type truncation only for exact anniversary reprint sets
    (`cel25c`, `30thc`) where a dual-type Delta Species card omits its secondary type
    (e.g. `30thc-3` Lightning vs `ex11-11` Lightning,Metal Metagross δ).
    """
    ta = pokemon_types_set(row_a)
    tb = pokemon_types_set(row_b)
    if ta and tb:
        if ta == tb:
            return True
        eff_a = normalize_text(set_a if set_a is not None else str(row_a.get("setId") or row_a.get("set_id") or ""))
        eff_b = normalize_text(set_b if set_b is not None else str(row_b.get("setId") or row_b.get("set_id") or ""))
        if (eff_a in {"cel25c", "30thc"} or eff_b in {"cel25c", "30thc"}) and (ta <= tb or tb <= ta):
            return True
        return False
    return True


def is_pokemon_promo(row: Mapping[str, Any], set_id: str) -> bool:
    if normalize_text(row.get("rarity")) == "promo":
        return True
    if set_id in _POKEMON_PROMO_SETS:
        return True
    return set_id.endswith("p") and set_id not in {"dp", "hp"}


def cross_tier_layout_compatible(
    row_a: Mapping[str, Any],
    row_b: Mapping[str, Any],
    set_a: str,
    set_b: str,
    fa_a: bool,
    fa_b: bool,
    supertype_a: str,
    supertype_b: str,
) -> bool:
    """Prevent non-promo full-art cards from merging with half-box regular cards."""
    if fa_a == fa_b:
        return True
    cid_a = normalize_text(str(row_a.get("id") or row_a.get("card_id") or ""))
    cid_b = normalize_text(str(row_b.get("id") or row_b.get("card_id") or ""))
    if cid_a in _CEL25_FULL_ART_IDS or cid_b in _CEL25_FULL_ART_IDS:
        return False
    if set_a in _POKEMON_RETRO_REPRINT_SETS or set_b in _POKEMON_RETRO_REPRINT_SETS:
        return True
    if is_pokemon_promo(row_a, set_a) or is_pokemon_promo(row_b, set_b):
        return True
    return False


def are_near_identical_eligible(
    row_a: Mapping[str, Any],
    row_b: Mapping[str, Any],
    *,
    set_a: str | None = None,
    set_b: str | None = None,
    year_a: int | None = None,
    year_b: int | None = None,
    fa_a: bool | None = None,
    fa_b: bool | None = None,
) -> bool:
    """True when two Pokemon cards share finish palette, energy types, and compatible layout tier."""
    cid_a = str(row_a.get("id") or row_a.get("card_id") or "")
    cid_b = str(row_b.get("id") or row_b.get("card_id") or "")
    eff_set_a = normalize_text(set_a if set_a is not None else str(row_a.get("setId") or row_a.get("set_id") or ""))
    if not eff_set_a and "-" in cid_a:
        eff_set_a = normalize_text(cid_a.split("-", 1)[0])
    eff_set_b = normalize_text(set_b if set_b is not None else str(row_b.get("setId") or row_b.get("set_id") or ""))
    if not eff_set_b and "-" in cid_b:
        eff_set_b = normalize_text(cid_b.split("-", 1)[0])
    eff_year_a = year_a if year_a is not None else parse_release_year(row_a.get("releaseDate") or row_a.get("release_date"))
    eff_year_b = year_b if year_b is not None else parse_release_year(row_b.get("releaseDate") or row_b.get("release_date"))
    eff_fa_a = fa_a if fa_a is not None else is_modern_full_art(row_a, eff_set_a, eff_year_a)
    eff_fa_b = fa_b if fa_b is not None else is_modern_full_art(row_b, eff_set_b, eff_year_b)
    st_a = normalize_text(str(row_a.get("supertype") or ""))
    st_b = normalize_text(str(row_b.get("supertype") or ""))

    if pokemon_finish_palette(row_a, eff_set_a, eff_year_a) != pokemon_finish_palette(row_b, eff_set_b, eff_year_b):
        return False
    if not pokemon_types_compatible(row_a, row_b, set_a=eff_set_a, set_b=eff_set_b):
        return False
    return cross_tier_layout_compatible(row_a, row_b, eff_set_a, eff_set_b, eff_fa_a, eff_fa_b, st_a, st_b)


def _parse_json_value(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        return json.loads(stripped)
    except (TypeError, ValueError):
        return None


def _parse_json_object(raw: Any) -> dict[str, Any]:
    parsed = _parse_json_value(raw)
    return parsed if isinstance(parsed, dict) else {}


def _iter_tokens(raw: Any) -> set[str]:
    parsed = _parse_json_value(raw) if isinstance(raw, str) and raw.strip().startswith("[") else raw
    if isinstance(parsed, (list, tuple, set)):
        return {
            normalize_text(str(item)).replace("_", "").replace("-", "").replace(" ", "")
            for item in parsed
            if item
        }
    if isinstance(parsed, str) and parsed.strip():
        return {
            normalize_text(part).replace("_", "").replace("-", "").replace(" ", "")
            for part in parsed.split(",")
            if part.strip()
        }
    return set()


def _detect_game(row: Mapping[str, Any]) -> str:
    explicit = normalize_text(str(row.get("gameId") or row.get("game_id") or row.get("game") or ""))
    if explicit in {"mtg", "magic"}:
        return "mtg"
    if explicit == "pokemon":
        return "pokemon"
    if (
        row.get("oracleId")
        or row.get("oracle_id")
        or row.get("illustrationId")
        or row.get("illustration_id")
        or row.get("cardFaces")
        or row.get("cardFacesJson")
        or row.get("card_faces")
    ):
        return "mtg"
    card_id = normalize_text(str(row.get("id") or row.get("card_id") or ""))
    if card_id.startswith("mtg:"):
        return "mtg"
    return "pokemon"


def _resolve_mtg_illustration_ids(row: Mapping[str, Any]) -> tuple[str | None, list[str]]:
    """Resolve illustration_id from top-level field or `card_faces[*].illustration_id`.

    Handles Transform DFC, Modal DFC, Reversible Secret Lair, Adventure, Split, Flip,
    and Meld cards where Scryfall leaves top-level `illustration_id` as null.
    """
    top = normalize_text(str(row.get("illustrationId") or row.get("illustration_id") or ""))
    face_ids: list[str] = []
    raw_faces = _parse_json_value(
        row.get("cardFaces") if row.get("cardFaces") is not None
        else (row.get("cardFacesJson") if row.get("cardFacesJson") is not None else row.get("card_faces"))
    )
    if isinstance(raw_faces, list):
        for face in raw_faces:
            if isinstance(face, Mapping):
                fid = normalize_text(str(face.get("illustrationId") or face.get("illustration_id") or ""))
                if fid and fid not in face_ids:
                    face_ids.append(fid)
    if top:
        return top, face_ids
    if face_ids:
        return face_ids[0], face_ids
    return None, []


def _mtg_frame_badge(row: Mapping[str, Any]) -> str:
    border = normalize_text(str(row.get("borderColor") or row.get("border_color") or ""))
    frame = normalize_text(str(row.get("frame") or ""))
    effects = _iter_tokens(row.get("frameEffects") if row.get("frameEffects") is not None else row.get("frame_effects"))
    promos = _iter_tokens(row.get("promoTypes") if row.get("promoTypes") is not None else row.get("promo_types"))
    finishes = _iter_tokens(row.get("finishes"))
    layout = normalize_text(str(row.get("layout") or ""))
    full_art_raw = row.get("fullArt") if row.get("fullArt") is not None else row.get("full_art")
    full_art = bool(int(full_art_raw)) if isinstance(full_art_raw, (int, float)) else bool(full_art_raw)

    if "borderless" in effects or border == "borderless":
        return "Borderless"
    if "extendedart" in effects:
        return "Extended Art"
    if "showcase" in effects:
        return "Showcase"
    if full_art:
        return "Full Art"
    if "etched" in finishes or "foiletched" in effects:
        return "Etched Foil"
    if border == "white":
        return "White Border"
    if border == "gold":
        return "Gold Border"
    if frame == "1993":
        return "Retro 1993"
    if frame == "1997":
        return "Retro 1997"
    if layout in {"transform", "modal_dfc", "reversible_card", "double_faced_token"}:
        return "Double-Faced"
    if layout in {"split", "adventure", "saga"}:
        return layout.title()
    if frame == "2003":
        return "Modern Frame"
    if frame == "2015":
        return "M15 Frame"
    if "inverted" in effects:
        return "Inverted Frame"
    if "universesbeyond" in promos or "universesbeyond" in effects:
        return "Universes Beyond"
    return "Standard Frame"


def _mtg_stamp_badges(row: Mapping[str, Any], set_id: str) -> list[str]:
    badges: list[str] = []

    def add(label: str) -> None:
        if label not in badges:
            badges.append(label)

    promos = _iter_tokens(row.get("promoTypes") if row.get("promoTypes") is not None else row.get("promo_types"))
    effects = _iter_tokens(row.get("frameEffects") if row.get("frameEffects") is not None else row.get("frame_effects"))
    finishes = _iter_tokens(row.get("finishes"))
    security_stamp = normalize_text(str(row.get("securityStamp") or row.get("security_stamp") or ""))
    flavor_name = normalize_text(str(row.get("flavorName") or row.get("flavor_name") or ""))
    name = normalize_text(str(row.get("name") or ""))

    if set_id in _MTG_THE_LIST_SETS or "thelist" in promos:
        add("The List Stamp")
    if set_id in _MTG_MYSTERY_SETS or "mysterybooster" in promos or "playtest" in promos:
        add("Mystery Booster")
    if "prerelease" in promos:
        add("Prerelease")
    if "promopack" in promos or "stamped" in promos:
        add("Promo Pack")
    if "serialized" in promos:
        add("Serialized")
    if "buyabox" in promos:
        add("Buy-a-Box")
    if security_stamp == "triangle" or "universesbeyond" in promos or "universesbeyond" in effects:
        add("Universes Beyond")
    if "etched" in finishes or "foiletched" in effects:
        add("Etched Foil")
    if any(tok in promos for tok in ("surgefoil", "textured", "halofoil", "confettifoil")):
        add("Surge / Textured Foil")
    if flavor_name and flavor_name != name:
        add("Flavor Reskin")
    if "judgegift" in promos:
        add("Judge Promo")
    elif "fnm" in promos:
        add("FNM Promo")
    return badges


def _pokemon_frame_badge(row: Mapping[str, Any], set_id: str, release_year: int | None) -> str | None:
    rarity = normalize_text(row.get("rarity"))

    if rarity == "special illustration rare":
        return "Special Illustration Rare"
    if rarity == "illustration rare":
        return "Illustration Rare"
    if rarity == "hyper rare":
        return "Hyper Rare"
    if rarity == "radiant rare" or "radiant" in rarity:
        return "Radiant"
    if "ace spec" in rarity:
        return "ACE SPEC"
    if set_id in {"cel25c", "30thc"}:
        return "Classic Collection"
    if set_id in {"sma", "swsh45sv"} or "shiny" in rarity:
        return "Shiny Vault"
    if set_id.endswith("tg"):
        return "Trainer Gallery"
    if set_id.endswith("gg"):
        return "Galarian Gallery"
    if _is_secret_number(row) or rarity in {"ultra rare", "rare secret", "rare rainbow", "rare ultra"}:
        return "Secret / Full Art"
    if set_id.startswith("ecard"):
        return "e-Card"
    if set_id.startswith("base") or set_id.startswith("gym") or set_id.startswith("neo") or set_id == "si1":
        return "WotC Vintage"
    if set_id.startswith("me"):
        return "Mega Evolution"
    if release_year is None:
        return None
    if release_year < 2003:
        return "WotC Vintage"
    if release_year <= 2006:
        return "EX Era"
    if release_year <= 2010:
        return "DP / HGSS"
    if release_year <= 2016:
        return "BW / XY"
    if release_year <= 2019:
        return "Sun & Moon"
    if release_year <= 2022:
        return "Sword & Shield"
    return "Scarlet & Violet"


def _pokemon_stamp_badges(row: Mapping[str, Any], set_id: str, release_year: int | None) -> list[str]:
    """Extract stamps strictly from structured pricingJson metadata & setId.

    Never substring-match bare card names (avoids false positives on trainers
    like "Pokémon Center Lady" or "League Staff").
    """
    pricing = _parse_json_object(row.get("pricingJson") or row.get("pricing_json"))
    variant_flags = pricing.get("variantFlags") if isinstance(pricing.get("variantFlags"), dict) else {}
    variants_detailed = pricing.get("variantsDetailed") if isinstance(pricing.get("variantsDetailed"), list) else []

    badges: list[str] = []

    def add(label: str) -> None:
        if label not in badges:
            badges.append(label)

    # First Edition (vintage pre-2003 WotC excluding Base Set 2 / Legendary Collection / Southern Islands)
    has_first_ed = bool(variant_flags.get("firstEdition"))
    for entry in variants_detailed:
        if not isinstance(entry, dict):
            continue
        key = normalize_text(str(entry.get("key") or entry.get("id") or ""))
        subtype = normalize_text(str(entry.get("subtype") or ""))
        stamp = normalize_text(str(entry.get("stamp") or ""))
        foil = normalize_text(str(entry.get("foil") or ""))
        if key.startswith("1st-edition") or key.startswith("1st ") or subtype == "first-edition":
            has_first_ed = True
        if subtype == "shadowless":
            add("Shadowless")
        if subtype == "1999-2000-copyright" or key.endswith("1999-2000"):
            add("1999–2000 4th Print")
        if stamp == "pokemon-center":
            add("Pokemon Center")
        elif stamp == "staff":
            add("Staff")
        elif stamp in {"pre-release", "prerelease"}:
            add("Prerelease")
        if foil == "cosmos":
            add("Cosmos Holo")
        if "master-ball" in key or "masterball" in key or "master-ball" in subtype or "masterball" in foil:
            add("Master Ball Pattern")
        elif "poke-ball" in key or "pokeball" in key or "poke-ball" in subtype or "pokeball" in foil:
            add("Poké Ball Pattern")

    if has_first_ed and release_year is not None and release_year < 2003 and set_id not in _POKEMON_NO_FIRST_ED_SETS:
        badges.insert(0, "1st Edition")

    if set_id in {"cel25", "cel25c"}:
        add("25th Celebrations")
    elif set_id in {"30th", "30thc"}:
        add("30th Anniversary")
    elif set_id.startswith("mcd"):
        add("McDonald's")
    elif set_id == "pgo":
        add("Pokémon GO")

    return badges


def compute_reprint_group_row(row: Mapping[str, Any]) -> tuple[str, str, str | None, str | None, str, int | None, str | None, str]:
    """Compute a single `card_reprint_groups` 8-tuple from a card row mapping."""
    card_id = str(row.get("id") or row.get("card_id") or "").strip()
    if not card_id:
        raise ValueError("Card row missing card_id/id")
    name = str(row.get("name") or "")
    norm_artist = normalize_text(row.get("artist"))
    set_id = normalize_text(str(row.get("setId") or row.get("set_id") or ""))
    if not set_id and "-" in card_id:
        set_id = normalize_text(card_id.split("-", 1)[0])
    if ":" in set_id:
        set_id = set_id.split(":", 1)[1]
    release_year = parse_release_year(row.get("releaseDate") or row.get("release_date"))
    game = _detect_game(row)

    if game == "mtg":
        norm_name = normalize_text(name)
        oracle_id = normalize_text(str(row.get("oracleId") or row.get("oracle_id") or ""))
        primary_ill, _face_ills = _resolve_mtg_illustration_ids(row)
        reprint_key = f"mtg:oracle:{oracle_id}" if oracle_id else f"mtg:name:{norm_name}"
        functional_key: str | None = reprint_key
        if primary_ill:
            effects = _iter_tokens(row.get("frameEffects") if row.get("frameEffects") is not None else row.get("frame_effects"))
            suffix = ""
            if "inverted" in effects:
                suffix += ":inverted"
            if "colorshifted" in effects:
                suffix += ":colorshifted"
            artwork_key: str | None = f"mtg:art:{primary_ill}{suffix}"
        elif norm_artist:
            artwork_key = f"mtg:art:{norm_name}:{norm_artist}"
        else:
            artwork_key = None
        frame_badge = _mtg_frame_badge(row)
        stamp_badges = _mtg_stamp_badges(row, set_id)
    else:
        supertype = normalize_text(str(row.get("supertype") or ""))
        canon_name = canonicalize_pokemon_card_name(name, supertype)
        base_name = canonicalize_trainer_or_energy_base(canon_name, supertype)
        reprint_key = f"pkm:name:{base_name}" if base_name else f"pkm:id:{card_id}"
        functional_key = compute_pokemon_functional_key(row)
        rules_lineage = compute_pokemon_rules_lineage(row)
        if norm_artist:
            full_art_flag = is_modern_full_art(row, set_id, release_year)
            tier_suffix = ":fa" if full_art_flag else ":reg"
            palette = pokemon_finish_palette(row, set_id, release_year)
            palette_suffix = f":pal={palette}" if palette != "standard" else ""
            types_set = pokemon_types_set(row)
            types_suffix = f":types={','.join(sorted(types_set))}" if types_set else ""
            artwork_key = f"pkm:art:{rules_lineage}:{norm_artist}{tier_suffix}{palette_suffix}{types_suffix}"
        else:
            artwork_key = None
        frame_badge = _pokemon_frame_badge(row, set_id, release_year)
        stamp_badges = _pokemon_stamp_badges(row, set_id, release_year)

    return (
        card_id,
        reprint_key,
        functional_key,
        artwork_key,
        set_id,
        release_year,
        frame_badge,
        json.dumps(stamp_badges, ensure_ascii=False, separators=(",", ":")),
    )


def load_verified_artwork_seeds(path: Path | None = DEFAULT_VERIFIED_SEEDS_PATH) -> list[list[str]]:
    """Load verified same-artwork seed cliques from TSV (`seed_family_id\\tcard_id`)."""
    if path is None or not path.is_file():
        return []
    groups: dict[str, list[str]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("seed_family_id\t"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        fid, cid = parts[0].strip(), parts[1].strip()
        if fid and cid:
            groups[fid].append(cid)
    return [sorted(set(members)) for members in groups.values() if len(set(members)) >= 2]


class _UnionFind:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent = {item: item for item in items}

    def find(self, x: str) -> str:
        parent = self.parent
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            nxt = parent[x]
            parent[x] = root
            x = nxt
        return root

    def union(self, a: str, b: str) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb
        return True


def _structural_same_set_parallel(a: Mapping[str, Any], b: Mapping[str, Any], canon_a: str, canon_b: str, set_a: str, set_b: str) -> bool:
    if not set_a or set_a != set_b:
        return False
    if not canon_a or canon_a != canon_b:
        return False
    if not artists_compatible(a.get("artist"), b.get("artist")):
        return False
    ra, rb = a.get("rarity"), b.get("rarity")
    if (_is_holo_rarity(ra) and _is_plain_rarity(rb)) or (_is_holo_rarity(rb) and _is_plain_rarity(ra)):
        return True
    na, nb = str(a.get("number") or ""), str(b.get("number") or "")
    if bool(_ECARD_H_NUMBER_RE.match(na)) != bool(_ECARD_H_NUMBER_RE.match(nb)):
        return True
    return False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _derive_art_features(rgb192_u8: Any, rgb96_u8: Any) -> tuple[Any, Any, Any]:
    import cv2
    import numpy as np

    rgb = rgb192_u8.astype(np.float32)
    gray = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    lab96 = cv2.cvtColor(rgb96_u8, cv2.COLOR_RGB2LAB).astype(np.float32)
    return gray, mag, lab96


def _extract_u8_from_pil(im: Any) -> tuple[Any, Any]:
    import numpy as np
    from PIL import Image

    rgb_pil = im.convert("RGB")
    rgb192_u8 = np.ascontiguousarray(
        np.asarray(rgb_pil.resize((_ART_W, _ART_H), Image.BILINEAR), dtype=np.uint8)
    )
    rgb96_u8 = np.ascontiguousarray(
        np.asarray(rgb_pil.resize((96, 132), Image.BILINEAR), dtype=np.uint8)
    )
    return rgb192_u8, rgb96_u8


def _fetch_remote_image_u8(url: str) -> tuple[str, Any, Any] | None:
    import io
    import urllib.error
    import urllib.parse
    import urllib.request
    from PIL import Image

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _ALLOWED_REMOTE_IMAGE_HOSTS:
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "MirorContentBuilder/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=_REMOTE_IMAGE_TIMEOUT_SECONDS) as resp:
            final_parsed = urllib.parse.urlsplit(resp.geturl())
            if final_parsed.scheme != "https" or (final_parsed.hostname or "").lower() not in _ALLOWED_REMOTE_IMAGE_HOSTS:
                return None
            payload = resp.read(_REMOTE_IMAGE_MAX_BYTES + 1)
            if not payload or len(payload) > _REMOTE_IMAGE_MAX_BYTES:
                return None
    except (OSError, urllib.error.URLError, ValueError):
        return None
    img_sha = hashlib.sha256(payload).hexdigest().upper()
    try:
        with Image.open(io.BytesIO(payload)) as im:
            rgb192_u8, rgb96_u8 = _extract_u8_from_pil(im)
    except (OSError, ValueError):
        return None
    return img_sha, rgb192_u8, rgb96_u8


def load_previous_artwork_cliques(
    previous_db_path: Path | None,
) -> tuple[list[list[str]], frozenset[str]]:
    """Read baseline `card_reprint_groups` cliques (>=2 members) and all previous card IDs."""
    if previous_db_path is None or not previous_db_path.is_file():
        return [], frozenset()
    uri = f"file:{previous_db_path.expanduser().resolve().as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if TABLE_NAME not in tables:
            return [], frozenset()
        by_group: dict[str, list[str]] = defaultdict(list)
        all_ids: set[str] = set()
        for cid, art_key in conn.execute(
            f"SELECT card_id, artwork_group_key FROM {TABLE_NAME}"
        ):
            cid_s = str(cid)
            all_ids.add(cid_s)
            if art_key:
                by_group[str(art_key)].append(cid_s)
        cliques = [sorted(set(members)) for members in by_group.values() if len(set(members)) >= 2]
        return cliques, frozenset(all_ids)
    finally:
        conn.close()


def load_artwork_feature_cache(
    path: Path | None,
) -> dict[str, tuple[Any, ...]]:
    """Load lossless artwork visual features (v2 `uint8` RGB or legacy v1 float32 arrays)."""
    if path is None or not path.is_file():
        return {}
    import numpy as np

    with np.load(path, allow_pickle=False) as archive:
        version_arr = archive.get("preprocess_version")
        if version_arr is None:
            return {}
        version = int(version_arr.reshape(-1)[0])
        card_ids = [str(v) for v in archive["card_ids"].tolist()]
        sha_list = [str(v).upper() for v in archive["image_sha256"].tolist()]
        if version == ARTWORK_FEATURE_PREPROCESS_VERSION:
            rgb192s = archive["rgb192_u8"]
            rgb96s = archive["rgb96_u8"]
            if not (len(card_ids) == len(sha_list) == len(rgb192s) == len(rgb96s)):
                return {}
            return {
                cid: (
                    sha_list[idx],
                    np.ascontiguousarray(rgb192s[idx], dtype=np.uint8),
                    np.ascontiguousarray(rgb96s[idx], dtype=np.uint8),
                )
                for idx, cid in enumerate(card_ids)
            }
        if version == 1:
            grays = archive["gray"]
            mags = archive["mag"]
            lab96s = archive["lab96"]
            if not (len(card_ids) == len(sha_list) == len(grays) == len(mags) == len(lab96s)):
                return {}
            return {
                cid: (
                    sha_list[idx],
                    np.ascontiguousarray(grays[idx], dtype=np.float32),
                    np.ascontiguousarray(mags[idx], dtype=np.float32),
                    np.ascontiguousarray(lab96s[idx], dtype=np.float32),
                )
                for idx, cid in enumerate(card_ids)
            }
        return {}


def save_artwork_feature_cache(
    path: Path,
    cache: Mapping[str, tuple[Any, ...]],
) -> None:
    """Atomically write compact lossless v2 `(image_sha256, rgb192_u8, rgb96_u8)` cache."""
    import numpy as np

    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    ordered_ids = sorted(cid for cid, entry in cache.items() if len(entry) == 3)
    n = len(ordered_ids)
    rgb192s = np.empty((n, _ART_H, _ART_W, 3), dtype=np.uint8)
    rgb96s = np.empty((n, 132, 96, 3), dtype=np.uint8)
    shas: list[str] = []
    for idx, cid in enumerate(ordered_ids):
        sha, r192, r96 = cache[cid]
        shas.append(str(sha).upper())
        rgb192s[idx] = np.asarray(r192, dtype=np.uint8)
        rgb96s[idx] = np.asarray(r96, dtype=np.uint8)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".npz", dir=str(target.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        np.savez_compressed(
            tmp_path,
            preprocess_version=np.asarray([ARTWORK_FEATURE_PREPROCESS_VERSION], dtype=np.int32),
            card_ids=np.asarray(ordered_ids),
            image_sha256=np.asarray(shas),
            rgb192_u8=rgb192s,
            rgb96_u8=rgb96s,
        )
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _make_art_scorer(
    id_to_image_path: Mapping[str, Path],
    *,
    feature_cache: Mapping[str, tuple[Any, ...]] | None = None,
    out_feature_cache: dict[str, tuple[Any, ...]] | None = None,
    remote_image_urls: Mapping[str, str] | None = None,
    allow_remote_image_fallback: bool = False,
):
    import cv2
    import numpy as np
    from PIL import Image

    loaded_cache = feature_cache or {}

    def _unpack_cached(cid: str, cached: tuple[Any, ...]):
        if out_feature_cache is not None and len(cached) == 3:
            out_feature_cache[cid] = cached
        if len(cached) == 3:
            return _derive_art_features(cached[1], cached[2])
        if len(cached) == 4:
            if out_feature_cache is not None:
                out_feature_cache[cid] = cached
            return cached[1], cached[2], cached[3]
        return None

    @lru_cache(maxsize=4096)
    def load_feats(cid: str):
        cached = loaded_cache.get(cid)
        path = id_to_image_path.get(cid)
        if path is None or not path.is_file():
            if cached is not None:
                return _unpack_cached(cid, cached)
            if allow_remote_image_fallback and remote_image_urls:
                url = remote_image_urls.get(cid)
                if url:
                    fetched = _fetch_remote_image_u8(url)
                    if fetched is not None:
                        img_sha, rgb192_u8, rgb96_u8 = fetched
                        if out_feature_cache is not None:
                            out_feature_cache[cid] = (img_sha, rgb192_u8, rgb96_u8)
                        return _derive_art_features(rgb192_u8, rgb96_u8)
            return None
        img_sha = _sha256_file(path)
        if cached is not None and cached[0] == img_sha:
            return _unpack_cached(cid, cached)
        with Image.open(path) as im:
            rgb192_u8, rgb96_u8 = _extract_u8_from_pil(im)
        if out_feature_cache is not None:
            out_feature_cache[cid] = (img_sha, rgb192_u8, rgb96_u8)
        return _derive_art_features(rgb192_u8, rgb96_u8)

    @lru_cache(maxsize=4096)
    def load_template_bank(cid: str, full_art: bool):
        feats = load_feats(cid)
        if feats is None:
            return None
        ga, ma, _lab = feats
        x0, y0, x1, y1 = _FULL_ART_BOX if full_art else _REGULAR_ART_BOX
        xa0, ya0, xa1, ya1 = int(x0 * _ART_W), int(y0 * _ART_H), int(x1 * _ART_W), int(y1 * _ART_H)
        ca_g = ga[ya0:ya1, xa0:xa1]
        ca_m = ma[ya0:ya1, xa0:xa1]
        th, tw = ca_g.shape
        # Precompute scaled templates once per card instead of per pair.
        bank = []
        for scale in _ART_SCALES:
            # Template B scaled by (1 / scale) == searching region B scaled by scale.
            inv = 1.0 / scale
            sh = max(16, int(round(th * inv)))
            sw = max(16, int(round(tw * inv)))
            if sh == th and sw == tw:
                tg, tm = ca_g, ca_m
            else:
                tg = cv2.resize(ca_g, (sw, sh), interpolation=cv2.INTER_LINEAR)
                tm = cv2.resize(ca_m, (sw, sh), interpolation=cv2.INTER_LINEAR)
            bank.append((tg, tm))
        return bank, (xa0, ya0, xa1, ya1)

    def score_pair(cid_a: str, cid_b: str, *, full_art: bool) -> tuple[float, float, float] | None:
        bank_a = load_template_bank(cid_a, full_art)
        fb = load_feats(cid_b)
        if bank_a is None or fb is None:
            return None
        templates, (xa0, ya0, xa1, ya1) = bank_a
        gb, mb, _lb = fb
        pad_y = 14
        pad_x = 8
        best_c = -1.0
        best_e = -1.0
        best_l = -1.0
        for tg, tm in templates:
            sh, sw = tg.shape
            sy0 = max(0, ya0 - pad_y - max(0, (sh - (ya1 - ya0)) // 2))
            sx0 = max(0, xa0 - pad_x - max(0, (sw - (xa1 - xa0)) // 2))
            sy1 = min(_ART_H, ya1 + pad_y + max(0, (sh - (ya1 - ya0)) // 2))
            sx1 = min(_ART_W, xa1 + pad_x + max(0, (sw - (xa1 - xa0)) // 2))
            if sy1 - sy0 < sh or sx1 - sx0 < sw:
                continue
            rg = gb[sy0:sy1, sx0:sx1]
            rm = mb[sy0:sy1, sx0:sx1]
            res_e = cv2.matchTemplate(rm, tm, cv2.TM_CCOEFF_NORMED)
            res_l = cv2.matchTemplate(rg, tg, cv2.TM_CCOEFF_NORMED)
            comb_map = 0.65 * res_e + 0.35 * np.maximum(0.0, res_l)
            max_idx = int(np.argmax(comb_map))
            iy, ix = divmod(max_idx, comb_map.shape[1])
            c_val = float(comb_map[iy, ix])
            if c_val > best_c:
                best_c = c_val
                best_e = float(res_e[iy, ix])
                best_l = float(res_l[iy, ix])
        return best_c, best_e, best_l

    def color_deltas(cid_a: str, cid_b: str) -> tuple[float, float, float] | None:
        fa = load_feats(cid_a)
        fb = load_feats(cid_b)
        if fa is None or fb is None:
            return None
        la, lb = fa[2], fb[2]
        dab = np.hypot(la[:, :, 1] - lb[:, :, 1], la[:, :, 2] - lb[:, :, 2])
        inner_dab = float(np.median(dab[10:122, 7:89]))
        art_dab = float(np.median(dab[20:58, 15:81]))
        lower_dab = float(np.median(dab[62:118, 12:84]))
        return inner_dab, art_dab, lower_dab

    return score_pair, color_deltas, load_feats


def build_reprint_group_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    cache_cards: Mapping[str, Mapping[str, Any]] | None = None,
    embeddings: tuple[Mapping[str, int], Any] | None = None,
    id_to_image_path: Mapping[str, Path] | None = None,
    verified_seed_path: Path | None = DEFAULT_VERIFIED_SEEDS_PATH,
    artwork_feature_cache: Mapping[str, tuple[Any, ...]] | None = None,
    out_artwork_feature_cache: dict[str, tuple[Any, ...]] | None = None,
    previous_artwork_cliques: Sequence[Sequence[str]] = (),
    previous_card_ids: frozenset[str] = frozenset(),
    allow_remote_image_fallback: bool = False,
) -> tuple[list[tuple[str, str, str | None, str | None, str, int | None, str | None, str]], dict[str, int]]:
    """Build deterministic multi-signal `card_reprint_groups` rows for Pokemon and MTG."""
    enriched: list[dict[str, Any]] = []
    for raw in rows:
        cid = str(raw.get("id") or raw.get("card_id") or "").strip()
        if not cid:
            raise ValueError("Card row missing card_id/id")
        merged = dict(_merge_cache_row(raw, cache_cards.get(cid) if cache_cards else None))
        merged["id"] = cid
        enriched.append(merged)

    pkm_rows: dict[str, dict[str, Any]] = {}
    mtg_rows: dict[str, dict[str, Any]] = {}
    for row in enriched:
        if _detect_game(row) == "mtg":
            mtg_rows[row["id"]] = row
        else:
            pkm_rows[row["id"]] = row

    pkm_artwork_keys: dict[str, str | None] = {}
    pkm_functional_keys: dict[str, str] = {}
    pkm_reprint_keys: dict[str, str] = {}
    pkm_set_ids: dict[str, str] = {}
    pkm_meta: dict[str, tuple[str, str, str, bool, str, str, frozenset[str], int | None, str, frozenset[str]]] = {}
    # (canon_name, norm_artist, rules_lineage, is_full_art, supertype, name_block, artist_toks, release_year, palette, types_set)

    stats = {
        "seed_unions": 0,
        "structural_parallel_unions": 0,
        "e38_visual_twin_unions": 0,
        "pixel_artist_unions": 0,
        "pixel_cross_tier_unions": 0,
        "pixel_missing_artist_unions": 0,
        "artist_typo_override_unions": 0,
        "missing_image_metadata_unions": 0,
        "metadata_fallback_unions": 0,
        "pixel_pairs_scored": 0,
        "sv8_linked_cards": 0,
    }

    if pkm_rows:
        uf = _UnionFind(sorted(pkm_rows))
        for cid, row in pkm_rows.items():
            set_id = normalize_text(str(row.get("setId") or row.get("set_id") or ""))
            if not set_id and "-" in cid:
                set_id = normalize_text(cid.split("-", 1)[0])
            pkm_set_ids[cid] = set_id
            supertype = normalize_text(str(row.get("supertype") or ""))
            canon_name = canonicalize_pokemon_card_name(row.get("name"), supertype)
            base_name = canonicalize_trainer_or_energy_base(canon_name, supertype)
            name_block = normalize_pokemon_name_block(canon_name, supertype)
            pkm_reprint_keys[cid] = f"pkm:name:{base_name}" if base_name else f"pkm:id:{cid}"
            pkm_functional_keys[cid] = compute_pokemon_functional_key(row)
            rules_lineage = compute_pokemon_rules_lineage(row)
            raw_artist = row.get("artist")
            norm_artist = normalize_text(raw_artist)
            a_toks = artist_tokens(raw_artist)
            release_year = parse_release_year(row.get("releaseDate") or row.get("release_date"))
            full_art = is_modern_full_art(row, set_id, release_year)
            palette = pokemon_finish_palette(row, set_id, release_year)
            types_set = pokemon_types_set(row)
            pkm_meta[cid] = (
                canon_name, norm_artist, rules_lineage, full_art, supertype,
                name_block, a_toks, release_year, palette, types_set,
            )

        def pair_eligible(a: str, b: str) -> bool:
            ma, mb = pkm_meta[a], pkm_meta[b]
            if ma[8] != mb[8]:
                return False
            if ma[9] and mb[9] and ma[9] != mb[9]:
                is_anniv = pkm_set_ids[a] in {"cel25c", "30thc"} or pkm_set_ids[b] in {"cel25c", "30thc"}
                if not (is_anniv and (ma[9] <= mb[9] or mb[9] <= ma[9])):
                    return False
            return cross_tier_layout_compatible(
                pkm_rows[a], pkm_rows[b], pkm_set_ids[a], pkm_set_ids[b],
                ma[3], mb[3], ma[4], mb[4],
            )

        # Anchor 1: Verified gold artwork seeds (pairwise-filtered to near-identical scope)
        for clique in load_verified_artwork_seeds(verified_seed_path):
            present = [cid for cid in clique if cid in pkm_rows]
            if len(present) < 2:
                continue
            for i in range(len(present)):
                a = present[i]
                for j in range(i + 1, len(present)):
                    b = present[j]
                    if pair_eligible(a, b) and uf.union(a, b):
                        stats["seed_unions"] += 1

        # Anchor 1b: Baseline DB artwork cliques preserved across headless incremental builds
        for clique in previous_artwork_cliques:
            present = [cid for cid in clique if cid in pkm_rows]
            if len(present) < 2:
                continue
            head = present[0]
            for other in present[1:]:
                if pair_eligible(head, other) and uf.union(head, other):
                    stats["seed_unions"] += 1

        # Anchor 2: Same-set structural finish parallels (holo-vs-non-holo / e-Card H##)
        by_set_name: dict[tuple[str, str], list[str]] = defaultdict(list)
        for cid in sorted(pkm_rows):
            canon_name = pkm_meta[cid][0]
            set_id = pkm_set_ids[cid]
            if set_id and canon_name:
                by_set_name[(set_id, canon_name)].append(cid)
        for members in by_set_name.values():
            if len(members) < 2:
                continue
            for i in range(len(members)):
                a = members[i]
                for j in range(i + 1, len(members)):
                    b = members[j]
                    if pair_eligible(a, b) and _structural_same_set_parallel(
                        pkm_rows[a], pkm_rows[b], pkm_meta[a][0], pkm_meta[b][0], pkm_set_ids[a], pkm_set_ids[b]
                    ):
                        if uf.union(a, b):
                            stats["structural_parallel_unions"] += 1

        emb_row_of, emb_matrix = embeddings if embeddings is not None else ({}, None)

        def e38_cos(a: str, b: str) -> float | None:
            if emb_matrix is None:
                return None
            ra = emb_row_of.get(a)
            rb = emb_row_of.get(b)
            if ra is None or rb is None:
                return None
            return float(emb_matrix[ra] @ emb_matrix[rb])

        has_visual = emb_matrix is not None or bool(id_to_image_path) or bool(artwork_feature_cache)
        remote_urls = {
            cid: str(row.get("largeImage") or row.get("smallImage") or "").strip()
            for cid, row in pkm_rows.items()
            if (row.get("largeImage") or row.get("smallImage"))
        }
        if id_to_image_path or artwork_feature_cache or allow_remote_image_fallback:
            score_pair, color_deltas, load_feats_fn = _make_art_scorer(
                id_to_image_path or {},
                feature_cache=artwork_feature_cache,
                out_feature_cache=out_artwork_feature_cache,
                remote_image_urls=remote_urls if allow_remote_image_fallback else None,
                allow_remote_image_fallback=allow_remote_image_fallback,
            )
            if out_artwork_feature_cache is not None:
                # Eagerly compute/copy features ONLY for cards with a local file or cache hit.
                for cid in sorted(pkm_rows):
                    if (
                        (id_to_image_path and cid in id_to_image_path and id_to_image_path[cid].is_file())
                        or (artwork_feature_cache and cid in artwork_feature_cache)
                    ):
                        load_feats_fn(cid)
        else:
            score_pair, color_deltas, load_feats_fn = None, None, None

        def passes_chroma_guard(a: str, b: str, supertype: str) -> bool:
            if supertype == "energy" or color_deltas is None:
                return True
            cd = color_deltas(a, b)
            if cd is None:
                return True
            return not (cd[0] > 34.0 and cd[1] > 25.0)

        def passes_promo_cross_tier_guard(a: str, b: str, cos: float | None) -> bool:
            ma, mb = pkm_meta[a], pkm_meta[b]
            if ma[3] == mb[3]:
                return True
            if pkm_set_ids[a] in _POKEMON_RETRO_REPRINT_SETS or pkm_set_ids[b] in _POKEMON_RETRO_REPRINT_SETS:
                return True
            if cos is None or cos < 0.72:
                return False
            if color_deltas is None:
                return True
            cd = color_deltas(a, b)
            if cd is None:
                return True
            return cd[0] <= 10.0 and cd[2] <= 10.0

        # Anchor 3: High-confidence E38 visual twins within mechanic-stripped name_block
        if emb_matrix is not None:
            by_block: dict[str, list[str]] = defaultdict(list)
            for cid in sorted(pkm_rows):
                nb = pkm_meta[cid][5]
                if nb and cid in emb_row_of:
                    by_block[nb].append(cid)
            for members in by_block.values():
                if len(members) < 2:
                    continue
                row_idxs = [emb_row_of[c] for c in members]
                block_emb = emb_matrix[row_idxs]
                sims = block_emb @ block_emb.T
                for i in range(len(members)):
                    a = members[i]
                    toks_a = pkm_meta[a][6]
                    for j in range(i + 1, len(members)):
                        sim = float(sims[i, j])
                        if sim < E38_VISUAL_TWIN_MIN:
                            continue
                        b = members[j]
                        toks_b = pkm_meta[b][6]
                        if toks_a and toks_b and not (toks_a & toks_b):
                            continue
                        if not pair_eligible(a, b):
                            continue
                        if not passes_promo_cross_tier_guard(a, b, sim):
                            continue
                        if uf.union(a, b):
                            stats["e38_visual_twin_unions"] += 1

        # Anchor 4: Multi-scale OpenCV art-only window perceptual gate over name_block buckets
        # scoped to near-identical reprints (matching palette, types, compatible layout tier,
        # and CIE Lab chroma guard against unlabeled shiny/gold/type-shifted recolors).
        if has_visual:
            candidate_buckets: dict[str, list[str]] = defaultdict(list)
            for cid in sorted(pkm_rows):
                st = pkm_meta[cid][4]
                nb = pkm_meta[cid][5]
                if not nb:
                    continue
                prefix = "fn:" if st in ("trainer", "energy") else "nb:"
                candidate_buckets[prefix + nb].append(cid)

            def score_best_window(a: str, b: str, fa_a: bool, fa_b: bool) -> tuple[float, float, float] | None:
                assert score_pair is not None
                if fa_a == fa_b:
                    return score_pair(a, b, full_art=fa_a)
                r = score_pair(a, b, full_art=False)
                f = score_pair(a, b, full_art=True)
                if r is None:
                    return f
                if f is None:
                    return r
                return r if r[0] >= f[0] else f

            for bucket_key in sorted(candidate_buckets):
                members = candidate_buckets[bucket_key]
                if len(members) < 2:
                    continue
                is_trainer_or_energy = bucket_key.startswith("fn:")
                for i in range(len(members)):
                    a = members[i]
                    ma = pkm_meta[a]
                    lin_a, fa_a, st_a, toks_a = ma[2], ma[3], ma[4], ma[6]
                    fn_a = pkm_functional_keys[a]
                    set_a = pkm_set_ids[a]
                    for j in range(i + 1, len(members)):
                        b = members[j]
                        if uf.find(a) == uf.find(b):
                            continue
                        if not pair_eligible(a, b):
                            continue
                        mb = pkm_meta[b]
                        lin_b, fa_b, toks_b = mb[2], mb[3], mb[6]
                        set_b = pkm_set_ids[b]
                        cos = e38_cos(a, b)

                        # Upstream single-card artist credit typo override on near-identical images
                        if toks_a and toks_b and not (toks_a & toks_b):
                            if cos is not None and cos >= E38_ARTIST_TYPO_OVERRIDE_MIN:
                                if passes_promo_cross_tier_guard(a, b, cos) and passes_chroma_guard(a, b, st_a):
                                    if uf.union(a, b):
                                        stats["artist_typo_override_unions"] += 1
                                continue
                            # Check near-identical image only for same_strict pairs (keeps runtime fast
                            # while catching upstream artist typos like sv7-129/zsv10pt5-80 and bw1-104/bw7-135).
                            same_strict_typo = (
                                (fn_a == pkm_functional_keys[b]) if is_trainer_or_energy else (lin_a == lin_b)
                            )
                            if same_strict_typo and fa_a == fa_b and score_pair is not None and (cos is None or cos >= 0.40):
                                res = score_pair(a, b, full_art=fa_a)
                                if res is not None:
                                    stats["pixel_pairs_scored"] += 1
                                    comb, edge_ncc, _lum_ncc = res
                                    if not (comb >= PIXEL_ARTIST_TYPO_COMB_MIN and edge_ncc >= PIXEL_ARTIST_TYPO_EDGE_MIN) and comb >= 0.75:
                                        alt = score_pair(a, b, full_art=not fa_a)
                                        if alt is not None:
                                            stats["pixel_pairs_scored"] += 1
                                            if alt[0] > comb:
                                                comb, edge_ncc = alt[0], alt[1]
                                    if comb >= PIXEL_ARTIST_TYPO_COMB_MIN and edge_ncc >= PIXEL_ARTIST_TYPO_EDGE_MIN:
                                        if passes_chroma_guard(a, b, st_a) and uf.union(a, b):
                                            stats["artist_typo_override_unions"] += 1
                            continue

                        compatible_known_artist = bool(toks_a and toks_b and (toks_a & toks_b))
                        same_strict = (
                            (fn_a == pkm_functional_keys[b]) if is_trainer_or_energy else (lin_a == lin_b)
                        )
                        is_retro_homage = (
                            set_a in _POKEMON_RETRO_REPRINT_SETS
                            or set_b in _POKEMON_RETRO_REPRINT_SETS
                            or set_a == "sm7"
                            or set_b == "sm7"
                        )

                        if compatible_known_artist:
                            if is_trainer_or_energy and same_strict and fa_a == fa_b and cos is not None and cos >= E38_TRAINER_ARTIST_MIN:
                                if passes_chroma_guard(a, b, st_a) and uf.union(a, b):
                                    stats["e38_visual_twin_unions"] += 1
                                continue
                            if score_pair is None:
                                if same_strict and fa_a == fa_b and cos is not None and cos >= 0.75:
                                    if uf.union(a, b):
                                        stats["e38_visual_twin_unions"] += 1
                                continue

                            if same_strict and fa_a == fa_b:
                                res = score_pair(a, b, full_art=fa_a)
                                if res is None:
                                    # Missing local PNG (e.g. mcd14, mcd15, mcd17, mcd18) -> safe metadata fallback.
                                    if uf.union(a, b):
                                        stats["missing_image_metadata_unions"] += 1
                                    continue
                                stats["pixel_pairs_scored"] += 1
                                comb, edge_ncc, _lum_ncc = res
                                if is_trainer_or_energy:
                                    if comb >= PIXEL_TRAINER_ARTIST_COMB_MIN and passes_chroma_guard(a, b, st_a):
                                        if uf.union(a, b):
                                            stats["pixel_artist_unions"] += 1
                                else:
                                    passed = (comb >= PIXEL_PKM_ARTIST_COMB_MIN and edge_ncc >= PIXEL_PKM_ARTIST_EDGE_MIN)
                                    if not passed:
                                        # Check alternate window for extended-art / Ancient Trait / holo-inverted promos.
                                        alt = score_pair(a, b, full_art=not fa_a)
                                        if alt is not None:
                                            stats["pixel_pairs_scored"] += 1
                                            if alt[0] > comb:
                                                comb, edge_ncc, _lum_ncc = alt
                                            elif alt[1] > edge_ncc:
                                                edge_ncc = alt[1]
                                            passed = (
                                                (comb >= PIXEL_PKM_ARTIST_COMB_MIN and edge_ncc >= PIXEL_PKM_ARTIST_EDGE_MIN)
                                                or edge_ncc >= PIXEL_HOLO_INVERT_EDGE_MIN
                                            )
                                    if passed and passes_chroma_guard(a, b, st_a):
                                        if uf.union(a, b):
                                            stats["pixel_artist_unions"] += 1
                            else:
                                # Cross-tier (e.g. cel25c/30thc full-art or same-color promo)
                                # or relaxed name_block (Poké-Power / LV.X / δ / Evolutions attack renames).
                                if not passes_promo_cross_tier_guard(a, b, cos):
                                    continue
                                if (
                                    cos is not None
                                    and cos >= 0.85
                                    and (same_strict or is_retro_homage)
                                    and passes_chroma_guard(a, b, st_a)
                                ):
                                    if uf.union(a, b):
                                        stats["e38_visual_twin_unions"] += 1
                                    continue
                                res = score_best_window(a, b, fa_a, fa_b)
                                if res is None:
                                    continue
                                stats["pixel_pairs_scored"] += 1
                                comb, edge_ncc, _lum_ncc = res
                                if not same_strict:
                                    passed = (
                                        (comb >= 0.60 and edge_ncc >= 0.52)
                                        or (
                                            is_retro_homage
                                            and not fa_a
                                            and not fa_b
                                            and comb >= PIXEL_RELAXED_SAME_TIER_COMB_MIN
                                            and edge_ncc >= PIXEL_RELAXED_SAME_TIER_EDGE_MIN
                                        )
                                    )
                                else:
                                    passed = (
                                        comb >= PIXEL_CROSS_TIER_COMB_MIN
                                        and edge_ncc >= PIXEL_CROSS_TIER_EDGE_MIN
                                    )
                                if passed and passes_chroma_guard(a, b, st_a):
                                    if uf.union(a, b):
                                        stats["pixel_cross_tier_unions"] += 1
                        else:
                            # Missing artist on one or both sides (e.g. all 250 sv8 Surging Sparks cards).
                            if not same_strict:
                                continue
                            if not passes_promo_cross_tier_guard(a, b, cos):
                                continue
                            if cos is not None and cos >= E38_VISUAL_TWIN_MIN and passes_chroma_guard(a, b, st_a):
                                if uf.union(a, b):
                                    stats["e38_visual_twin_unions"] += 1
                                continue
                            if score_pair is None:
                                continue
                            res = score_best_window(a, b, fa_a, fa_b)
                            if res is None:
                                continue
                            stats["pixel_pairs_scored"] += 1
                            comb, edge_ncc, _lum_ncc = res
                            if comb >= PIXEL_MISSING_ARTIST_COMB_MIN and edge_ncc >= PIXEL_MISSING_ARTIST_EDGE_MIN:
                                if passes_chroma_guard(a, b, st_a) and uf.union(a, b):
                                    stats["pixel_missing_artist_unions"] += 1
        else:
            # Metadata-only fallback (no images, no embeddings): group by (rules_lineage, artist, full_art, palette, types)
            by_meta: dict[tuple[str, str, bool, str, frozenset[str]], list[str]] = defaultdict(list)
            for cid in sorted(pkm_rows):
                ma = pkm_meta[cid]
                if ma[1]:
                    by_meta[(ma[2], ma[1], ma[3], ma[8], ma[9])].append(cid)
            for members in by_meta.values():
                if len(members) < 2:
                    continue
                head = members[0]
                for other in members[1:]:
                    if pair_eligible(head, other) and uf.union(head, other):
                        stats["metadata_fallback_unions"] += 1

        comps: dict[str, list[str]] = defaultdict(list)
        for cid in sorted(pkm_rows):
            comps[uf.find(cid)].append(cid)

        for members in comps.values():
            members.sort()
            if len(members) > 1:
                art_key = f"pkm:art:{members[0]}"
                for cid in members:
                    pkm_artwork_keys[cid] = art_key
                    if pkm_set_ids[cid] == "sv8":
                        stats["sv8_linked_cards"] += 1
            else:
                cid = members[0]
                if pkm_meta[cid][1]:
                    pkm_artwork_keys[cid] = f"pkm:art:{cid}"
                else:
                    pkm_artwork_keys[cid] = None

    records: list[tuple[str, str, str | None, str | None, str, int | None, str | None, str]] = []
    for row in sorted(enriched, key=lambda r: r["id"]):
        cid = row["id"]
        if cid in pkm_rows:
            set_id = pkm_set_ids[cid]
            release_year = parse_release_year(row.get("releaseDate") or row.get("release_date"))
            frame_badge = _pokemon_frame_badge(row, set_id, release_year)
            stamp_badges = _pokemon_stamp_badges(row, set_id, release_year)
            records.append((
                cid,
                pkm_reprint_keys[cid],
                pkm_functional_keys[cid],
                pkm_artwork_keys[cid],
                set_id,
                release_year,
                frame_badge,
                json.dumps(stamp_badges, ensure_ascii=False, separators=(",", ":")),
            ))
        else:
            records.append(compute_reprint_group_row(row))

    reprint_counts: dict[str, int] = {}
    func_counts: dict[str, int] = {}
    art_counts: dict[str, int] = {}
    for rec in records:
        reprint_counts[rec[1]] = reprint_counts.get(rec[1], 0) + 1
        if rec[2]:
            func_counts[rec[2]] = func_counts.get(rec[2], 0) + 1
        if rec[3]:
            art_counts[rec[3]] = art_counts.get(rec[3], 0) + 1

    stats.update({
        "total_cards": len(records),
        "reprint_group_count": len(reprint_counts),
        "multi_print_group_count": sum(1 for c in reprint_counts.values() if c > 1),
        "multi_print_card_count": sum(c for c in reprint_counts.values() if c > 1),
        "functional_group_count": len(func_counts),
        "multi_functional_group_count": sum(1 for c in func_counts.values() if c > 1),
        "multi_functional_card_count": sum(c for c in func_counts.values() if c > 1),
        "artwork_family_count": len(art_counts),
        "multi_artwork_family_count": sum(1 for c in art_counts.values() if c > 1),
        "multi_artwork_card_count": sum(c for c in art_counts.values() if c > 1),
    })
    return records, stats


def populate_reprint_groups(
    conn: sqlite3.Connection,
    extra_rows: Iterable[Mapping[str, Any]] | None = None,
    *,
    cache_cards: Mapping[str, Mapping[str, Any]] | None = None,
    embeddings: tuple[Mapping[str, int], Any] | None = None,
    id_to_image_path: Mapping[str, Path] | None = None,
    verified_seed_path: Path | None = DEFAULT_VERIFIED_SEEDS_PATH,
    artwork_feature_cache_path: Path | None = None,
    write_artwork_feature_cache_path: Path | None = None,
    previous_db_path: Path | None = None,
) -> dict[str, int]:
    """Create/replace `card_reprint_groups` deterministically from `cards` (+ optional extra metadata)."""
    conn.executescript(CREATE_TABLE_SQL)
    # Upgrade older 7-column sidecar table if encountered in place.
    existing_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE_NAME})")}
    if "functional_group_key" not in existing_cols:
        conn.execute(f"ALTER TABLE {TABLE_NAME} ADD COLUMN functional_group_key TEXT")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_card_reprint_groups_functional ON {TABLE_NAME}(functional_group_key)"
        )
    conn.execute(f"DELETE FROM {TABLE_NAME}")

    if extra_rows is not None:
        source_rows = list(extra_rows)
    else:
        conn_prev = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            columns = {r[1] for r in conn.execute("PRAGMA table_info(cards)")}
            want = [
                c
                for c in (
                    "id", "name", "supertype", "subtypes", "hp", "types", "artist", "rarity",
                    "setId", "number", "printedTotal", "releaseDate", "pricingJson",
                    "smallImage", "largeImage",
                    "gameId", "flavorName", "oracleId", "illustrationId", "layout",
                    "finishes", "promoTypes", "frameEffects", "borderColor", "frame",
                    "securityStamp", "fullArt", "cardFacesJson",
                )
                if c in columns
            ]
            sql = f"SELECT {', '.join(want)} FROM cards ORDER BY id ASC"
            source_rows = [dict(r) for r in conn.execute(sql)]
        finally:
            conn.row_factory = conn_prev

    previous_cliques, previous_card_ids = load_previous_artwork_cliques(previous_db_path)
    loaded_feat_cache = load_artwork_feature_cache(artwork_feature_cache_path)
    out_feat_cache: dict[str, tuple[Any, ...]] | None = (
        dict(loaded_feat_cache) if write_artwork_feature_cache_path is not None else None
    )
    records, stats = build_reprint_group_rows(
        source_rows,
        cache_cards=cache_cards,
        embeddings=embeddings,
        id_to_image_path=id_to_image_path,
        verified_seed_path=verified_seed_path,
        artwork_feature_cache=loaded_feat_cache or None,
        out_artwork_feature_cache=out_feat_cache,
        previous_artwork_cliques=previous_cliques,
        previous_card_ids=previous_card_ids,
        allow_remote_image_fallback=(previous_db_path is not None),
    )
    if write_artwork_feature_cache_path is not None and out_feat_cache is not None:
        save_artwork_feature_cache(write_artwork_feature_cache_path, out_feat_cache)
    conn.executemany(
        f"""
        INSERT OR REPLACE INTO {TABLE_NAME}(
            card_id, reprint_group_key, functional_group_key, artwork_group_key,
            set_id, release_year, frame_badge, stamp_badges
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        records,
    )
    return stats
