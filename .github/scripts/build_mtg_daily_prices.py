#!/usr/bin/env python3
"""Magic: The Gathering USD (TCGCSV cat=1) & EUR (Cardmarket guide=1) daily price mapper (#5).

Maps canonical MTG printings (`mtg:<set_code>-<collector_number>`) and finishes
(`Non-Foil`, `Foil`, `Etched`, `Surge Foil`, `Textured Foil`, etc.) directly to:
  - **TCGCSV (`categoryId = 1` for Magic)** USD quotes:
      * Default USD basis: **TCGplayer Market** (`marketPrice`), falling back ONLY to
        `lowPrice` / `directLowPrice` (< $10,000) when `marketPrice` is absent —
        **NEVER** defaulting to manipulated TCGplayer Mid (`midPrice`).
      * Preserves **TCGplayer Low** (`variant:low:<cents>`) alongside Market so Card Detail
        and #33 Trade basis selection can toggle Market vs. Low offline.
      * Maps `tcgplayerProductId` (`Normal` / `Foil`) and separate `tcgplayerEtchedProductId`
        (`Etched`) accurately, including foil-only (Secret Lair) and etched-only
        (Mystical Archive / Commander Masters Etched) SKUs.
  - **Cardmarket S3 (`price_guide_1.json` for Magic)** EUR quotes:
      * Uses **Cardmarket 30-day Trend / Average** (`trend`, `avg30`, `avg` for non-foil;
        `trend-foil`, `avg30-foil`, `avg-foil` for foil/etched, with foil-only promo fallback
        when Cardmarket lists a foil-only SKU in the primary `trend`/`avg30` column).

Emits compact `DailyPriceFeed`-valid (`DailyPriceMerge.kt`) card rows ready for the
multi-game `web-prices` daily publisher (#11, #26, #30), while skipping genuinely
non-priceable Token / Emblem / Art Series rows (`isNonPriceable = 1`).
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime as dt
import gzip
import http.client
import json
import math
import re
import sqlite3
import ssl
import sys
import threading
import time
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


TCGCSV_MAGIC_BASE = "https://tcgcsv.com/tcgplayer/1"
CARDMARKET_MAGIC_GUIDE = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_1.json"
USER_AGENT = "MirorWebPriceSync/1.0 (+https://miror.dog)"
HEADERS = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}

MAX_USD_ASK_DOLLARS = 10_000.0
MAX_CENTS_SAFE_JS = 9_007_199_254_740_990

# Special Booster Fun foil treatments tagged on the foil variant row when present.
PROMO_FOIL_VARIANT_TAGS: tuple[tuple[str, str], ...] = (
    ("surgefoil", "variant:foil:surge"),
    ("textured", "variant:foil:textured"),
    ("halofoil", "variant:foil:halo"),
    ("galaxyfoil", "variant:foil:galaxy"),
    ("confettifoil", "variant:foil:confetti"),
    ("ripplefoil", "variant:foil:ripple"),
    ("gilded", "variant:foil:gilded"),
    ("stepandcompleat", "variant:foil:step-and-compleat"),
    ("doublerainbow", "variant:foil:double-rainbow"),
    ("raisedfoil", "variant:foil:raised"),
    ("fracturefoil", "variant:foil:fracture"),
)

VALID_MTG_PRINTING_TYPES = frozenset({
    "normal",
    "standard",
    "non-foil",
    "nonfoil",
    "foil",
    "etched",
    "foil-etched",
    "surge-foil",
    "textured-foil",
    "holo",
    "holofoil",
    "reverse",
    "reverse-holo",
    "reverse-holofoil",
    "metal",
    "lenticular",
})
VALID_MTG_PRICE_KEYS = frozenset({
    "normal",
    "foil",
    "etched",
    "foil-etched",
    "unlimited",
    "holofoil",
    "holo",
    "unlimited-holofoil",
    "reverse-holofoil",
    "reverse",
    "1st-edition",
    "1st-edition-holofoil",
    "firstedition",
    "firsteditionholofoil",
    "market",
})
_TAG_RE = re.compile(r"^variant:[a-z0-9-]+:[a-z0-9-]+$")
_TAG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def tag_part(value: Any) -> str:
    return _TAG_CLEAN_RE.sub("-", str(value or "").strip().lower()).strip("-")


def positive_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val > 0.0 else None


def to_cents(amount: float | None) -> int | float | None:
    if amount is None:
        return None
    val = Decimal(str(amount)) * 100
    if val <= 0 or val >= MAX_CENTS_SAFE_JS:
        return None
    as_int = int(val)
    return as_int if val == as_int else float(val)


def select_tcgplayer_magic_usd(row: Mapping[str, Any]) -> tuple[int | float, int | None] | None:
    """Select (market_cents, low_cents_or_none) for a TCGCSV Magic subtype row.

    NEVER uses `midPrice` (manipulated single-seller ask average).
    """
    low_val = positive_number(row.get("lowPrice"))
    if low_val is None or low_val >= MAX_USD_ASK_DOLLARS:
        direct_low = positive_number(row.get("directLowPrice"))
        low_val = direct_low if (direct_low is not None and direct_low < MAX_USD_ASK_DOLLARS) else None
    low_cents_raw = to_cents(low_val)
    low_int = int(round(float(low_cents_raw))) if low_cents_raw is not None and int(round(float(low_cents_raw))) > 0 else None

    market_val = positive_number(row.get("marketPrice"))
    chosen_dollars = market_val if market_val is not None else low_val
    chosen_cents = to_cents(chosen_dollars)
    if chosen_cents is None:
        return None
    return chosen_cents, low_int


def select_cardmarket_magic_eur(
    guide_row: Mapping[str, Any],
    *,
    foil: bool,
    allow_nonfoil_fallback_for_foil_only: bool = False,
) -> int | float | None:
    """Select Cardmarket 30-day Trend / Average EUR cents (`price_guide_1.json`)."""
    if foil:
        fields: tuple[str, ...] = (
            "trend-foil",
            "avg30-foil",
            "avg-foil",
            "avg7-foil",
            "avg1-foil",
            "low-foil",
        )
        if allow_nonfoil_fallback_for_foil_only:
            fields = fields + ("trend", "avg30", "avg", "avg7", "avg1", "low")
    else:
        fields = ("trend", "avg30", "avg", "avg7", "avg1", "low")

    for key in fields:
        val = positive_number(guide_row.get(key))
        cents = to_cents(val)
        if cents is not None:
            return cents
    return None


def _parse_tokens(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip().lower() for x in raw if str(x).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                return [str(x).strip().lower() for x in arr if str(x).strip()]
        except ValueError:
            pass
    return [part.strip().lower() for part in text.split(",") if part.strip()]


def _foil_modifier_tags(promo_types: Sequence[str], frame_effects: Sequence[str]) -> list[str]:
    compact = {
        tok.replace("_", "").replace("-", "")
        for tok in (*promo_types, *frame_effects)
    }
    tags: list[str] = []
    for key, vtag in PROMO_FOIL_VARIANT_TAGS:
        if key in compact and vtag not in tags:
            tags.append(vtag)
    return tags


def map_mtg_card_daily_price_row(
    card: Mapping[str, Any],
    tcg_products: Mapping[int, Mapping[str, Mapping[str, Any]]],
    cm_products: Mapping[int, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Map one MTG catalog card to a compact `DailyPriceFeed` (`DailyPriceMerge.kt`) row."""
    is_non_priceable = bool(card.get("isNonPriceable") or card.get("is_non_priceable"))
    raw_tcg = card.get("tcgplayerProductId") or card.get("tcgplayer_product_id")
    raw_tcg_etched = card.get("tcgplayerEtchedProductId") or card.get("tcgplayer_etched_product_id")
    raw_cm = card.get("cardmarketProductId") or card.get("cardmarket_product_id")
    if is_non_priceable and not raw_tcg and not raw_tcg_etched and not raw_cm:
        return None

    finishes = _parse_tokens(card.get("finishes")) or ["nonfoil"]
    promo_types = _parse_tokens(card.get("promoTypes") or card.get("promo_types"))
    frame_effects = _parse_tokens(card.get("frameEffects") or card.get("frame_effects"))
    foil_extra_tags = _foil_modifier_tags(promo_types, frame_effects)

    has_nonfoil = "nonfoil" in finishes
    has_foil = "foil" in finishes
    has_etched = "etched" in finishes
    is_etched_only = finishes == ["etched"]
    is_foil_only = finishes == ["foil"]

    tcg_pid = int(str(raw_tcg)) if raw_tcg and str(raw_tcg).isdigit() else None
    tcg_etched_pid = int(str(raw_tcg_etched)) if raw_tcg_etched and str(raw_tcg_etched).isdigit() else None
    cm_pid = int(str(raw_cm)) if raw_cm and str(raw_cm).isdigit() else None

    usd_rows: list[list[Any]] = []
    eur_rows: list[list[Any]] = []

    def append_quote(target: list[list[Any]], cents_val: int | float, tags: Iterable[str]) -> None:
        dedup_tags = list(dict.fromkeys(t for t in tags if t))
        entry = [cents_val, *dedup_tags]
        if entry not in target:
            target.append(entry)

    # --- USD (TCGCSV categoryId = 1) ---
    if tcg_pid is not None and tcg_pid in tcg_products:
        subtypes = tcg_products[tcg_pid]
        if is_etched_only and (tcg_etched_pid is None or tcg_etched_pid == tcg_pid):
            # Etched-only card whose primary tcgplayerProductId is the etched SKU.
            row_src = subtypes.get("foil") or subtypes.get("normal") or next(iter(subtypes.values()), None)
            if row_src is not None:
                sel = select_tcgplayer_magic_usd(row_src)
                if sel is not None:
                    m_cents, low_int = sel
                    q_tags = [
                        "variant:type:etched",
                        "variant:foil:etched",
                        f"variant:product:{tcg_pid}",
                        "variant:pricekey:etched",
                    ]
                    if low_int is not None:
                        q_tags.append(f"variant:low:{low_int}")
                    append_quote(usd_rows, m_cents, q_tags)
        elif is_foil_only and "foil" not in subtypes and "normal" in subtypes:
            # Rare TCGplayer listing quirk where a foil-only promo SKU is keyed under 'Normal'.
            sel = select_tcgplayer_magic_usd(subtypes["normal"])
            if sel is not None:
                m_cents, low_int = sel
                q_tags = [
                    "variant:type:foil",
                    *foil_extra_tags,
                    f"variant:product:{tcg_pid}",
                    "variant:pricekey:foil",
                ]
                if low_int is not None:
                    q_tags.append(f"variant:low:{low_int}")
                append_quote(usd_rows, m_cents, q_tags)
        else:
            if "normal" in subtypes and (has_nonfoil or not has_foil):
                sel = select_tcgplayer_magic_usd(subtypes["normal"])
                if sel is not None:
                    m_cents, low_int = sel
                    q_tags = [
                        "variant:type:non-foil",
                        f"variant:product:{tcg_pid}",
                        "variant:pricekey:normal",
                    ]
                    if low_int is not None:
                        q_tags.append(f"variant:low:{low_int}")
                    append_quote(usd_rows, m_cents, q_tags)
            if "foil" in subtypes:
                sel = select_tcgplayer_magic_usd(subtypes["foil"])
                if sel is not None:
                    m_cents, low_int = sel
                    q_tags = [
                        "variant:type:foil",
                        *foil_extra_tags,
                        f"variant:product:{tcg_pid}",
                        "variant:pricekey:foil",
                    ]
                    if low_int is not None:
                        q_tags.append(f"variant:low:{low_int}")
                    append_quote(usd_rows, m_cents, q_tags)
            if "foil-etched" in subtypes or "etched" in subtypes:
                src = subtypes.get("foil-etched") or subtypes.get("etched")
                if src is not None:
                    sel = select_tcgplayer_magic_usd(src)
                    if sel is not None:
                        m_cents, low_int = sel
                        q_tags = [
                            "variant:type:etched",
                            "variant:foil:etched",
                            f"variant:product:{tcg_pid}",
                            "variant:pricekey:etched",
                        ]
                        if low_int is not None:
                            q_tags.append(f"variant:low:{low_int}")
                        append_quote(usd_rows, m_cents, q_tags)

    if tcg_etched_pid is not None and tcg_etched_pid != tcg_pid and tcg_etched_pid in tcg_products:
        esub = tcg_products[tcg_etched_pid]
        row_src = (
            esub.get("foil-etched")
            or esub.get("etched")
            or esub.get("foil")
            or esub.get("normal")
            or next(iter(esub.values()), None)
        )
        if row_src is not None:
            sel = select_tcgplayer_magic_usd(row_src)
            if sel is not None:
                m_cents, low_int = sel
                q_tags = [
                    "variant:type:etched",
                    "variant:foil:etched",
                    f"variant:product:{tcg_etched_pid}",
                    "variant:pricekey:etched",
                ]
                if low_int is not None:
                    q_tags.append(f"variant:low:{low_int}")
                append_quote(usd_rows, m_cents, q_tags)

    # --- EUR (Cardmarket price_guide_1.json) ---
    if cm_pid is not None and cm_pid in cm_products:
        guide = cm_products[cm_pid]
        if has_nonfoil:
            eur_nf = select_cardmarket_magic_eur(guide, foil=False)
            if eur_nf is not None:
                append_quote(eur_rows, eur_nf, ["variant:type:non-foil", f"variant:product:{cm_pid}"])
        if has_foil:
            eur_f = select_cardmarket_magic_eur(
                guide,
                foil=True,
                allow_nonfoil_fallback_for_foil_only=not has_nonfoil,
            )
            if eur_f is not None:
                append_quote(
                    eur_rows,
                    eur_f,
                    ["variant:type:foil", *foil_extra_tags, f"variant:product:{cm_pid}"],
                )
        if has_etched and not has_foil:
            eur_e = select_cardmarket_magic_eur(
                guide,
                foil=True,
                allow_nonfoil_fallback_for_foil_only=not has_nonfoil,
            )
            if eur_e is not None:
                append_quote(
                    eur_rows,
                    eur_e,
                    ["variant:type:etched", "variant:foil:etched", f"variant:product:{cm_pid}"],
                )

    d_map: dict[str, list[list[Any]]] = {}
    if usd_rows:
        d_map["USD"] = usd_rows
    if eur_rows:
        d_map["EUR"] = eur_rows
    if not d_map:
        return None
    return {"d": d_map}


def valid_mtg_price_row(row: Mapping[str, Any]) -> bool:
    """Validate row against `DailyPriceMerge.kt`'s `validRow` & `validTag` contract."""
    if not isinstance(row, Mapping) or set(row.keys()) != {"d"}:
        return False
    d_obj = row.get("d")
    if not isinstance(d_obj, Mapping) or not d_obj or (set(d_obj.keys()) - {"USD", "EUR"}):
        return False
    for quotes in d_obj.values():
        if not isinstance(quotes, list) or not quotes:
            return False
        for quote in quotes:
            if not isinstance(quote, list) or len(quote) < 2:
                return False
            if positive_number(quote[0]) is None:
                return False
            for raw_tag in quote[1:]:
                if not isinstance(raw_tag, str) or not _TAG_RE.fullmatch(raw_tag):
                    return False
                _, cat, val = raw_tag.split(":")
                if cat == "type" and val not in VALID_MTG_PRINTING_TYPES:
                    return False
                if cat == "pricekey" and val not in VALID_MTG_PRICE_KEYS:
                    return False
                if cat == "low" and (not val.isdigit() or int(val) <= 0):
                    return False
    return True


def fetch_tcgcsv_magic_index(max_workers: int = 4) -> tuple[str, dict[int, dict[str, dict[str, Any]]]]:
    """Download TCGCSV `categoryId = 1` (Magic) groups and price tables politely."""
    ssl_ctx = ssl.create_default_context()
    lock = threading.Lock()
    ready_at = [0.0]
    local = threading.local()

    def get_bytes(url: str) -> bytes:
        parts = urlsplit(url)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        for attempt in range(4):
            try:
                with lock:
                    wait = ready_at[0] - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    delay = 0.08
                    try:
                        conn = getattr(local, "conn", None)
                        if conn is None:
                            conn = http.client.HTTPSConnection(parts.netloc, timeout=45, context=ssl_ctx)
                            local.conn = conn
                        conn.request("GET", target, headers={**HEADERS, "Connection": "keep-alive"})
                        resp = conn.getresponse()
                        status = resp.status
                        hdrs = resp.headers
                        if status == 429 or hdrs.get("Retry-After"):
                            ra = hdrs.get("Retry-After")
                            delay = max(600.0, float(int(ra)) if (ra and ra.isdigit()) else 600.0)
                    finally:
                        ready_at[0] = time.monotonic() + delay
                body = resp.read()
                if hdrs.get("Connection", "").lower() == "close":
                    conn.close()
                    local.conn = None
                if 200 <= status < 300:
                    return gzip.decompress(body) if hdrs.get("Content-Encoding") == "gzip" else body
                raise HTTPError(url, status, resp.reason, hdrs, None)
            except Exception:
                conn = getattr(local, "conn", None)
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass
                    local.conn = None
                if attempt == 3:
                    raise
                time.sleep(2**attempt)
        raise AssertionError("unreachable")

    updated_raw = get_bytes("https://tcgcsv.com/last-updated.txt").decode("utf-8").strip()
    usd_day = dt.date.fromisoformat(updated_raw[:10]).isoformat()

    groups_payload = json.loads(get_bytes(f"{TCGCSV_MAGIC_BASE}/groups"))
    group_ids = sorted({int(g["groupId"]) for g in groups_payload["results"] if int(g["groupId"]) > 0})

    products: dict[int, dict[str, dict[str, Any]]] = collections.defaultdict(dict)

    def fetch_group(gid: int) -> list[dict[str, Any]]:
        data = json.loads(get_bytes(f"{TCGCSV_MAGIC_BASE}/{gid}/prices"))
        return data.get("results") or []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        for rows in pool.map(fetch_group, group_ids):
            for row in rows:
                pid = row.get("productId")
                st = tag_part(row.get("subTypeName"))
                if isinstance(pid, int) and pid > 0 and st:
                    products[pid][st] = row
    return usd_day, dict(products)


def fetch_cardmarket_magic_guide() -> tuple[str, dict[int, dict[str, Any]]]:
    """Download Cardmarket S3 `price_guide_1.json` (Magic)."""
    req = Request(CARDMARKET_MAGIC_GUIDE, headers=HEADERS)
    with urlopen(req, timeout=60) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    guide = json.loads(raw)
    created = str(guide["createdAt"])
    norm_ts = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", created.replace("Z", "+00:00"))
    eur_day = dt.datetime.fromisoformat(norm_ts).astimezone(dt.timezone.utc).date().isoformat()
    by_id = {int(row["idProduct"]): row for row in guide["priceGuides"] if isinstance(row.get("idProduct"), int)}
    return eur_day, by_id


def load_mtg_cards_from_db(db_path: Path) -> list[dict[str, Any]]:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(cards)")}
        want = [
            c
            for c in (
                "id",
                "finishes",
                "promoTypes",
                "frameEffects",
                "tcgplayerProductId",
                "tcgplayerEtchedProductId",
                "cardmarketProductId",
                "isNonPriceable",
            )
            if c in cols
        ]
        return [dict(row) for row in conn.execute(f"SELECT {', '.join(want)} FROM cards ORDER BY id")]
    finally:
        conn.close()


def build_mtg_daily_snapshot(
    cards: Iterable[Mapping[str, Any]],
    *,
    usd_day: str,
    eur_day: str,
    tcg_products: Mapping[int, Mapping[str, Mapping[str, Any]]],
    cm_products: Mapping[int, Mapping[str, Any]],
    content_version: int = 1,
) -> tuple[dict[str, Any], dict[str, int]]:
    out_cards: dict[str, dict[str, Any]] = {}
    stats = collections.Counter()
    for card in cards:
        cid = str(card.get("id") or "").strip()
        if not cid:
            continue
        stats["total_cards"] += 1
        if bool(card.get("isNonPriceable") or card.get("is_non_priceable")):
            stats["non_priceable_cards"] += 1
        mapped = map_mtg_card_daily_price_row(card, tcg_products, cm_products)
        if mapped is None:
            stats["unpriced_cards"] += 1
            continue
        if not valid_mtg_price_row(mapped):
            raise ValueError(f"generated invalid MTG daily price row for {cid}: {mapped}")
        out_cards[cid] = mapped
        stats["priced_cards"] += 1
        if "USD" in mapped["d"]:
            stats["usd_priced_cards"] += 1
        if "EUR" in mapped["d"]:
            stats["eur_priced_cards"] += 1

    snapshot = {
        "schemaVersion": 1,
        "contentVersion": content_version,
        "updated": {"USD": usd_day, "EUR": eur_day},
        "cards": out_cards,
    }
    return snapshot, dict(stats)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build daily USD+EUR Magic price snapshot (#5).")
    parser.add_argument("--cards-db", type=Path, required=True, help="staged mtg cards.db")
    parser.add_argument("--output", type=Path, required=True, help="output prices.json path")
    parser.add_argument("--content-version", type=int, default=1)
    parser.add_argument("--workers", type=int, default=4)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cards = load_mtg_cards_from_db(args.cards_db)
    usd_day, tcg_products = fetch_tcgcsv_magic_index(max_workers=args.workers)
    eur_day, cm_products = fetch_cardmarket_magic_guide()
    snapshot, stats = build_mtg_daily_snapshot(
        cards,
        usd_day=usd_day,
        eur_day=eur_day,
        tcg_products=tcg_products,
        cm_products=cm_products,
        content_version=args.content_version,
    )
    raw = json.dumps(snapshot, separators=(",", ":"), allow_nan=False).encode("utf-8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(raw)
    gz = gzip.compress(raw, compresslevel=9, mtime=0)
    print(json.dumps({**stats, "raw_bytes": len(raw), "gzip9_bytes": len(gz)}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
