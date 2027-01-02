#!/usr/bin/env python3
"""Build Miror's daily USD and EUR price snapshots with Python 3.10+ and Git.

One run verifies every upstream input once and emits two artifacts (#11):

* ``prices.json`` -- the frozen schema 1 Pokemon feed read by every 0.17.x app and by the
  miror.dog/s viewer. Its envelope and rows are byte-compatible with the pre-1.0 publisher and
  are validated against 0.17.0's strict ``validRow`` (legacy printings and price keys only, no
  unknown per-card keys) before anything is written, so 0.17.x phones keep updating forever.
* ``prices-v2.json`` -- the 1.0 multi-game feed (schema 2): Pokemon rows plus Magic rows from
  ``build_mtg_daily_prices.py`` (TCGCSV category 1 Market + Low, never Mid; Cardmarket
  ``price_guide_1.json`` 30-day Trend/Average) mapped through the staged ``mtg`` pack's
  ``cards.db`` product IDs, compact per-card 7-day deltas (``"d7"``), per-game publish
  metadata (``sources`` within the first 1 KiB for the 5-minute watcher, ``games``,
  ``d7Window``) and daily ECB reference rates in the root ``"fx"`` object.

Upstream fetches run concurrently behind TCGCSV's shared politeness gate, large guides are
decompressed while streaming, and every per-source index is cached under a token derived from
its upstream timestamp so unchanged markets are reused across runs.
"""

import argparse
import gzip
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from sync_web_catalog import (
    CLASSIC_NUMBERS, FILES as PACK_FILES, KEY_OWNER, OUTPUT, PRICE_KEYS, USD_KEYS, add_product,
    candidate_remote_ids, detail_tags, detailed_eur, detailed_usd, parse_pack_tag,
    read_content_meta_set_id_map, tag_part, verify_release, _valid_product_tag,
)


DATABASE = "https://github.com/tcgdex/cards-database.git"
TCGCSV = "https://tcgcsv.com/tcgplayer/3"
TCGCSV_MTG = "https://tcgcsv.com/tcgplayer/1"
GUIDE = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_6.json"
GUIDE_MTG = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_1.json"
CK_PRICELIST_URL = "https://api.cardkingdom.com/api/v2/pricelist"
MIN_CK_CARDS = 80_000
CK_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
USER_AGENT = "MirorWebPriceSync/1.0 (+https://miror.dog)"
HEADERS = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
ATTRIBUTES = ("type", "subtype", "size", "stamp", "foil")
MIN_CARDS = 15_000
MIN_MTG_CARDS = 50_000
CREATED_AT_RE = re.compile(rb'"createdAt"\s*:\s*"([^"]+)"')
SOURCES_RE = re.compile(rb'"sources"\s*:\s*(\{[^{}]*\})')
V2_SCHEMA = 2
V3_SCHEMA = 3
FX_SCHEMA = 1
PER_GAME_MANIFEST_SCHEMA = 1
PER_GAME_ROOT_KEYS = [
    "schemaVersion", "game", "packTag", "packVersion", "packDbSha256",
    "sources", "updated", "coverage", "generatedAt", "d7Window", "fx", "cards",
]
# The watcher reads only this many bytes of prices-v2.json to compare upstream timestamps.
SOURCES_PREFIX_BYTES = 576  # Must fit the watcher's bytes=0-575 probe.
MTG_USD_FIELDS = ("marketPrice", "lowPrice", "directLowPrice")
MTG_EUR_FIELDS = (
    "trend", "avg30", "avg", "avg7", "avg1", "low",
    "trend-foil", "avg30-foil", "avg-foil", "avg7-foil", "avg1-foil", "low-foil",
)
MTG_MAP_FIELDS = (
    "id", "finishes", "promoTypes", "frameEffects", "tcgplayerProductId",
    "tcgplayerEtchedProductId", "cardmarketProductId", "isNonPriceable",
)
D7_TARGET_DAYS = 7
D7_MAX_DAYS = 14
HISTORY_KEEP_DAYS = 15
HISTORY_RE = re.compile(r"^(pokemon|mtg)-(usd|eur)-(\d{4}-\d{2}-\d{2})\.json\.gz$")
# Nominal daily upstream publish times (UTC): TCGCSV ~20:05, Cardmarket <= 01:44 (winter CET).
MARKET_PUBLISH_UTC = {"USD": (20, 5), "EUR": (1, 44)}
DEFAULT_GRACE_MINUTES = {"USD": 180, "EUR": 240}


def throttle_delay(header):
    # TCGCSV documents a ten-minute IP throttle. Honor a longer Retry-After.
    seconds = 600
    if header:
        try:
            delay = int(header) if header.isdecimal() else parsedate_to_datetime(header).timestamp() - time.time()
            seconds = max(seconds, delay)
        except (TypeError, ValueError, OverflowError):
            pass
    return seconds


tcgcsv_lock = Lock()
tcgcsv_ready = 0.0
tcgcsv_local = threading.local()
ssl_context = ssl.create_default_context()


def close_tcgcsv_conn():
    conn = getattr(tcgcsv_local, "conn", None)
    tcgcsv_local.conn = None
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass


def download_tcgcsv(url):
    global tcgcsv_ready
    parts = urlsplit(url)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    headers = {**HEADERS, "Connection": "keep-alive"}
    for attempt in range(4):
        reused = getattr(tcgcsv_local, "conn", None) is not None
        try:
            with tcgcsv_lock:
                while (wait := tcgcsv_ready - time.monotonic()) > 0:
                    time.sleep(wait)
                delay = 0.1
                try:
                    conn = getattr(tcgcsv_local, "conn", None)
                    if conn is None:
                        conn = http.client.HTTPSConnection("tcgcsv.com", timeout=45, context=ssl_context)
                        tcgcsv_local.conn = conn
                    conn.request("GET", target, headers=headers)
                    response = conn.getresponse()
                    status = response.status
                    reason = response.reason
                    resp_headers = response.headers
                    if status == 429 or resp_headers.get("Retry-After"):
                        delay = throttle_delay(resp_headers.get("Retry-After"))
                finally:
                    tcgcsv_ready = time.monotonic() + delay
            body = response.read()
            if resp_headers.get("Connection", "").lower() == "close":
                close_tcgcsv_conn()
            if 200 <= status < 300:
                if resp_headers.get("Content-Encoding") == "gzip":
                    return gzip.decompress(body)
                return body
            raise HTTPError(url, status, reason, resp_headers, None)
        except (OSError, HTTPException, EOFError, zlib.error) as exc:
            close_tcgcsv_conn()
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            # A stale keep-alive socket can EOF on reuse; retry immediately once.
            if reused and not isinstance(exc, HTTPError):
                continue
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def open_request(request):
    global tcgcsv_ready
    if request.host != "tcgcsv.com":
        return urlopen(request, timeout=45)
    # Hold the gate through response headers so a throttle takes effect before
    # the next start. Workers can still read and decode bodies concurrently.
    with tcgcsv_lock:
        while (wait := tcgcsv_ready - time.monotonic()) > 0:
            time.sleep(wait)
        delay = 0.1
        try:
            return urlopen(request, timeout=45)
        except HTTPError as exc:
            retry = (exc.headers or {}).get("Retry-After")
            if exc.code == 429 or retry:
                delay = throttle_delay(retry)
            raise
        finally:
            tcgcsv_ready = time.monotonic() + delay


def download(url, extra_headers=None):
    if extra_headers is None and urlsplit(url).hostname == "tcgcsv.com":
        return download_tcgcsv(url)
    headers = HEADERS if extra_headers is None else {**HEADERS, **extra_headers}
    for attempt in range(4):
        try:
            with open_request(Request(url, headers=headers)) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    return gzip.decompress(body)
                return body
        except (OSError, HTTPException, EOFError, zlib.error) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def download_json_stream(url):
    """Parse a large JSON document while gunzipping the socket incrementally.

    Never holds the compressed body and a second decompressed copy at the same time, which
    halves peak memory for the multi-megabyte Cardmarket guides.
    """
    for attempt in range(4):
        try:
            with open_request(Request(url, headers=HEADERS)) as response:
                stream = (gzip.GzipFile(fileobj=response)
                          if response.headers.get("Content-Encoding") == "gzip" else response)
                return json.load(stream)
        except (OSError, HTTPException, EOFError, zlib.error) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def tcgcsv_rows(endpoint, base=TCGCSV):
    data = json.loads(download(f"{base}/{endpoint}"))
    rows = data["results"]
    if (data.get("success") is not True or data.get("errors") or not isinstance(rows, list)
            or data.get("totalItems", len(rows)) != len(rows)):
        raise ValueError(f"Incomplete TCGCSV response for {endpoint}")
    return rows


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def usd_amount(row):
    # A market price reflects sales. One high listing can set every ask on a
    # thinly traded printing (e.g. product 106999, first edition holo).
    if positive(row.get("marketPrice")):
        return row["marketPrice"]
    for field_name in ("midPrice", "lowPrice", "directLowPrice"):
        value = row.get(field_name)
        if positive(value) and value < 10_000:
            return value
    return None


def tcgcsv_group_ids(base):
    groups = {row["groupId"] for row in tcgcsv_rows("groups", base)}
    if not groups or not all(type(g) is int and g > 0 for g in groups):
        raise ValueError(f"Invalid TCGCSV groups for {base}")
    return sorted(groups)


def usd_index(workers=4):
    groups = tcgcsv_group_ids(TCGCSV)
    print(f"Downloading {len(groups)} Pokemon groups", flush=True)
    products = defaultdict(dict)
    skipped = Counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for rows in pool.map(tcgcsv_rows, [f"{g}/prices" for g in groups]):
            for row in rows:
                product = row["productId"]
                key = tag_part(row["subTypeName"])
                if key not in USD_KEYS:
                    skipped[key] += 1
                    continue
                if amount := usd_amount(row):
                    products[product][key] = {"productId": product, "marketPrice": amount}
    if skipped:
        print("Unrecognized TCGCSV subtypes:", dict(skipped))
    return products


def mtg_usd_index(workers=4):
    """TCGCSV category 1 (Magic): keep only Market, Low and Direct Low per product subtype.

    Mid is discarded at ingestion so no downstream path can ever default to it.
    """
    groups = tcgcsv_group_ids(TCGCSV_MTG)
    print(f"Downloading {len(groups)} Magic groups", flush=True)
    products = defaultdict(dict)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        endpoints = [f"{g}/prices" for g in groups]
        for rows in pool.map(lambda endpoint: tcgcsv_rows(endpoint, TCGCSV_MTG), endpoints):
            for row in rows:
                product = row.get("productId")
                subtype = tag_part(row.get("subTypeName"))
                if type(product) is not int or product <= 0 or not subtype:
                    continue
                compact = {k: row[k] for k in MTG_USD_FIELDS if positive(row.get(k))}
                if compact:
                    products[product][subtype] = compact
    return products


def mtg_eur_index(guide):
    index = {}
    for row in guide["priceGuides"]:
        product = row.get("idProduct")
        if type(product) is not int or product <= 0:
            continue
        compact = {k: row[k] for k in MTG_EUR_FIELDS if positive(row.get(k))}
        if compact:
            index[product] = compact
    return index


# Read the object literals as data only. Discard comments and leave expressions,
# imports, spreads and references unresolved. Never load the upstream toolchain.
TOKENS = re.compile(
    r"""//[^\n]*|/\*.*?\*/|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`|\w+|[^\s]""", re.S
)


def literal(tokens):
    """Decode only strings, unsigned integers, arrays and literal object fields."""
    if len(tokens) == 1:
        token = tokens[0]
        if token[:1] in ("'", '"', "`"):
            return re.sub(r"\\(['\"`\\])", r"\1", token[1:-1])
        return int(token) if token.isdecimal() else None
    if not tokens or (tokens[0], tokens[-1]) not in (("{", "}"), ("[", "]")):
        return None
    obj, items = {}, []
    depth, start = 0, 1
    for i in range(1, len(tokens)):
        token = tokens[i]
        if depth == 0 and (token == "," or i == len(tokens) - 1):
            if tokens[0] == "[" and start < i:
                items.append(literal(tokens[start:i]))
            elif start + 2 < i and tokens[start + 1] == ":":
                key = tokens[start].strip("'\"")
                obj[key] = literal(tokens[start + 2:i])
            start = i + 1
        elif token in ("{", "[", "("):
            depth += 1
        elif token in ("}", "]", ")"):
            depth -= 1
    return items if tokens[0] == "[" else obj


def read_data(path):
    if path.is_symlink():
        raise ValueError("Unexpected symlink in card data")
    tokens = [t for t in TOKENS.findall(path.read_text(encoding="utf-8"))
              if not t.startswith(("//", "/*"))]
    for i, token in enumerate(tokens):
        if token == "{" and i and tokens[i - 1] in ("=", "default"):
            end = len(tokens) - tokens[::-1].index("}")
            return literal(tokens[i:end])
    return {}


def remote_paths(repo):
    root = repo / "data"
    if root.is_symlink():
        raise ValueError("Invalid data directory")
    paths = {}
    for series in root.iterdir():
        if series.is_symlink() or not series.is_dir():
            continue
        for path in series.glob("*.ts"):
            folder = path.with_suffix("")
            if folder.is_symlink() or not folder.is_dir():
                continue
            group = read_data(path).get("id")
            if not group:
                continue
            for card in folder.glob("*.ts"):
                key = f"{group}-{card.stem}"
                if key.lower() in paths:
                    raise ValueError(f"Duplicate remote identity: {key}")
                paths[key.lower()] = (key, card)
    return paths


def preferred_id(card_id, mapping):
    """Mirror viewer.js priceRemoteId for the primary single-request ID."""
    code, dash, number = card_id.partition("-")
    if not dash or re.fullmatch(r"swsh\d+tg", code, re.I):
        return card_id
    group = mapping.get(code) or re.sub(
        r"^me(\d+)", lambda m: "me" + m[1].zfill(2), code, flags=re.I)
    code = code.lower()
    digits = re.sub(r"\D", "", number)
    if code.endswith(("tg", "gg")):
        if digits and int(digits) <= 0x7fffffff:
            number = code[-2:].upper() + str(int(digits)).zfill(2)
    elif code == "cel25c":
        if number in CLASSIC_NUMBERS:
            group, number = "cel25cc", CLASSIC_NUMBERS[number]
    elif code == "ex10" and not digits:
        group = "exu"
    else:
        number = number.lstrip("0") or "0"
        if number.isdecimal() and re.fullmatch(
                r"30thc?|me.*|[rz]?sv.*|pgo|swsh(?:9|10|11|12|12pt5)", code):
            number = number.zfill(3)
        elif re.fullmatch(r"(?:bwp-BW|ecard[23]-H)\d+", card_id, re.I):
            number = re.sub(r"\d+$", lambda m: str(int(m[0])).zfill(2), number)
    return f"{group}-{number}"


def card_path(card_id, mapping, paths):
    # Never reduce a prefixed or suffixed local ID to its digits. H01 and
    # 1 in Skyridge, for example, identify completely different cards.
    candidates = candidate_remote_ids(card_id, mapping)
    preferred = preferred_id(card_id, mapping).lower()
    if preferred in candidates and preferred in paths:
        return paths[preferred][1]
    matches = [paths[key][1] for key in candidates if key in paths]
    return matches[0] if len(matches) == 1 else None


def name_key(value):
    # The English feed omits the LV.X suffix and sometimes adds a qualifier.
    text = unicodedata.normalize("NFKD", value).lower()
    text = re.sub(r"[\u2605\u2606]", "star", text).replace("imposter", "impostor")
    text = re.sub(r"\s+\([^\d()]+\)$", "", text)
    text = re.sub(r"^basic (.* energy)$", r"\1", text)
    return re.sub("[^a-z0-9]", "", text).removesuffix("lvx")


def daily_products(details):
    # A product shared across printings needs a matching USD key when a sibling
    # owns that key. Unclaimed keys (e.g. Master Ball Reverse or Cracked Ice
    # Holo under reverse-holofoil) remain available, matching live Kotlin/JS.
    eur_plain_normal = set()
    eur_reverse = set()
    eur_non_reverse = set()
    for detail, _ in details:
        eur_product = detail["thirdParty"].get("cardmarket")
        if eur_product is not None and str(eur_product).strip():
            kind = (detail.get("type") or "").lower()
            if kind == "reverse":
                eur_reverse.add(eur_product)
            else:
                eur_non_reverse.add(eur_product)
                if kind == "normal":
                    tags = detail_tags({k: detail[k] for k in ATTRIBUTES if k in detail})
                    if not any(t.startswith("variant:stamp:") for t in tags):
                        eur_plain_normal.add(eur_product)

    printing_keys = set()
    pending = []
    for detail, pricing in details:
        kind = (detail.get("type") or "").lower()
        tags = detail_tags({k: detail[k] for k in ATTRIBUTES if k in detail})
        us = pricing["tcgplayer"] or {}
        # Keep first-edition aggregates available without attaching them to
        # an unstamped detail when its unlimited quote is absent.
        if not any(tag in tags for tag in ("variant:stamp:1st-edition", "variant:stamp:first-edition",
                                           "variant:stamp:firstedition")):
            us = {k: v for k, v in us.items() if USD_KEYS[k] not in ("f", "F")}
        usd_sel = detailed_usd(us, kind, tags)
        if usd_sel:
            usd_pid = tag_part(usd_sel[1]) if usd_sel[1] is not None else ""
            printing_keys.add((usd_pid, kind))
        eur_product = detail["thirdParty"].get("cardmarket")
        has_normal = eur_product in eur_plain_normal and eur_product not in eur_reverse
        is_shared = not eur_product or eur_product in eur_non_reverse
        eur_sel = detailed_eur(pricing["cardmarket"] or {}, kind, has_normal, is_shared)
        pending.append((kind, tags, usd_sel, eur_sel))

    rows = defaultdict(list)
    compact = [None, None]
    simple = True
    for kind, tags, usd_sel, eur_sel in pending:
        if usd_sel:
            usd_pid = tag_part(usd_sel[1]) if usd_sel[1] is not None else ""
            owner = KEY_OWNER.get(USD_KEYS.get(usd_sel[2]))
            if usd_pid and owner and owner != kind and (usd_pid, owner) in printing_keys:
                usd_sel = None
        selections = (usd_sel, eur_sel)
        for i, selection in enumerate(selections):
            if not selection:
                continue
            amount, product, key = selection
            currency = ("USD", "EUR")[i]
            product_id = tag_part(product) if product is not None else ""
            quote = [amount, *tags]
            if product_id:
                quote.append("variant:product:" + product_id)
            if key:
                quote.append("variant:pricekey:" + key)
            quote = [amount, *(tag for tag in quote[1:] if _valid_product_tag(tag))]
            if len(quote) == 1 or quote in rows[currency]:
                continue
            rows[currency].append(quote)
            if compact[i] is None:
                compact[i] = [product_id]
            if (tags != [f"variant:type:{kind}"] or kind not in ("normal", "holo", "reverse")
                    or product_id != compact[i][0] or (key and USD_KEYS.get(key) not in tuple("nuhlrfF"))):
                simple = False
            else:
                item = [amount, USD_KEYS[kind]]
                if key:
                    item.append(USD_KEYS[key])
                compact[i].append(item)
    if not rows:
        return {}
    # Even equal amounts need their own per-market printing lists.
    return {"p": compact} if simple else {"d": dict(rows)}


def price_data(card, usd, eur):
    def markets(ids):
        if not isinstance(ids, dict):
            return {}
        return {"tcgplayer": usd.get(ids.get("tcgplayer")),
                "cardmarket": eur.get(ids.get("cardmarket"))}

    prices, details, aggregates = {}, [], {}
    add_product(prices, markets(card.get("thirdParty")))
    variants = card.get("variants")
    if isinstance(variants, list):
        for variant in variants:
            if not isinstance(variant, dict) or not isinstance(variant.get("thirdParty"), dict):
                continue
            pricing = markets(variant["thirdParty"])
            add_product(aggregates, pricing)
            details.append((variant, pricing))
    products = daily_products(details)
    # Keep the actual root fields. Avoid sending a second aggregate copy of
    # each detailed quote. Edition selection can use an aggregate even when
    # the stamped detail is missing.
    compact = products.get("p", [None, None])
    detailed = products.get("d", {})
    supplied = {USD_KEYS[tag.removeprefix("variant:pricekey:")]
                for _, *tags in detailed.get("USD", []) for tag in tags
                if tag.startswith("variant:pricekey:")}
    if isinstance(compact[0], list):
        supplied.update(key for _, _, key in compact[0][1:])
    if detailed.get("USD") or compact[0] is not None:
        # Avoid leaking phantom non-edition USD subtypes (e.g. Normal on Holo-only
        # products) when detailed physical variants already enumerate the card.
        # If detailed quotes only emitted 1st Edition (e.g. TCGdex printing-type
        # typo on WOTC Unlimited), preserve today's live Unlimited u/l quotes too.
        keep_usd = {"f", "F"} if (supplied - {"f", "F"}) else {"f", "F", "u", "l"}
        for key in set(PRICE_KEYS["USD"]) - keep_usd:
            aggregates.pop(key, None)
        root_usd = card.get("thirdParty", {}).get("tcgplayer") if isinstance(card.get("thirdParty"), dict) else None
        detail_usd_ids = {d["thirdParty"].get("tcgplayer") for d, _ in details}
        drop_from_prices = (set(PRICE_KEYS["USD"]) - keep_usd) if root_usd in detail_usd_ids else (supplied - keep_usd)
        for key in drop_from_prices:
            prices.pop(key, None)
    else:
        for key in supplied - {"f", "F"}:
            aggregates.pop(key, None)
    if detailed.get("EUR") or compact[1] is not None:
        for key in PRICE_KEYS["EUR"]:
            aggregates.pop(key, None)
    return aggregates | prices | products


def load_tcgdex_cards(catalog, repo):
    paths = remote_paths(repo)
    matched, skipped = {}, Counter()
    for card_id, row in catalog["cards"].items():
        if row[2] not in catalog["sets"]:
            raise ValueError(f"Unknown catalog set for {card_id}")
        path = card_path(card_id, catalog["setIdMap"], paths)
        if not path:
            skipped["missing or ambiguous ID"] += 1
            continue
        card = read_data(path)
        name = card.get("name")
        english = name.get("en") if isinstance(name, dict) else None
        if not isinstance(english, str) or not english or name_key(english) != name_key(row[0]):
            skipped["name mismatch"] += 1
            continue
        matched[card_id] = {
            "name": {"en": english},
            "thirdParty": card.get("thirdParty"),
            "variants": card.get("variants"),
        }
    return matched, skipped


def price_matched_cards(matched, skipped_base, usd, eur):
    cards = {}
    skipped = Counter(skipped_base)
    for card_id, card in matched.items():
        prices = price_data(card, usd, eur)
        if prices:
            cards[card_id] = prices
        else:
            skipped["no quote"] += 1
    print("Withheld:", dict(skipped))
    return cards


def build_cards(catalog, repo, usd, eur):
    matched, skipped = load_tcgdex_cards(catalog, repo)
    return price_matched_cards(matched, skipped, usd, eur)


# Mirror viewer.js validPriceData and 0.17.0's DailyPriceMerge.validRow. A bad entry
# invalidates the whole download on every 0.17.x phone, so these sets are frozen.
PRINTINGS = {"normal", "standard", "holo", "holofoil", "reverse",
             "reverse-holo", "reverse-holofoil", "metal", "lenticular"}
LEGACY_ROOT_KEYS = {"schemaVersion", "contentVersion", "updated", "sources", "cards"}
# 1.0's DailyPriceMerge.kt (printings / priceKeys) for schema 2 rows (#5 Magic finishes).
V2_PRINTINGS = PRINTINGS | {"non-foil", "nonfoil", "foil", "etched", "foil-etched", "surge-foil", "textured-foil"}
V2_PRICE_KEYS = set(USD_KEYS) | {"firstedition", "firsteditionholofoil", "foil", "etched", "foil-etched"}
V2_ROOT_KEYS = ["schemaVersion", "contentVersion", "sources", "updated", "games",
                "generatedAt", "d7Window", "fx", "cards"]
MAX_SAFE_CENTS = 9_007_199_254_740_991


def valid_tag(value, v2=False):
    if not isinstance(value, str) or not re.fullmatch(r"variant:[a-z0-9-]+:[a-z0-9-]+", value):
        return False
    _, key, part = value.split(":")
    if key == "type":
        return part in (V2_PRINTINGS if v2 else PRINTINGS)
    if key == "pricekey":
        if v2:
            return part in V2_PRICE_KEYS
        return part in USD_KEYS or part in ("firstedition", "firsteditionholofoil")
    if v2 and key == "low":
        return part.isdecimal() and int(part) > 0
    return True


def valid_cents(value):
    # 0.17.0 rejects overflow and positive amounts that round to zero after division.
    return type(value) in (int, float) and 0 < value < MAX_SAFE_CENTS and value / 100 > 0


def valid_compact(product, index):
    if product is None or valid_cents(product):
        return True
    return (isinstance(product, list) and len(product) >= 2 and isinstance(product[0], str)
            and all(isinstance(row, list) and len(row) == 3 - index and valid_cents(row[0])
                    and row[1] in ("n", "h", "r") and (index or row[2] in tuple("nuhlrfF"))
                    for row in product[1:]))


def valid_d7(value):
    return (isinstance(value, list) and len(value) == 2 and value != [None, None]
            and all(item is None or (type(item) is int and abs(item) < MAX_SAFE_CENTS) for item in value))


def valid_price_data(prices, v2=False):
    if not isinstance(prices, dict) or ("d" in prices and "p" in prices):
        return False
    for key, value in prices.items():
        if key == "d":
            if not isinstance(value, dict) or not value or value.keys() - {"USD", "EUR"}:
                return False
            for quotes in value.values():
                if not isinstance(quotes, list) or not quotes:
                    return False
                if not all(isinstance(q, list) and len(q) >= 2 and valid_cents(q[0])
                           and all(valid_tag(tag, v2) for tag in q[1:]) for q in quotes):
                    return False
        elif key == "p":
            if not (isinstance(value, list) and len(value) == 2 and value != [None, None]
                    and all(valid_compact(item, i) for i, item in enumerate(value))):
                return False
        elif v2 and key == "d7":
            if not valid_d7(value):
                return False
        elif (key not in PRICE_KEYS["USD"] and key not in PRICE_KEYS["EUR"]) or not valid_cents(value):
            return False
    # A row must carry at least one quote; d7 alone is not a price.
    return any(key != "d7" for key in prices)


def valid_day(value):
    # Python 3.11+ also parses compact and week dates. Require YYYY-MM-DD.
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def market_coverage(cards):
    usable = {"USD": set(PRICE_KEYS["USD"]), "EUR": set("ate") | set("ATE")}
    coverage = Counter()
    for prices in cards.values():
        for i, currency in enumerate(usable):
            if (prices.get("p", [None, None])[i] or currency in prices.get("d", {})
                    or prices.keys() & usable[currency]):
                coverage[currency] += 1
    return coverage


def verify_snapshot(snapshot, minimum):
    if not isinstance(snapshot, dict):
        raise ValueError("Invalid price snapshot")
    schema = snapshot.get("schemaVersion")
    version = snapshot.get("contentVersion")
    if (type(schema) is not int or schema != 1
            or type(version) is not int or not 0 < version < 2 ** 53):
        raise ValueError("Invalid price snapshot version")
    usable = {"USD": set(PRICE_KEYS["USD"]), "EUR": set("ate")}
    updated = snapshot.get("updated")
    if not isinstance(updated, dict) or updated.keys() != usable.keys():
        raise ValueError("Expected only USD and EUR price dates")
    for currency, value in updated.items():
        if not valid_day(value):
            raise ValueError(f"Invalid {currency} price date")
    cards = snapshot.get("cards")
    if not isinstance(cards, dict) or not cards:
        raise ValueError("Expected a nonempty map of priced cards")
    if len(cards) < minimum:
        raise ValueError(f"Expected at least {minimum} priced cards, got {len(cards)}")
    coverage = Counter()
    for card_id, prices in cards.items():
        # JavaScript trim() also treats the byte order mark as whitespace.
        if not isinstance(card_id, str) or not card_id or card_id != card_id.strip().strip("\ufeff"):
            raise ValueError("Invalid price snapshot card ID")
        if not prices or not valid_price_data(prices):
            raise ValueError(f"Invalid prices for {card_id}: {prices}")
        for i, currency in enumerate(usable):
            if (prices.get("p", [None, None])[i] or currency in prices.get("d", {})
                    or prices.keys() & usable[currency]):
                coverage[currency] += 1
    # A single feed can cover nearly the entire catalog even if the other breaks.
    if min(coverage["USD"], coverage["EUR"]) < min(minimum, MIN_CARDS):
        raise ValueError(f"Insufficient coverage for one or both markets: {coverage}")
    print("Market coverage:", dict(coverage))


def verify_legacy_017(snapshot):
    """Fail closed unless every 0.17.0 phone would accept the whole legacy download."""
    if set(snapshot) - LEGACY_ROOT_KEYS:
        raise ValueError(f"Unexpected legacy root keys: {sorted(set(snapshot) - LEGACY_ROOT_KEYS)}")
    for card_id, prices in snapshot["cards"].items():
        if card_id.startswith("mtg:") or ":" in card_id:
            raise ValueError(f"Non-Pokemon card in legacy prices.json: {card_id}")
        if not valid_price_data(prices, v2=False):
            raise ValueError(f"0.17.0 would reject legacy row {card_id}: {prices}")


def game_of(card_id):
    return "mtg" if card_id.startswith("mtg:") else "pokemon"


def verify_snapshot_v2(snapshot, min_cards=None):
    """Validate prices-v2.json against 1.0's DailyPriceFeed contract (rows, d7, envelope)."""
    min_cards = min_cards or {}
    if not isinstance(snapshot, dict) or list(snapshot) != V2_ROOT_KEYS:
        raise ValueError(f"Unexpected prices-v2.json envelope: {list(snapshot) if isinstance(snapshot, dict) else snapshot}")
    version = snapshot["contentVersion"]
    if snapshot["schemaVersion"] != V2_SCHEMA or type(version) is not int or not 0 < version < 2 ** 53:
        raise ValueError("Invalid prices-v2.json version")
    updated = snapshot["updated"]
    if not isinstance(updated, dict) or set(updated) != {"USD", "EUR"} or not all(map(valid_day, updated.values())):
        raise ValueError("Invalid prices-v2.json market dates")
    sources = snapshot["sources"]
    if not isinstance(sources, dict) or not all(isinstance(v, str) and v for v in sources.values()):
        raise ValueError("Invalid prices-v2.json sources")
    prefix = json.dumps({k: snapshot[k] for k in V2_ROOT_KEYS[:3]}, separators=(",", ":")).encode()
    if len(prefix) > SOURCES_PREFIX_BYTES - 16:
        raise ValueError("prices-v2.json sources exceed the watcher's 576-byte preflight slice")
    games = snapshot["games"]
    if not isinstance(games, dict) or not games or set(games) - {"pokemon", "mtg"}:
        raise ValueError("Invalid prices-v2.json games")
    for game, meta in games.items():
        dates = meta.get("updated") if isinstance(meta, dict) else None
        if not isinstance(dates, dict) or set(dates) != {"USD", "EUR"} or not all(map(valid_day, dates.values())):
            raise ValueError(f"Invalid {game} market dates")
        for market in ("USD", "EUR"):
            if updated[market] > dates[market]:
                raise ValueError(f"Root {market} date is newer than {game}'s")
    if snapshot["fx"] is not None and not isinstance(snapshot["fx"], dict):
        raise ValueError("Invalid fx slot")
    window = snapshot["d7Window"]
    if not isinstance(window, dict) or not isinstance(window.get("games"), dict):
        raise ValueError("Invalid d7Window")
    cards = snapshot["cards"]
    if not isinstance(cards, dict) or not cards:
        raise ValueError("Expected a nonempty map of priced cards")
    per_game = defaultdict(dict)
    for card_id, prices in cards.items():
        if not isinstance(card_id, str) or not card_id or card_id != card_id.strip().strip("\ufeff"):
            raise ValueError("Invalid price snapshot card ID")
        if not valid_price_data(prices, v2=True):
            raise ValueError(f"Invalid prices-v2 row for {card_id}: {prices}")
        game = game_of(card_id)
        if game not in games:
            raise ValueError(f"{card_id} belongs to an undeclared game")
        per_game[game][card_id] = prices
    for game in games:
        rows = per_game.get(game, {})
        minimum = min_cards.get(game, 1)
        if len(rows) < minimum:
            raise ValueError(f"Expected at least {minimum} priced {game} cards, got {len(rows)}")
        coverage = market_coverage(rows)
        if min(coverage["USD"], coverage["EUR"]) < min(minimum, MIN_CARDS):
            raise ValueError(f"Insufficient {game} coverage for one or both markets: {dict(coverage)}")
        if games[game].get("cards") != len(rows):
            raise ValueError(f"{game} card count metadata mismatch")
    return {game: dict(market_coverage(rows)) for game, rows in per_game.items()}


def previous_snapshot(location):
    if not location:
        return None
    location = str(location)
    raw = download(location) if location.startswith(("https://", "http://")) else Path(location).read_bytes()
    snapshot = json.loads(raw)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("sources"), dict):
        raise ValueError("Missing previous source timestamps")
    return snapshot


def previous_snapshot_v2(location):
    """A missing or malformed prior prices-v2.json only forces a rebuild; never a failure."""
    if not location:
        return None
    if not str(location).startswith(("https://", "http://")) and not Path(location).is_file():
        return None
    try:
        snapshot = previous_snapshot(location)
    except (OSError, HTTPException, ValueError) as exc:
        print(f"::warning title=prices-v2.json::Ignoring unreadable previous prices-v2.json ({exc})")
        return None
    return snapshot if snapshot.get("schemaVersion") == V2_SCHEMA else None


def source_time(value):
    if not isinstance(value, str):
        raise ValueError("Invalid price source timestamp")
    # Python 3.10 requires a colon in a numeric UTC offset.
    normalized = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value.replace("Z", "+00:00"))
    stamp = datetime.fromisoformat(normalized)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def utc_day(value):
    return source_time(value).astimezone(timezone.utc).date().isoformat()


def remote_head(url=DATABASE):
    out = subprocess.check_output(["git", "ls-remote", url, "HEAD"], text=True, timeout=30).strip()
    commit = out.split()[0] if out else ""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"Invalid remote HEAD for {url}: {out!r}")
    return commit


def probe_cardmarket_created_at(url=GUIDE):
    """Read createdAt from the first 256 bytes via HTTP Range, falling back to full download."""
    try:
        req = Request(url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-255"})
        with open_request(req) as response:
            prefix = response.read(512)
            if response.headers.get("Content-Encoding") == "gzip":
                if response.status == 200:
                    guide = json.loads(gzip.decompress(prefix + response.read()))
                    return guide["createdAt"], guide
                prefix = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(prefix, 256)
            match = CREATED_AT_RE.search(prefix)
            if match and response.status == 206:
                return match.group(1).decode("ascii"), None
            if response.status == 200:
                full = prefix + response.read()
                guide = json.loads(full)
                return guide["createdAt"], guide
    except (OSError, HTTPException, EOFError, zlib.error, UnicodeDecodeError, ValueError, KeyError):
        pass
    guide = download_json_stream(url)
    return guide["createdAt"], guide


def cache_token(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def read_gzip_json(path):
    if not path or not path.is_file():
        return None
    try:
        with gzip.open(path, "rb") as stream:
            return json.load(stream)
    except (OSError, EOFError, zlib.error, ValueError):
        return None


def write_gzip_json(path, payload):
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    compressed = gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"), compresslevel=6, mtime=0)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(compressed)
        temp_path = Path(tmp.name)
    temp_path.replace(path)


def atomic_write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        pending = Path(temp) / path.name
        pending.write_bytes(raw)
        pending.replace(path)


class Profile:
    """Wall-clock timings for every fetch/build stage (printed and written to the health report)."""

    def __init__(self):
        self.started = time.monotonic()
        self.stages = {}
        self._lock = Lock()

    def run(self, name, fn, *args, **kwargs):
        start = time.monotonic()
        try:
            return fn(*args, **kwargs)
        finally:
            with self._lock:
                self.stages[name] = round(time.monotonic() - start, 3)

    def total(self):
        return round(time.monotonic() - self.started, 3)


# --- Magic: staged mtg pack product-ID map -------------------------------------------------

_MTG_MAPPER = None


def mtg_mapper():
    """Import build_mtg_daily_prices from this directory, or from the 1.0 repo when staged there."""
    global _MTG_MAPPER
    if _MTG_MAPPER is not None:
        return _MTG_MAPPER
    here = Path(__file__).resolve().parent
    for candidate in (here, *[p / "scripts" / "ContentUpdate" for p in here.parents]):
        if (candidate / "build_mtg_daily_prices.py").is_file():
            if str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
            break
    import build_mtg_daily_prices as module  # noqa: E402  (located above)
    _MTG_MAPPER = module
    return module


def file_sha256(path):
    sha = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1 << 20):
            sha.update(chunk)
    return sha.hexdigest()


def mtg_pack_entry(manifest):
    """Return (tag, cards.db file entry) for the published mtg pack, or None if not published."""
    pack = (manifest.get("packs") or {}).get("mtg") if isinstance(manifest, dict) else None
    if not isinstance(pack, dict):
        return None
    for entry in pack.get("files") or []:
        if isinstance(entry, dict) and entry.get("name") == "cards.db":
            if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("rawSha256", "")).lower()):
                raise ValueError("Invalid mtg cards.db digest in packs-manifest.json")
            return str(pack.get("tag") or f"mtg-v{pack.get('version')}"), entry
    return None


def pokemon_pack_entry(manifest):
    """Return (tag, version, cards.db entry, all_file_entries) for the published pokemon pack, or None."""
    pack = (manifest.get("packs") or {}).get("pokemon") if isinstance(manifest, dict) else None
    if not isinstance(pack, dict):
        return None
    files = [e for e in (pack.get("files") or []) if isinstance(e, dict)]
    by_name = {e.get("name"): e for e in files if e.get("name")}
    entry = by_name.get("cards.db")
    if not entry:
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("rawSha256", "")).lower()):
        raise ValueError("Invalid pokemon cards.db digest in packs-manifest.json")
    tag = str(pack.get("tag") or f"pokemon-v{pack.get('version')}")
    _, version = parse_pack_tag(tag, expected_pack_id="pokemon")
    return tag, version, entry, by_name


@dataclass
class PokemonSource:
    pack: str
    version: int
    db_sha256: str
    db_path: Path | None = None
    entry: dict | None = None
    file_entries: dict | None = None


def pokemon_source(args):
    db = getattr(args, "pokemon_pack_db", None)
    if db:
        path = Path(db)
        tag = getattr(args, "pokemon_pack", None)
        if tag:
            _, version = parse_pack_tag(tag, expected_pack_id="pokemon")
        else:
            version = 15
            tag = f"pokemon-v{version}"
        return PokemonSource(pack=tag, version=version, db_sha256=file_sha256(path), db_path=path)
    manifest_path = getattr(args, "packs_manifest", None)
    if not manifest_path or not Path(manifest_path).is_file():
        return None
    found = pokemon_pack_entry(json.loads(Path(manifest_path).read_bytes()))
    if found is None:
        return None
    tag, version, entry, by_name = found
    return PokemonSource(
        pack=tag, version=version, db_sha256=entry["rawSha256"].lower(),
        entry=entry, file_entries=by_name,
    )


def _overlay_pokemon_from_db(db_path, base_catalog, source):
    """Union new pokemon-v15+ cards and content_meta.set_id_map_json into a copy of catalog."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro&immutable=1"
    merged_sets = dict(base_catalog.get("sets") or {})
    merged_map = dict(base_catalog.get("setIdMap") or {})
    merged_cards = dict(base_catalog.get("cards") or {})
    added = 0
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db_map = read_content_meta_set_id_map(db)
        if db_map:
            merged_map.update(db_map)
        for row in db.execute(
            "SELECT id, name, number, setId, setName, releaseDate, printedTotal, smallImage, largeImage FROM cards"
        ):
            card_id = row["id"]
            set_id = row["setId"]
            if set_id and set_id not in merged_sets:
                merged_sets[set_id] = [row["setName"], row["releaseDate"], row["printedTotal"]]
            if card_id not in merged_cards:
                merged_cards[card_id] = [
                    row["name"], row["number"], set_id, 0,
                    row["smallImage"] or "", row["largeImage"] or "", {},
                ]
                added += 1
    out = dict(base_catalog)
    out["contentVersion"] = max(int(base_catalog.get("contentVersion", 0)), int(source.version))
    out["sets"] = merged_sets
    out["setIdMap"] = merged_map
    out["cards"] = merged_cards
    print(f"Pokemon pack {source.pack}: merged {added:,} new cards, {len(merged_map)} setIdMap entries", flush=True)
    return out


def load_pokemon_pack_catalog(source, base_catalog):
    """Verify and union a signed pokemon-v<N> pack into the catalog used for pricing."""
    if source.db_path is not None:
        release_dir = source.db_path.parent
        if all((release_dir / name).is_file() for name in PACK_FILES):
            verify_release(release_dir, source.version, pack_id="pokemon", format_gen=1)
        return _overlay_pokemon_from_db(source.db_path, base_catalog, source)
    with tempfile.TemporaryDirectory(prefix="miror-pokemon-") as temp:
        release_dir = Path(temp)
        by_name = source.file_entries or {}
        for name in PACK_FILES:
            entry = by_name.get(name)
            if not entry:
                raise ValueError(f"Pokemon pack {source.pack} missing manifest file entry {name} for sig-v2 verification")
            if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("rawSha256", "")).lower()):
                raise ValueError(f"Invalid digest for {source.pack}/{name} in packs-manifest.json")
            fetch_pack_cards_db(entry, release_dir / name)
        verify_release(release_dir, source.version, pack_id="pokemon", format_gen=1)
        return _overlay_pokemon_from_db(release_dir / "cards.db", base_catalog, source)


@dataclass
class MtgSource:
    pack: str
    db_sha256: str
    db_path: Path | None = None
    entry: dict | None = None

    @property
    def map_key(self):
        return f"mtg-map-{self.db_sha256[:16]}"


def mtg_source(args):
    db = getattr(args, "mtg_cards_db", None)
    if db:
        path = Path(db)
        return MtgSource(pack=getattr(args, "mtg_pack", None) or "mtg-local", db_sha256=file_sha256(path), db_path=path)
    manifest_path = getattr(args, "packs_manifest", None)
    if not manifest_path or not Path(manifest_path).is_file():
        return None
    found = mtg_pack_entry(json.loads(Path(manifest_path).read_bytes()))
    if found is None:
        return None
    tag, entry = found
    return MtgSource(pack=tag, db_sha256=entry["rawSha256"].lower(), entry=entry)


def fetch_pack_cards_db(entry, dest):
    """Stream the pack's cards.db (gunzipping on the fly) and verify its raw SHA-256."""
    last = None
    for url in (entry.get("primaryUrl"), entry.get("fallbackUrl")):
        if not url:
            continue
        try:
            sha, size = hashlib.sha256(), 0
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=120) as response, \
                    dest.open("wb") as out:
                stream = gzip.GzipFile(fileobj=response) if entry.get("transferEncoding") == "gzip" else response
                while chunk := stream.read(1 << 20):
                    size += len(chunk)
                    if size > int(entry["rawBytes"]):
                        raise ValueError("oversized cards.db")
                    sha.update(chunk)
                    out.write(chunk)
            if size == int(entry["rawBytes"]) and sha.hexdigest() == entry["rawSha256"].lower():
                return
            raise ValueError(f"cards.db digest mismatch from {url}")
        except (OSError, HTTPException, ValueError, EOFError, zlib.error) as exc:
            dest.unlink(missing_ok=True)
            last = exc
            print(f"::warning title=mtg cards.db::{url} failed: {exc}")
    raise ValueError(f"Unable to fetch a verified mtg cards.db: {last}")


def compact_mtg_rows(rows):
    """Keep only the price-mapping columns of rows that can ever receive a quote."""
    out = []
    for row in rows:
        if not row.get("id"):
            continue
        if not any(row.get(k) for k in ("tcgplayerProductId", "tcgplayerEtchedProductId", "cardmarketProductId")):
            continue
        out.append({k: row[k] for k in MTG_MAP_FIELDS if k in row and row[k] not in (None, "", 0)})
    return out


def load_mtg_map(source, cache_dir):
    cache = cache_dir / f"{source.map_key}.json.gz" if cache_dir else None
    cached = read_gzip_json(cache)
    if isinstance(cached, dict) and cached.get("sha256") == source.db_sha256 and isinstance(cached.get("rows"), list):
        print(f"Restored {len(cached['rows']):,} Magic product mappings from cache", flush=True)
        return cached["rows"]
    mapper = mtg_mapper()
    if source.db_path is not None:
        rows = mapper.load_mtg_cards_from_db(source.db_path)
    else:
        with tempfile.TemporaryDirectory(prefix="miror-mtg-") as temp:
            db = Path(temp) / "cards.db"
            fetch_pack_cards_db(source.entry, db)
            rows = mapper.load_mtg_cards_from_db(db)
    compact = compact_mtg_rows(rows)
    write_gzip_json(cache, {"sha256": source.db_sha256, "rows": compact})
    return compact


# --- 7-day deltas from published history -----------------------------------------------------

def market_basis(row, currency):
    """Lowest positive quote (cents) a market offers for a card; the stable d7 basis."""
    index = 0 if currency == "USD" else 1
    amounts = []
    compact = row.get("p")
    if isinstance(compact, list) and len(compact) == 2:
        item = compact[index]
        if positive(item):
            amounts.append(item)
        elif isinstance(item, list):
            amounts.extend(q[0] for q in item[1:] if isinstance(q, list) and q and positive(q[0]))
    detailed = row.get("d")
    if isinstance(detailed, dict):
        amounts.extend(q[0] for q in detailed.get(currency) or [] if isinstance(q, list) and q and positive(q[0]))
    scalar = PRICE_KEYS[currency]
    amounts.extend(value for key, value in row.items() if key in scalar and positive(value))
    return min(amounts) if amounts else None


def basis_map(cards, currency):
    out = {}
    for card_id, row in cards.items():
        value = market_basis(row, currency)
        if value is not None:
            out[card_id] = round(value, 4)
    return out


def history_name(game, market, day):
    return f"{game}-{market.lower()}-{day}.json.gz"


def history_entries(directory):
    found = defaultdict(dict)
    if directory and Path(directory).is_dir():
        for path in Path(directory).iterdir():
            match = HISTORY_RE.fullmatch(path.name)
            if match and path.is_file() and not path.is_symlink() and valid_day(match[3]):
                found[(match[1], match[2].upper())][match[3]] = path
    return found


def write_history(directory, game, market, day, basis):
    write_gzip_json(Path(directory) / history_name(game, market, day),
                    {"game": game, "market": market, "date": day, "basis": basis})


def load_history_basis(path):
    payload = read_gzip_json(path)
    if not isinstance(payload, dict) or not isinstance(payload.get("basis"), dict):
        return None
    return {k: v for k, v in payload["basis"].items() if positive(v)}


def select_d7_base(days, to_day, target=D7_TARGET_DAYS, max_days=D7_MAX_DAYS):
    """Pick the history day closest to ``target`` days before ``to_day`` (ties: the older one)."""
    end = date.fromisoformat(to_day)
    best = None
    for day in days:
        span = (end - date.fromisoformat(day)).days
        if not 1 <= span <= max_days:
            continue
        key = (abs(span - target), -span)
        if best is None or key < best[0]:
            best = (key, day, span)
    return (best[1], best[2]) if best else (None, 0)


def snapshot_games(snapshot):
    """Split a published legacy or v2 snapshot into {game: (cards, {"USD": day, "EUR": day})}."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("cards"), dict):
        return {}
    split = defaultdict(dict)
    for card_id, row in snapshot["cards"].items():
        if isinstance(row, dict):
            split[game_of(card_id)][card_id] = row
    games_meta = snapshot.get("games") if isinstance(snapshot.get("games"), dict) else {}
    out = {}
    for game, cards in split.items():
        dates = (games_meta.get(game) or {}).get("updated") or snapshot.get("updated")
        if isinstance(dates, dict) and all(valid_day(dates.get(m)) for m in ("USD", "EUR")):
            out[game] = (cards, {"USD": dates["USD"], "EUR": dates["EUR"]})
    return out


def prepare_history(history_source, history_dir, seeds=()):
    """Carry forward prior history files and backfill days missing from previous snapshots."""
    history_dir = Path(history_dir)
    history_dir.mkdir(parents=True, exist_ok=True)
    if history_source and Path(history_source).resolve() != history_dir.resolve():
        for (game, market), days in history_entries(history_source).items():
            for day, path in days.items():
                target = history_dir / path.name
                if not target.exists():
                    shutil.copyfile(path, target)
    existing = history_entries(history_dir)
    for snapshot in seeds:
        for game, (cards, dates) in snapshot_games(snapshot).items():
            for market in ("USD", "EUR"):
                if dates[market] not in existing.get((game, market), {}):
                    basis = basis_map(cards, market)
                    if basis:
                        write_history(history_dir, game, market, dates[market], basis)
                        existing[(game, market)][dates[market]] = history_dir / history_name(game, market, dates[market])


def compute_d7(games, history_dir):
    """Return (deltas {card_id: [usd, eur]}, windows) and record today's basis in history.

    Each game and market is compared with the history snapshot closest to 7 days before its
    own market date. With fewer than 7 days of history the oldest earlier day is used and the
    actual span is reported; with no earlier day the market's delta is null (cold history).
    """
    history_dir = Path(history_dir)
    deltas = defaultdict(lambda: [None, None])
    windows = {}
    for game, (cards, dates) in games.items():
        windows[game] = {}
        for index, market in enumerate(("USD", "EUR")):
            current = basis_map(cards, market)
            to_day = dates[market]
            entries = history_entries(history_dir).get((game, market), {})
            base_day, span = select_d7_base(entries, to_day)
            base = load_history_basis(entries[base_day]) if base_day else None
            if base:
                for card_id, now in current.items():
                    before = base.get(card_id)
                    if before is not None:
                        deltas[card_id][index] = int(round(now - before))
                windows[game][market] = {"from": base_day, "to": to_day, "days": span}
            else:
                windows[game][market] = None
            if current:
                write_history(history_dir, game, market, to_day, current)
            cutoff = date.fromisoformat(to_day) - timedelta(days=HISTORY_KEEP_DAYS)
            for day, path in history_entries(history_dir).get((game, market), {}).items():
                if date.fromisoformat(day) < cutoff:
                    path.unlink()
    return {k: v for k, v in deltas.items() if v != [None, None]}, windows


# --- Publish health ---------------------------------------------------------------------------

def expected_market_day(now, market, grace_minutes):
    hour, minute = MARKET_PUBLISH_UTC[market]
    return (now - timedelta(hours=hour, minutes=minute + grace_minutes)).date()


def evaluate_health(game_dates, now=None, grace=None, max_lag_days=0, errors=()):
    """Compare each game's published USD/EUR dates with the dates upstream should have reached."""
    now = now or datetime.now(timezone.utc)
    grace = {**DEFAULT_GRACE_MINUTES, **(grace or {})}
    markets = []
    for game, dates in sorted(game_dates.items()):
        for market in ("USD", "EUR"):
            expected = expected_market_day(now, market, grace[market])
            published = date.fromisoformat(dates[market])
            lag = (expected - published).days
            markets.append({"game": game, "market": market, "published": dates[market],
                            "expected": expected.isoformat(), "lagDays": max(lag, 0),
                            "ok": lag <= max_lag_days})
    return {"checkedAt": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "ok": all(m["ok"] for m in markets) and not errors,
            "markets": markets, "errors": list(errors)}


def emit_health(report, profile=None, summary_path=None, extra=None):
    """Print workflow annotations and append a GITHUB_STEP_SUMMARY table."""
    for item in report["markets"]:
        if not item["ok"]:
            print(f"::error title=Stale {item['market']} prices ({item['game']})::"
                  f"published {item['published']} lags expected {item['expected']} by {item['lagDays']} day(s)")
    for error in report["errors"]:
        print(f"::error title=Price publish health::{error}")
    summary_path = summary_path or os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    lines = [f"### Daily price publish health: {'OK' if report['ok'] else 'ATTENTION'}", "",
             "| Game | Market | Published | Expected | Lag (days) | Status |", "| --- | --- | --- | --- | --- | --- |"]
    for item in report["markets"]:
        lines.append(f"| {item['game']} | {item['market']} | {item['published']} | {item['expected']} | "
                     f"{item['lagDays']} | {'ok' if item['ok'] else 'STALE'} |")
    for error in report["errors"]:
        lines.append(f"\n- Error: {error}")
    if extra:
        lines += ["", *(f"- {key}: `{value}`" for key, value in extra.items())]
    if profile:
        lines += ["", "| Stage | Seconds |", "| --- | --- |",
                  *(f"| {name} | {seconds} |" for name, seconds in sorted(profile.items()))]
    with open(summary_path, "a", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n\n")


def write_outputs(path, values):
    if path:
        with Path(path).open("a", encoding="utf-8") as out:
            out.write("".join(f"{k}={v}\n" for k, v in values.items()))


def sources_from_prefix(prefix):
    match = SOURCES_RE.search(prefix)
    if not match:
        return None
    try:
        sources = json.loads(match.group(1))
    except ValueError:
        return None
    return sources if isinstance(sources, dict) else None


# --- Upstream inspection & build --------------------------------------------------------------

@dataclass
class Upstream:
    catalog: dict
    catalog_hash: str
    snapshot: dict
    previous: dict | None
    identical: bool
    preloaded_guide: dict | None
    mtg: MtgSource | None = None
    mtg_created: str | None = None
    preloaded_mtg_guide: dict | None = None
    previous_v2: dict | None = None
    v2_identical: bool = False
    errors: list = field(default_factory=list)
    pokemon: PokemonSource | None = None
    previous_mtg_created_at: str | None = None
    pokemon_preflight_failed: bool = False

    def v2_sources(self):
        sources = dict(self.snapshot["sources"])
        if self.pokemon is not None:
            sources["pokemonPack"] = self.pokemon.pack
        if self.mtg is not None and self.mtg_created:
            sources.update(cardmarketMtgCreatedAt=self.mtg_created, mtgPack=self.mtg.pack,
                           mtgCardsDbSha256=self.mtg.db_sha256)
        return sources


def _previous_per_game_sources(args, game):
    pg_dir = getattr(args, "previous_per_game_dir", None) or getattr(args, "per_game_dir", None)
    if not pg_dir:
        return {}
    feed_path = Path(pg_dir) / game / "prices-v1.json"
    if not feed_path.is_file():
        return {}
    try:
        with feed_path.open("rb") as stream:
            prefix = stream.read(SOURCES_PREFIX_BYTES)
        return sources_from_prefix(prefix) or {}
    except OSError:
        return {}


def _previous_mtg_cardmarket_created_at(args, previous_v2):
    candidates = []
    if previous_v2 is not None:
        v2_ts = (previous_v2.get("sources") or {}).get("cardmarketMtgCreatedAt")
        if isinstance(v2_ts, str) and v2_ts.strip():
            candidates.append(v2_ts.strip())
    pg_ts = _previous_per_game_sources(args, "mtg").get("cardmarketMtgCreatedAt")
    if isinstance(pg_ts, str) and pg_ts.strip():
        candidates.append(pg_ts.strip())
    if not candidates:
        return None
    return max(candidates, key=source_time)


def validate_mtg_rows(mtg_cards, minimum):
    if not isinstance(mtg_cards, dict) or len(mtg_cards) < minimum:
        count = len(mtg_cards) if isinstance(mtg_cards, dict) else "invalid"
        raise ValueError(f"Expected at least {minimum} MTG cards, got {count}")
    for card_id, row in mtg_cards.items():
        if not valid_price_data(row, v2=True):
            raise ValueError(f"Invalid MTG price row {card_id}")
    cov = market_coverage(mtg_cards)
    min_market = min(minimum, MIN_CARDS)
    if min(cov["USD"], cov["EUR"]) < min_market:
        raise ValueError(f"Insufficient MTG market coverage: {cov} (min {min_market} each)")
    return cov


def inspect_upstream(args, repo=None):
    catalog_bytes = args.catalog.read_bytes()
    catalog = json.loads(catalog_bytes)
    if catalog.get("priceScale") != 100 or catalog.get("priceKeys") != PRICE_KEYS:
        raise ValueError("Unsupported catalog price encoding")
    previous = previous_snapshot(args.previous_prices)
    previous_v2 = previous_snapshot_v2(getattr(args, "previous_prices_v2", None))
    mtg_error = None
    try:
        mtg = mtg_source(args)
    except Exception as exc:
        mtg = None
        mtg_error = f"Magic pack preflight failed: {type(exc).__name__}: {exc}"
    pokemon = None
    pokemon_error = None
    pokemon_preflight_failed = False
    try:
        pokemon = pokemon_source(args)
        if pokemon is not None:
            catalog = load_pokemon_pack_catalog(pokemon, catalog)
            catalog_bytes = json.dumps(catalog, separators=(",", ":"), sort_keys=True).encode("utf-8")
    except Exception as exc:
        if previous is not None and mtg is not None:
            pokemon_error = f"Pokemon pack preflight failed: {type(exc).__name__}: {exc}"
            pokemon_preflight_failed = True
        else:
            raise

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_commit = None if pokemon_preflight_failed else pool.submit(
            lambda: subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            if repo is not None else remote_head())
        f_updated = pool.submit(lambda: download("https://tcgcsv.com/last-updated.txt").decode().strip())
        f_eur = None if pokemon_preflight_failed else pool.submit(probe_cardmarket_created_at, GUIDE)
        f_mtg = pool.submit(probe_cardmarket_created_at, GUIDE_MTG) if mtg is not None else None
        updated = f_updated.result()
        commit = None
        eur_created, preloaded_guide = None, None
        if not pokemon_preflight_failed:
            try:
                commit = f_commit.result()
                eur_created, preloaded_guide = f_eur.result()
            except Exception as exc:
                if previous is not None and mtg is not None:
                    pokemon_error = f"Pokemon preflight failed: {type(exc).__name__}: {exc}"
                    pokemon_preflight_failed = True
                else:
                    raise
        try:
            mtg_created, preloaded_mtg_guide = f_mtg.result() if f_mtg is not None else (None, None)
        except Exception as exc:
            # An outage of guide 1 must not interrupt the independent 0.17.x feed.
            mtg_created, preloaded_mtg_guide = None, None
            mtg_error = f"Magic preflight failed: {type(exc).__name__}: {exc}"

    if pokemon_preflight_failed:
        # MTG uses today's shared TCGCSV input even when the legacy Pokemon feed is retained.
        sources = dict(previous["sources"], tcgcsvUpdated=updated)
        snapshot = {
            "schemaVersion": 1,
            "contentVersion": previous["contentVersion"],
            "updated": dict(previous["updated"], USD=date.fromisoformat(updated[:10]).isoformat()),
            "sources": sources,
        }
        identical = False
        verify_snapshot(previous, 0)
    else:
        sources = {"tcgcsvUpdated": updated, "cardmarketCreatedAt": eur_created, "tcgdexCommit": commit}
        snapshot = {
            "schemaVersion": 1,
            "contentVersion": catalog["contentVersion"],
            "updated": {"USD": date.fromisoformat(updated[:10]).isoformat(), "EUR": utc_day(eur_created)},
            "sources": sources,
        }
        print("Sources:", sources, flush=True)
        identical = False
        if previous is not None:
            # Always validate the envelope and records, even when a malformed
            # date would make unchanged inputs look like a deferred refresh.
            identical = all(previous.get(k) == v for k, v in snapshot.items())
            verify_snapshot(previous, args.min_cards if identical or getattr(args, "force", False) else 0)
        for key in ("tcgcsvUpdated", "cardmarketCreatedAt"):
            current = source_time(sources[key])
            if not previous:
                continue
            published = source_time(previous["sources"].get(key))
            if current < published:
                raise ValueError(f"Regressed {key}: {sources[key]} predates {previous['sources'][key]}")
    prior_mtg_usd = _previous_per_game_sources(args, "mtg").get("tcgcsvUpdated")
    if prior_mtg_usd and source_time(updated) < source_time(prior_mtg_usd):
        mtg_error = f"Magic TCGCSV regressed: {updated} predates {prior_mtg_usd}"
    catalog_hash = hashlib.sha256(catalog_bytes).hexdigest()[:16]
    up = Upstream(catalog, catalog_hash, snapshot, previous, identical, preloaded_guide, mtg,
                  mtg_created, preloaded_mtg_guide, pokemon=pokemon,
                  pokemon_preflight_failed=pokemon_preflight_failed)
    up.previous_v2 = previous_v2
    published_mtg = _previous_mtg_cardmarket_created_at(args, previous_v2)
    up.previous_mtg_created_at = published_mtg
    if pokemon_error:
        up.errors.append(pokemon_error)
    if up.previous_v2 is not None or published_mtg is not None:
        if published_mtg and not mtg:
            mtg_error = "Magic pack missing from manifest, keeping the previous multi-game feed"
        if mtg_created and published_mtg and source_time(mtg_created) < source_time(published_mtg):
            mtg_error = f"Regressed cardmarketMtgCreatedAt: {mtg_created} predates {published_mtg}"
        if up.previous_v2 is not None and not pokemon_preflight_failed:
            prev_pg_mtg = _previous_per_game_sources(args, "mtg")
            mtg_pg_fresh = (
                not prev_pg_mtg
                or (
                    prev_pg_mtg.get("cardmarketMtgCreatedAt") == mtg_created
                    and prev_pg_mtg.get("tcgcsvUpdated") == updated
                    and (mtg is None or prev_pg_mtg.get("mtgPack") == mtg.pack)
                )
            )
            up.v2_identical = (
                up.previous_v2.get("sources") == up.v2_sources()
                and up.previous_v2.get("contentVersion") == catalog["contentVersion"]
                and mtg_pg_fresh
            )
    if mtg_error:
        up.errors.append(mtg_error)
        up.v2_identical = False
    return up


def load_pokemon_eur(up, cache_dir):
    sources = up.snapshot["sources"]
    expected_created = sources["cardmarketCreatedAt"]
    published_created = up.previous["sources"].get("cardmarketCreatedAt") if up.previous else None
    eur_cache = cache_dir / f"eur-{cache_token(expected_created)}.json.gz" if cache_dir else None
    cached = read_gzip_json(eur_cache)
    if (
        isinstance(cached, dict)
        and isinstance(cached.get("createdAt"), str)
        and cached["createdAt"].strip()
        and isinstance(cached.get("products"), dict)
        and cached["products"]
        and cache_token(cached["createdAt"]) == cache_token(expected_created)
        and (not published_created or source_time(cached["createdAt"]) >= source_time(published_created))
    ):
        print(f"Restored {len(cached['products']):,} Cardmarket products from cache", flush=True)
        return {int(k): v for k, v in cached["products"].items()}, cached["createdAt"]
    guide = up.preloaded_guide if up.preloaded_guide is not None else download_json_stream(GUIDE)
    actual_created = str(guide.get("createdAt") or "").strip()
    if not actual_created:
        raise ValueError("Cardmarket guide missing createdAt")
    if published_created and source_time(actual_created) < source_time(published_created):
        raise ValueError(f"Cardmarket full download regressed: {actual_created} predates {published_created}")
    eur = {row["idProduct"]: row for row in guide["priceGuides"]}
    actual_cache = cache_dir / f"eur-{cache_token(actual_created)}.json.gz" if cache_dir else None
    write_gzip_json(actual_cache, {"createdAt": actual_created, "products": eur})
    return eur, actual_created


def load_pokemon_usd(up, cache_dir, refetch):
    usd_cache = cache_dir / f"usd-{cache_token(up.snapshot['sources']['tcgcsvUpdated'])}.json.gz" if cache_dir else None
    cached = None if refetch else read_gzip_json(usd_cache)
    if isinstance(cached, dict) and cached:
        print(f"Restored {len(cached):,} TCGplayer products from cache", flush=True)
        return {int(k): v for k, v in cached.items()}
    usd = usd_index()
    write_gzip_json(usd_cache, usd)
    return usd


def load_mtg_usd(up, cache_dir, refetch):
    cache = cache_dir / f"usd-mtg-{cache_token(up.snapshot['sources']['tcgcsvUpdated'])}.json.gz" if cache_dir else None
    cached = None if refetch else read_gzip_json(cache)
    if isinstance(cached, dict) and cached:
        print(f"Restored {len(cached):,} Magic TCGplayer products from cache", flush=True)
        return {int(k): v for k, v in cached.items()}
    usd = mtg_usd_index()
    write_gzip_json(cache, usd)
    return usd


def load_mtg_eur(up, cache_dir):
    expected_created = up.mtg_created
    published_created = up.previous_mtg_created_at or (
        up.previous_v2["sources"].get("cardmarketMtgCreatedAt") if up.previous_v2 else None
    )
    cache = cache_dir / f"eur-mtg-{cache_token(expected_created)}.json.gz" if cache_dir else None
    cached = read_gzip_json(cache)
    if (
        isinstance(cached, dict)
        and isinstance(cached.get("createdAt"), str)
        and cached["createdAt"].strip()
        and isinstance(cached.get("products"), dict)
        and cached["products"]
        and cache_token(cached["createdAt"]) == cache_token(expected_created)
        and (not published_created or source_time(cached["createdAt"]) >= source_time(published_created))
    ):
        print(f"Restored {len(cached['products']):,} Magic Cardmarket products from cache", flush=True)
        return {int(k): v for k, v in cached["products"].items()}, cached["createdAt"]
    guide = up.preloaded_mtg_guide if up.preloaded_mtg_guide is not None else download_json_stream(GUIDE_MTG)
    actual_created = str(guide.get("createdAt") or "").strip()
    if not actual_created:
        raise ValueError("Magic Cardmarket guide missing createdAt")
    if published_created and source_time(actual_created) < source_time(published_created):
        raise ValueError(f"Magic Cardmarket full download regressed: {actual_created} predates {published_created}")
    eur = mtg_eur_index(guide)
    actual_cache = cache_dir / f"eur-mtg-{cache_token(actual_created)}.json.gz" if cache_dir else None
    write_gzip_json(actual_cache, {"createdAt": actual_created, "products": eur})
    return eur, actual_created


def clone_tcgdex(target):
    """Shallow, blobless, sparse clone of only data/ (the English cards); full clone fallback."""
    try:
        subprocess.run(["git", "clone", "--depth=1", "--filter=blob:none", "--no-checkout", DATABASE, str(target)],
                       check=True)
        subprocess.run(["git", "-C", str(target), "sparse-checkout", "set", "--no-cone", "/data/"], check=True)
        subprocess.run(["git", "-C", str(target), "checkout"], check=True)
    except (OSError, subprocess.CalledProcessError):
        shutil.rmtree(target, ignore_errors=True)
        subprocess.run(["git", "clone", "--depth=1", DATABASE, str(target)], check=True)


def load_tcgdex_matched(up, repo, cache_dir):
    """Return (matched, skipped, commit). Parsed metadata is cached per commit + catalog hash."""
    sources = up.snapshot["sources"]
    cache = (cache_dir / f"tcgdex-{sources['tcgdexCommit'][:12]}-{up.catalog_hash}.json.gz"
             if cache_dir and repo is None else None)
    cached = read_gzip_json(cache)
    if (isinstance(cached, dict) and isinstance(cached.get("matched"), dict)
            and isinstance(cached.get("skipped"), dict) and cached["matched"]):
        print(f"Restored {len(cached['matched']):,} parsed TCGdex cards from cache", flush=True)
        return cached["matched"], cached["skipped"], sources["tcgdexCommit"]
    if repo is not None:
        matched, skipped = load_tcgdex_cards(up.catalog, repo)
        return matched, dict(skipped), sources["tcgdexCommit"]
    with tempfile.TemporaryDirectory(prefix="miror-prices-") as temp:
        cloned = Path(temp) / "cards-database"
        clone_tcgdex(cloned)
        head = subprocess.check_output(["git", "-C", str(cloned), "rev-parse", "HEAD"], text=True).strip()
        matched, skipped = load_tcgdex_cards(up.catalog, cloned)
    if cache_dir:
        write_gzip_json(cache_dir / f"tcgdex-{head[:12]}-{up.catalog_hash}.json.gz",
                        {"matched": matched, "skipped": dict(skipped)})
    return matched, dict(skipped), head


ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
# EUR reference units per euro. Keep the fallback in sync with the mobile and web seeds.
FX_SEED = {"base": "EUR", "updated": "2026-12-28", "rates": {
    "USD": 1.0677, "EUR": 1, "GBP": 0.83538, "CAD": 1.5321, "AUD": 1.6424, "JPY": 173.58,
    "CHF": 0.9237, "SEK": 11.2335, "NOK": 10.6288, "DKK": 7.4747, "PLN": 4.443, "NZD": 1.9853,
    "SGD": 1.3892, "HKD": 8.3699, "MXN": 21.3089, "BRL": 6.0621, "CNY": 7.1355, "KRW": 1430.08,
}}


def valid_fx(block):
    if not isinstance(block, dict) or block.get("base") != "EUR":
        return False
    try:
        date.fromisoformat(block["updated"])
    except (KeyError, TypeError, ValueError):
        return False
    rates = block.get("rates")
    return (isinstance(rates, dict) and rates.get("EUR") == 1 and "USD" in rates
            and all(re.fullmatch("[A-Z]{3}", code) and type(value) in (float, int)
                    and 0 < value < 100000 for code, value in rates.items()))


def fetch_fx(previous):
    """ECB downtime, holidays and invalid responses must never block prices."""
    prior = (previous or {}).get("fx")
    fallback = prior if valid_fx(prior) else FX_SEED
    try:
        with urlopen(Request(ECB_URL, headers={"User-Agent": USER_AGENT}), timeout=8) as response:
            xml = response.read(64 * 1024)
        day = next(node for node in ET.fromstring(xml).iter() if "time" in node.attrib)
        rates = {"EUR": 1}
        for node in day:
            code = node.get("currency")
            if code in FX_SEED["rates"]:
                rates[code] = float(node.attrib["rate"])
        fx = {"base": "EUR", "updated": day.attrib["time"], "rates": rates}
        if not valid_fx(fx) or rates.keys() != FX_SEED["rates"].keys():
            raise ValueError("Incomplete reference rates")
        return fallback if valid_fx(prior) and prior["updated"] > fx["updated"] else fx
    except Exception as error:
        print(f"::warning title=ECB rates::Using rates from {fallback['updated']} ({type(error).__name__})")
        return fallback


def assemble_v2(up, sources, games, deltas, windows, fx=None, now=None):
    cards = {}
    for game, (rows, _) in games.items():
        for card_id, row in rows.items():
            if card_id in cards:
                raise ValueError(f"Duplicate card across games: {card_id}")
            out = dict(row)
            if card_id in deltas:
                out["d7"] = list(deltas[card_id])
            cards[card_id] = out
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    root_updated = {m: min(dates[m] for _, dates in games.values()) for m in ("USD", "EUR")}
    meta = {}
    for game, (rows, dates) in games.items():
        coverage = market_coverage(rows)
        pack_tag, pack_version, _ = _pack_meta_for_game(up, game)
        meta[game] = {
            "updated": dict(dates),
            "cards": len(rows),
            "usdCards": coverage["USD"],
            "eurCards": coverage["EUR"],
            "packTag": pack_tag,
            "packVersion": pack_version,
        }
    snapshot = {
        "schemaVersion": V2_SCHEMA,
        "contentVersion": up.catalog["contentVersion"],
        "sources": sources,
        "updated": root_updated,
        "games": meta,
        "generatedAt": stamp,
        "d7Window": {"basis": "min-quote-cents", "targetDays": D7_TARGET_DAYS, "games": windows},
        "fx": fx,
        "cards": cards,
    }
    return snapshot


def _pack_meta_for_game(up, game):
    if game == "pokemon" and up.pokemon is not None:
        return up.pokemon.pack, up.pokemon.version, up.pokemon.db_sha256
    if game == "mtg" and up.mtg is not None:
        match = re.search(r"-v([1-9][0-9]*)$", up.mtg.pack)
        version = int(match.group(1)) if match else 1
        return up.mtg.pack, version, up.mtg.db_sha256
    fallback_version = int(up.catalog.get("contentVersion", 1))
    return f"{game}-v{fallback_version}", fallback_version, None


def verify_per_game_feeds(per_game_dir, min_cards=None, check_market_coverage=None):
    """Validate Contract 2 per-game decoupled daily price feeds."""
    min_cards = min_cards or {}
    coverage_games = set(check_market_coverage) if check_market_coverage is not None else set(min_cards)
    root = Path(per_game_dir)
    fx_doc = json.loads((root / "fx.json").read_bytes())
    if fx_doc.get("schemaVersion") != FX_SCHEMA or not valid_fx(fx_doc.get("fx")):
        raise ValueError("Invalid prices/fx.json")
    if fx_doc.get("updated") != fx_doc["fx"]["updated"]:
        raise ValueError("prices/fx.json updated mismatch")
    manifest = json.loads((root / "manifest.json").read_bytes())
    if manifest.get("schemaVersion") != PER_GAME_MANIFEST_SCHEMA:
        raise ValueError("Invalid prices/manifest.json schemaVersion")
    if manifest.get("fxUpdated") != fx_doc["updated"]:
        raise ValueError("prices/manifest.json fxUpdated mismatch")
    games_meta = manifest.get("games")
    if not isinstance(games_meta, dict) or not games_meta:
        raise ValueError("prices/manifest.json missing games")
    for game, entry in games_meta.items():
        rel_path = f"prices/{game}/prices-v1.json"
        if entry.get("path") != rel_path:
            raise ValueError(f"Unexpected path for {game}: {entry.get('path')!r}")
        feed_path = root / game / "prices-v1.json"
        feed_bytes = feed_path.read_bytes()
        feed = json.loads(feed_bytes)
        stamp = entry.get("generatedAt")
        if not isinstance(stamp, str) or not stamp or feed.get("generatedAt") != stamp or (
            b'"generatedAt":' + json.dumps(stamp).encode() not in feed_bytes[:1024]
        ):
            raise ValueError(f"Manifest {game}.generatedAt missing or mismatched in feed prefix")
        if entry.get("sha256") is not None:
            actual_sha = hashlib.sha256(feed_bytes).hexdigest()
            if entry["sha256"] != actual_sha:
                raise ValueError(f"Manifest {game}.sha256 mismatch: {entry['sha256']} != {actual_sha}")
        if list(feed) != PER_GAME_ROOT_KEYS:
            raise ValueError(f"Unexpected key order in {rel_path}: {list(feed)}")
        if feed["schemaVersion"] != V3_SCHEMA or feed["game"] != game:
            raise ValueError(f"Invalid header in {rel_path}")
        if not isinstance(feed["sources"], dict) or not all(isinstance(v, str) and v for v in feed["sources"].values()):
            raise ValueError(f"Invalid flat sources in {rel_path}")
        if not isinstance(feed["updated"], dict) or set(feed["updated"]) != {"USD", "EUR"} or not all(map(valid_day, feed["updated"].values())):
            raise ValueError(f"Invalid updated dates in {rel_path}")
        if feed["packDbSha256"] is not None and not re.fullmatch(r"[0-9a-f]{64}", feed["packDbSha256"]):
            raise ValueError(f"Invalid packDbSha256 in {rel_path}")
        cards = feed["cards"]
        minimum = min_cards.get(game, 1)
        if not isinstance(cards, dict) or len(cards) < minimum:
            raise ValueError(f"Insufficient cards in {rel_path}: {len(cards) if isinstance(cards, dict) else 'invalid'}")
        for card_id, row in cards.items():
            if not valid_price_data(row, v2=True):
                raise ValueError(f"Invalid row {card_id} in {rel_path}")
        cov = market_coverage(cards)
        if game in coverage_games and minimum > 1:
            min_market = min(minimum, MIN_CARDS)
            if min(cov["USD"], cov["EUR"]) < min_market:
                raise ValueError(f"Insufficient market coverage in {rel_path}: {cov} (min {min_market} each)")
        if feed["coverage"] != {"cards": len(cards), "usdCards": cov["USD"], "eurCards": cov["EUR"]}:
            raise ValueError(f"Coverage mismatch in {rel_path}")
        for k in ("cards", "usdCards", "eurCards"):
            if entry.get(k) != feed["coverage"][k]:
                raise ValueError(f"Manifest {game}.{k} mismatch")
        if entry.get("updated") != feed["updated"] or entry.get("packDbSha256") != feed["packDbSha256"]:
            raise ValueError(f"Manifest {game} dates or database mismatch")
        if entry.get("packTag") != feed["packTag"] or entry.get("packVersion") != feed["packVersion"]:
            raise ValueError(f"Manifest {game} pack metadata mismatch")
    return True


def previous_sibling_games(per_game_dir, refreshed):
    """Never publish a smaller directory just because prior state was only partly restored."""
    root = Path(per_game_dir)
    path = root / "manifest.json"
    prior = json.loads(path.read_bytes())["games"] if path.is_file() else {}
    siblings = {game: entry for game, entry in prior.items() if game not in refreshed}
    restored = {p.parent.name for p in root.glob("*/prices-v1.json")} - set(refreshed)
    if restored != set(siblings) or not all(isinstance(entry, dict) for entry in siblings.values()):
        raise ValueError("Incomplete prior per-game price feeds or manifest")
    return siblings


def emit_per_game_feeds(per_game_dir, up, sources, games, deltas, windows, fx, now=None,
                        preserve_games=None, min_cards=None):
    """Validate the complete proposed set before replacing any sibling or the manifest."""
    dest = Path(per_game_dir)
    with tempfile.TemporaryDirectory(prefix="miror-feeds-") as tmp:
        stage = Path(tmp)
        if dest.exists():
            shutil.copytree(dest, stage, dirs_exist_ok=True)
        prior_fx = stage / "fx.json"
        if prior_fx.is_file():
            prior = json.loads(prior_fx.read_bytes()).get("fx")
            if valid_fx(prior) and (not valid_fx(fx) or prior["updated"] > fx["updated"]):
                fx = prior
        manifest = _stage_per_game_feeds(stage, up, sources, games, deltas, windows, fx, now,
                                         preserve_games, min_cards)
        for rel in ["fx.json", *(f"{g}/prices-v1.json" for g in games), "manifest.json"]:
            atomic_write(dest / rel, (stage / rel).read_bytes())
        return manifest


def _stage_per_game_feeds(per_game_dir, up, sources, games, deltas, windows, fx, now=None,
                        preserve_games=None, min_cards=None):
    """Emit Contract 2 decoupled daily feeds: fx.json, manifest.json, <game>/prices-v1.json.

    When a sibling game (e.g. mtg) fails, ``preserve_games`` retains its prior manifest entry
    (and leaves its existing ``prices/<game>/prices-v1.json`` untouched if present on disk).
    """
    root = Path(per_game_dir)
    if preserve_games is None:
        preserve_games = previous_sibling_games(root, games)
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    fx_block = fx if valid_fx(fx) else FX_SEED
    fx_doc = {"schemaVersion": FX_SCHEMA, "updated": fx_block["updated"], "fx": fx_block}
    atomic_write(root / "fx.json", json.dumps(fx_doc, separators=(",", ":"), allow_nan=False).encode("utf-8"))

    manifest_games = {}
    for game, (rows, dates) in games.items():
        pack_tag, pack_version, pack_sha = _pack_meta_for_game(up, game)
        coverage = market_coverage(rows)
        cov_obj = {"cards": len(rows), "usdCards": coverage["USD"], "eurCards": coverage["EUR"]}
        game_cards = {}
        for card_id, row in rows.items():
            out = dict(row)
            if card_id in deltas:
                out["d7"] = list(deltas[card_id])
            game_cards[card_id] = out
        game_sources = {
            k: v for k, v in sources.items()
            if isinstance(v, str) and v and (
                (game == "pokemon" and k in ("tcgcsvUpdated", "cardmarketCreatedAt", "tcgdexCommit", "pokemonPack"))
                or (game == "mtg" and k in ("tcgcsvUpdated", "cardmarketMtgCreatedAt", "mtgPack", "mtgCardsDbSha256"))
                or (game not in ("pokemon", "mtg"))
            )
        }
        game_window = (windows or {}).get(game) or {"USD": None, "EUR": None}
        # Metadata keys strictly precede "cards" for streaming DailyPriceStream.
        feed = {
            "schemaVersion": V3_SCHEMA,
            "game": game,
            "packTag": pack_tag,
            "packVersion": pack_version,
            "packDbSha256": pack_sha,
            "sources": game_sources,
            "updated": dict(dates),
            "coverage": cov_obj,
            "generatedAt": stamp,
            "d7Window": dict(game_window),
            "fx": fx_block,
            "cards": game_cards,
        }
        raw = json.dumps(feed, separators=(",", ":"), allow_nan=False).encode("utf-8")
        feed_sha256 = hashlib.sha256(raw).hexdigest()
        atomic_write(root / game / "prices-v1.json", raw)
        manifest_games[game] = {
            "path": f"prices/{game}/prices-v1.json",
            "updated": dict(dates),
            "packTag": pack_tag,
            "packVersion": pack_version,
            "packDbSha256": pack_sha,
            "cards": cov_obj["cards"],
            "usdCards": cov_obj["usdCards"],
            "eurCards": cov_obj["eurCards"],
            "sha256": feed_sha256,
            "generatedAt": stamp,
        }

    if preserve_games:
        for game, entry in preserve_games.items():
            if game not in manifest_games and isinstance(entry, dict):
                manifest_games[game] = dict(entry)

    manifest = {
        "schemaVersion": PER_GAME_MANIFEST_SCHEMA,
        "generatedAt": stamp,
        "fxUpdated": fx_block["updated"],
        "games": manifest_games,
    }
    atomic_write(root / "manifest.json", json.dumps(manifest, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    # Validate every emitted game (and preserved games whose feed file exists locally).
    verify_per_game_feeds(root, min_cards=min_cards, check_market_coverage=set(games) if min_cards else None)
    return manifest


def build_mtg(up, cache_dir, refetch, profile, pool):
    """Fetch the three Magic inputs concurrently and map them through the pack's product IDs."""
    f_map = pool.submit(profile.run, "mtg.map", load_mtg_map, up.mtg, cache_dir)
    f_usd = pool.submit(profile.run, "mtg.usd", load_mtg_usd, up, cache_dir, refetch)
    f_eur = pool.submit(profile.run, "mtg.eur", load_mtg_eur, up, cache_dir)

    def finish():
        rows = f_map.result()
        tcg = f_usd.result()
        eur, created = f_eur.result()
        if created and created != up.mtg_created:
            up.mtg_created = created
        mapper = mtg_mapper()
        snapshot, stats = profile.run("mtg.rows", mapper.build_mtg_daily_snapshot, rows,
                                      usd_day=up.snapshot["updated"]["USD"], eur_day=utc_day(up.mtg_created),
                                      tcg_products=tcg, cm_products=eur, content_version=up.catalog["contentVersion"])
        print("Magic:", stats, flush=True)
        return snapshot["cards"], dict(snapshot["updated"]), stats

    return finish


def sync_cardkingdom_shards(ck_source, ck_dir, today_utc, rebuild=False, pricelist_override=None):
    """Build or reuse 256 scryfall_id-prefixed Card Kingdom direct URL shards (fail-open).

    Returns True when fresh shards were generated and should be uploaded to R2.
    """
    ck_dir = Path(ck_dir)
    ck_source = Path(ck_source) if ck_source else None
    meta_path = (ck_source / "meta.json") if ck_source else None

    def copy_prior():
        if not ck_source or not ck_source.is_dir():
            return
        if ck_source.resolve() == ck_dir.resolve():
            return
        if ck_dir.exists():
            shutil.rmtree(ck_dir)
        shutil.copytree(ck_source, ck_dir)

    if not rebuild and pricelist_override is None and meta_path and meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_bytes())
            if (meta.get("day") == today_utc
                    and all((ck_source / f"{i:02x}.json").is_file() for i in range(256))):
                print(f"Reusing Card Kingdom URL shards from {today_utc} ({meta.get('cards', 0):,} cards)", flush=True)
                copy_prior()
                return False
        except (OSError, ValueError):
            pass

    try:
        if pricelist_override is not None:
            rows = pricelist_override
        else:
            payload = download_json_stream(CK_PRICELIST_URL)
            rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError("Invalid Card Kingdom pricelist payload")
        by_sf = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            sf = str(item.get("scryfall_id") or "").strip().lower()
            url = str(item.get("url") or "").strip()
            if not CK_UUID_RE.match(sf) or not url.startswith("mtg/"):
                continue
            variation = str(item.get("variation") or "").lower()
            is_foil = str(item.get("is_foil") or "").lower() == "true"
            slot = "e" if "etched" in variation else ("f" if is_foil else "n")
            by_sf.setdefault(sf, {})[slot] = url[4:]
        if len(by_sf) < MIN_CK_CARDS:
            raise ValueError(f"Expected >= {MIN_CK_CARDS} Card Kingdom scryfall_id entries, got {len(by_sf)}")

        shards = {f"{i:02x}": {} for i in range(256)}
        for sf, entry in by_sf.items():
            shards[sf[:2]][sf[2:]] = entry

        ck_dir.mkdir(parents=True, exist_ok=True)
        for prefix, content in shards.items():
            raw = json.dumps(content, separators=(",", ":"), sort_keys=True).encode("utf-8")
            atomic_write(ck_dir / f"{prefix}.json", raw)
        meta = {"schemaVersion": 1, "day": today_utc, "cards": len(by_sf)}
        atomic_write(ck_dir / "meta.json", json.dumps(meta, separators=(",", ":")).encode("utf-8"))
        print(f"Built 256 Card Kingdom URL shards ({len(by_sf):,} cards, day={today_utc})", flush=True)
        return True
    except Exception as exc:  # noqa: BLE001 - Card Kingdom links must never block daily prices
        print(f"::warning title=Card Kingdom links::Keeping prior CK shards ({type(exc).__name__}: {exc})", flush=True)
        copy_prior()
        return False


def sync(args, repo=None):
    profile = Profile()
    up = profile.run("inspect", inspect_upstream, args, repo)
    refetch_usd = getattr(args, "refetch_usd", False)
    rebuild = getattr(args, "rebuild", False)
    if up.previous is not None and up.identical and up.v2_identical and not refetch_usd and not rebuild:
        print("All inputs unchanged. No output written.")
        return False

    cache_dir = getattr(args, "cache_dir", None)
    sources = up.snapshot["sources"]
    errors = list(up.errors)
    pokemon_ok = False
    mtg_preflight_ok = bool(up.mtg and up.mtg_created and not any(
        "Magic " in e or "cardmarketMtgCreatedAt" in e for e in errors))
    with ThreadPoolExecutor(max_workers=8) as pool:
        if up.pokemon_preflight_failed:
            f_eur = f_usd = f_tcgdex = None
            finish_mtg = build_mtg(up, cache_dir, refetch_usd, profile, pool) if mtg_preflight_ok else None
            atomic_write(
                args.output,
                json.dumps(up.previous, separators=(",", ":"), allow_nan=False).encode("utf-8"),
            )
        else:
            f_eur = pool.submit(profile.run, "pokemon.eur", load_pokemon_eur, up, cache_dir)
            f_usd = pool.submit(profile.run, "pokemon.usd", load_pokemon_usd, up, cache_dir, refetch_usd)
            f_tcgdex = pool.submit(profile.run, "pokemon.tcgdex", load_tcgdex_matched, up, repo, cache_dir)
            finish_mtg = build_mtg(up, cache_dir, refetch_usd, profile, pool) if mtg_preflight_ok else None

            try:
                eur, created = f_eur.result()
                if created and created != sources["cardmarketCreatedAt"]:
                    sources["cardmarketCreatedAt"] = created
                    up.snapshot["updated"]["EUR"] = utc_day(created)
                usd = f_usd.result()
                if not eur or not usd:
                    raise ValueError("Missing price guide")
                print(f"Loaded {len(usd):,} TCGplayer and {len(eur):,} Cardmarket products", flush=True)
                matched, skipped, head = f_tcgdex.result()
                sources["tcgdexCommit"] = head
                up.snapshot["cards"] = profile.run("pokemon.rows", price_matched_cards, matched, skipped, usd, eur)

                # 1) Legacy 0.17.x feed: unchanged schema 1 envelope, strict 0.17.0 validation, written first.
                raw = json.dumps(up.snapshot, separators=(",", ":"), allow_nan=False).encode()
                legacy = json.loads(raw)
                verify_snapshot(legacy, args.min_cards)
                verify_legacy_017(legacy)
                atomic_write(args.output, raw)
                pokemon_ok = True
                print(f"{len(up.snapshot['cards']):,} cards, {len(raw):,} bytes, "
                      f"{len(gzip.compress(raw, compresslevel=9, mtime=0)):,} bytes gzip -9")
            except Exception as exc:  # noqa: BLE001 - isolate Pokemon outage when prior legacy + fresh MTG exist
                if up.previous is not None and finish_mtg is not None:
                    errors.append(f"Pokemon build failed; keeping prior prices.json: {type(exc).__name__}: {exc}")
                    atomic_write(
                        args.output,
                        json.dumps(up.previous, separators=(",", ":"), allow_nan=False).encode("utf-8"),
                    )
                else:
                    raise

        mtg_cards = mtg_dates = None
        if finish_mtg is not None:
            try:
                mtg_cards, mtg_dates, _ = finish_mtg()
            except Exception as exc:  # noqa: BLE001 - legacy users must still receive today's feed
                errors.append(f"Magic build failed; prices-v2.json not updated: {type(exc).__name__}: {exc}")

    v2_written = False
    output_v2 = getattr(args, "output_v2", None)
    per_game_dir = getattr(args, "per_game_dir", None)
    history_dir = getattr(args, "history_dir", None) or (Path(output_v2).parent / "history" if output_v2 else None)
    minimums = {"pokemon": args.min_cards, "mtg": getattr(args, "min_mtg_cards", MIN_MTG_CARDS)}
    if mtg_cards is not None:
        try:
            validate_mtg_rows(mtg_cards, minimums["mtg"])
        except Exception as exc:  # noqa: BLE001 - never let rejected MTG rows touch history/ or prices/
            errors.append(f"MTG coverage validation failed: {type(exc).__name__}: {exc}")
            mtg_cards = mtg_dates = None

    def _commit_staged_history(staged_dir, dest_dir):
        if dest_dir is None:
            return
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        for src in Path(staged_dir).glob("*"):
            if src.is_file():
                atomic_write(dest / src.name, src.read_bytes())

    if output_v2 and not errors and pokemon_ok:
        games = {"pokemon": (up.snapshot["cards"], dict(up.snapshot["updated"]))}
        if mtg_cards is not None:
            games["mtg"] = (mtg_cards, mtg_dates)
        with tempfile.TemporaryDirectory(prefix="miror-hist-v2-") as hist_tmp:
            stage_hist = Path(hist_tmp)
            prepare_history(getattr(args, "history_source", None), stage_hist,
                            seeds=[s for s in (up.previous_v2, up.previous) if s])
            try:
                deltas, windows = profile.run("d7", compute_d7, games, stage_hist)
                fx = profile.run("ecb", fetch_fx, up.previous_v2)
                v2 = assemble_v2(up, up.v2_sources(), games, deltas, windows, fx=fx)
                raw_v2 = profile.run("v2.serialize", lambda: json.dumps(v2, separators=(",", ":"), allow_nan=False).encode())
                coverage = profile.run("v2.verify", verify_snapshot_v2, json.loads(raw_v2), minimums)
                print(f"prices-v2.json: {len(v2['cards']):,} cards, {len(raw_v2):,} bytes, "
                      f"{len(gzip.compress(raw_v2, compresslevel=6, mtime=0)):,} bytes gzip -6, "
                      f"{len(deltas):,} d7 rows, coverage {coverage}")
                if per_game_dir:
                    profile.run("per_game.emit", emit_per_game_feeds, per_game_dir, up, up.v2_sources(),
                                games, deltas, windows, fx, min_cards=minimums)
                    print(f"Per-game feeds written to {per_game_dir}")
                _commit_staged_history(stage_hist, history_dir)
                atomic_write(Path(output_v2), raw_v2)
                v2_written = True
                game_dates = {game: dates for game, (_, dates) in games.items()}
            except Exception as exc:  # noqa: BLE001 - MTG coverage/v2 errors must not block 0.17.x Pokemon publish
                errors.append(f"Multi-game v2 validation failed; keeping prior prices-v2.json: {type(exc).__name__}: {exc}")
                v2_written = False

    if not v2_written:
        if pokemon_ok:
            game_dates = {"pokemon": dict(up.snapshot["updated"])}
            if up.previous_v2 is not None:
                game_dates.update({g: m["updated"] for g, m in (up.previous_v2.get("games") or {}).items()
                                   if g != "pokemon" and isinstance(m, dict)})
            # MTG (or combined) failure must NOT block fresh Pokemon per-game feed emission.
            if per_game_dir:
                poke_games = {"pokemon": (up.snapshot["cards"], dict(up.snapshot["updated"]))}
                poke_history_dir = history_dir or Path(per_game_dir).parent / "history"
                with tempfile.TemporaryDirectory(prefix="miror-hist-poke-") as hist_tmp:
                    stage_hist = Path(hist_tmp)
                    prepare_history(getattr(args, "history_source", None), stage_hist,
                                    seeds=[s for s in (up.previous_v2, up.previous) if s])
                    poke_deltas, poke_windows = profile.run("d7.pokemon", compute_d7, poke_games, stage_hist)
                    fx = profile.run("ecb", fetch_fx, up.previous_v2)
                    preserve_games = previous_sibling_games(per_game_dir, poke_games)
                    profile.run(
                        "per_game.emit", emit_per_game_feeds, per_game_dir, up, up.v2_sources(),
                        poke_games, poke_deltas, poke_windows, fx,
                        preserve_games=preserve_games, min_cards=minimums,
                    )
                    _commit_staged_history(stage_hist, poke_history_dir)
                print(f"Per-game Pokemon feed written to {per_game_dir} (preserved: {sorted(preserve_games)})")
        elif mtg_cards is not None and per_game_dir:
            game_dates = {"mtg": dict(mtg_dates)}
            if up.previous_v2 is not None:
                game_dates.update({g: m["updated"] for g, m in (up.previous_v2.get("games") or {}).items()
                                   if g != "mtg" and isinstance(m, dict)})
            mtg_games = {"mtg": (mtg_cards, dict(mtg_dates))}
            mtg_history_dir = history_dir or Path(per_game_dir).parent / "history"
            with tempfile.TemporaryDirectory(prefix="miror-hist-mtg-") as hist_tmp:
                stage_hist = Path(hist_tmp)
                prepare_history(getattr(args, "history_source", None), stage_hist,
                                seeds=[s for s in (up.previous_v2, up.previous) if s])
                mtg_deltas, mtg_windows = profile.run("d7.mtg", compute_d7, mtg_games, stage_hist)
                fx = profile.run("ecb", fetch_fx, up.previous_v2)
                preserve_games = previous_sibling_games(per_game_dir, mtg_games)
                profile.run(
                    "per_game.emit", emit_per_game_feeds, per_game_dir, up, up.v2_sources(),
                    mtg_games, mtg_deltas, mtg_windows, fx,
                    preserve_games=preserve_games, min_cards=minimums,
                )
                _commit_staged_history(stage_hist, mtg_history_dir)
            print(f"Per-game MTG feed written to {per_game_dir} (preserved: {sorted(preserve_games)})")
        else:
            raise ValueError("; ".join(errors) or "Neither Pokemon nor MTG prices could be built")

    ck_refreshed = False
    if output_v2:
        ck_dir = getattr(args, "ck_dir", None) or Path(output_v2).parent / "ck"
        today_utc = datetime.now(timezone.utc).date().isoformat()
        ck_refreshed = profile.run(
            "ck.shards",
            sync_cardkingdom_shards,
            getattr(args, "ck_source", None),
            ck_dir,
            today_utc,
            rebuild=rebuild,
        )

    report = evaluate_health(game_dates, grace=_grace(args), max_lag_days=getattr(args, "max_lag_days", 0),
                             errors=errors)
    report["profile"] = profile.stages
    report["totalSeconds"] = profile.total()
    print("Profile (s):", json.dumps(profile.stages, sort_keys=True), "total", report["totalSeconds"], flush=True)
    health_output = getattr(args, "health_output", None)
    if health_output:
        atomic_write(Path(health_output), json.dumps(report, indent=2).encode())
    emit_health(report, profile.stages, extra={"prices-v2.json": "written" if v2_written else "NOT updated"})
    write_outputs(getattr(args, "github_output", None),
                  {"v2": str(v2_written).lower(), "ck_refreshed": str(ck_refreshed).lower(), "health_ok": str(report["ok"]).lower()})
    return True


def _grace(args):
    return {"USD": getattr(args, "usd_grace_minutes", DEFAULT_GRACE_MINUTES["USD"]),
            "EUR": getattr(args, "eur_grace_minutes", DEFAULT_GRACE_MINUTES["EUR"])}


def health_only(args):
    """Evaluate the snapshot clients currently see (v2 when present, else legacy)."""
    snapshot = previous_snapshot_v2(args.previous_prices_v2) or (
        previous_snapshot(args.previous_prices) if args.previous_prices else None)
    if snapshot is None:
        report = evaluate_health({}, errors=["No published price snapshot to evaluate"])
    elif snapshot.get("schemaVersion") == V2_SCHEMA:
        report = evaluate_health({g: m["updated"] for g, m in snapshot["games"].items()},
                                 grace=_grace(args), max_lag_days=args.max_lag_days)
    else:
        report = evaluate_health({"pokemon": snapshot["updated"]}, grace=_grace(args), max_lag_days=args.max_lag_days)
    emit_health(report)
    write_outputs(args.github_output, {"health_ok": str(report["ok"]).lower()})
    print(json.dumps(report, indent=2))
    return report


def fetch_prefix(url, size=SOURCES_PREFIX_BYTES):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Range": f"bytes=0-{size - 1}",
                                    "Cache-Control": "no-cache"})
    with urlopen(request, timeout=30) as response:
        return response.read(size)


def _manifest_parity_ok(remote_manifest, local_manifest):
    if not isinstance(remote_manifest, dict) or not isinstance(local_manifest, dict):
        return False
    if not (
        type(remote_manifest.get("schemaVersion")) is int
        and remote_manifest.get("schemaVersion") == 1
        and type(local_manifest.get("schemaVersion")) is int
        and local_manifest.get("schemaVersion") == 1
    ):
        return False
    if remote_manifest.get("fxUpdated") != local_manifest.get("fxUpdated"):
        return False
    r_games = remote_manifest.get("games") or {}
    l_games = local_manifest.get("games") or {}
    if not isinstance(r_games, dict) or not isinstance(l_games, dict) or not r_games.keys() >= l_games.keys():
        return False
    for game, l_entry in l_games.items():
        r_entry = r_games.get(game)
        if not isinstance(r_entry, dict):
            return False
        if not isinstance(l_entry, dict):
            return False
        if not isinstance(l_entry.get("generatedAt"), str) or not l_entry["generatedAt"]:
            return False
        for key in ("path", "sha256", "packTag", "packVersion", "packDbSha256",
                    "cards", "usdCards", "eurCards", "updated", "generatedAt"):
            if key in l_entry and (key not in r_entry or r_entry[key] != l_entry[key]):
                return False
    return True


def _sibling_from_manifest_url(manifest_url, relative_from_root):
    parts = urlsplit(manifest_url)
    path = parts.path
    if path.endswith("/prices/manifest.json"):
        next_path = path.removesuffix("/prices/manifest.json") + "/" + relative_from_root.lstrip("/")
    else:
        next_path = path.rsplit("/", 1)[0] + "/" + relative_from_root.removeprefix("prices/").lstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, next_path, parts.query, ""))


def per_game_origin_matches(manifest_url, root, expected):
    """Compare decoded object bytes, including same-source corrections and standalone FX."""
    remote = json.loads(download(manifest_url))
    if not _manifest_parity_ok(remote, expected):
        return False
    for game, entry in expected["games"].items():
        if not re.fullmatch(r"[a-z0-9-]+", game):
            return False
        rel = f"{game}/prices-v1.json"
        r_path = remote["games"][game].get("path")
        if r_path != f"prices/{rel}":
            return False
        wanted = file_sha256(Path(root) / rel)
        if entry.get("sha256", wanted) != wanted:
            return False
        if hashlib.sha256(download(_sibling_from_manifest_url(manifest_url, r_path))).hexdigest() != wanted:
            return False
    return download(_sibling_from_manifest_url(manifest_url, "prices/fx.json")) == (Path(root) / "fx.json").read_bytes()


def verify_published(
    urls,
    expected_path,
    attempts=4,
    delay=15,
    expect_per_game_dir=None,
    verify_full_sha256=False,
    expect_v1_path=None,
):
    """Confirm every origin now serves the just-built prices-v2.json sources and schema-3 manifest."""
    expected = sources_from_prefix(Path(expected_path).read_bytes()[:SOURCES_PREFIX_BYTES])
    if not expected:
        raise ValueError("Built prices-v2.json has no sources in its first 1 KiB")
    expected_v2_sha = file_sha256(Path(expected_path)) if verify_full_sha256 else None
    expected_v1_sha = (
        file_sha256(Path(expect_v1_path))
        if verify_full_sha256 and expect_v1_path and Path(expect_v1_path).is_file()
        else None
    )
    expected_manifest = None
    if expect_per_game_dir and (Path(expect_per_game_dir) / "manifest.json").is_file():
        expected_manifest = json.loads((Path(expect_per_game_dir) / "manifest.json").read_bytes())
    failures = []
    for url in urls:
        for attempt in range(attempts):
            matched = False
            try:
                served = sources_from_prefix(fetch_prefix(url))
                if served == expected:
                    if verify_full_sha256:
                        actual_v2_sha = hashlib.sha256(download(url)).hexdigest()
                        if actual_v2_sha != expected_v2_sha:
                            served = f"sha256 mismatch ({actual_v2_sha} != {expected_v2_sha})"
                        elif expected_v1_sha is not None:
                            v1_url = url.replace("prices-v2.json", "prices.json")
                            actual_v1_sha = hashlib.sha256(download(v1_url)).hexdigest()
                            if actual_v1_sha != expected_v1_sha:
                                served = f"v1 sha256 mismatch on {v1_url} ({actual_v1_sha} != {expected_v1_sha})"
                            else:
                                matched = True
                        else:
                            matched = True
                    else:
                        matched = True
            except (OSError, HTTPException, EOFError, zlib.error) as exc:
                served = f"error: {exc}"
            if matched:
                print(f"Verified {url}")
                break
            if attempt + 1 < attempts:
                time.sleep(delay)
        else:
            failures.append(f"{url} serves {served!r}")
        if expected_manifest is not None:
            if "/prices/prices-v2.json" in url:
                manifest_url = url.replace("/prices/prices-v2.json", "/prices/manifest.json")
            else:
                manifest_url = url.replace("/prices-v2.json", "/prices/manifest.json")
            for attempt in range(attempts):
                try:
                    served_manifest = per_game_origin_matches(manifest_url, expect_per_game_dir, expected_manifest)
                except (OSError, HTTPException, EOFError, zlib.error, ValueError) as exc:
                    served_manifest = f"error: {exc}"
                if served_manifest is True:
                    print(f"Verified {manifest_url}")
                    break
                if attempt + 1 < attempts:
                    time.sleep(delay)
            else:
                failures.append(f"{manifest_url} diverged from built prices/manifest.json")
    for failure in failures:
        print(f"::error title=Publish verification::{failure}")
    return not failures


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog", type=Path, default=OUTPUT)
    parser.add_argument("--output", type=Path, default=Path("prices.json"), help="Legacy 0.17.x prices.json")
    parser.add_argument("--output-v2", type=Path, help="1.0 multi-game prices-v2.json (default: next to --output)")
    parser.add_argument("--no-v2", action="store_true", help="Only emit the legacy prices.json")
    parser.add_argument("--previous-prices", help="Published legacy snapshot URL or local file")
    parser.add_argument("--previous-prices-v2", help="Published prices-v2.json URL or local file")
    parser.add_argument("--history-source", type=Path, help="Published history/ directory to carry forward")
    parser.add_argument("--history-dir", type=Path, help="Output history/ directory (default: next to prices-v2.json)")
    parser.add_argument("--ck-source", type=Path, help="Published Card Kingdom URL shard directory to carry forward")
    parser.add_argument("--ck-dir", type=Path, help="Output Card Kingdom URL shard directory (default: next to prices-v2.json)")
    parser.add_argument("--packs-manifest", type=Path, help="packs-manifest.json naming staged pokemon/mtg cards.db")
    parser.add_argument("--pokemon-pack-db", type=Path, help="Local pokemon pack cards.db (overrides --packs-manifest)")
    parser.add_argument("--pokemon-pack", help="Pack tag recorded for --pokemon-pack-db (e.g. pokemon-v15)")
    parser.add_argument("--per-game-dir", type=Path, help="Output directory for Contract 2 per-game feeds (prices/)")
    parser.add_argument("--previous-per-game-dir", type=Path, help="Prior published prices/ directory for floors & R2 parity")
    parser.add_argument("--expect-per-game-dir", type=Path, help="Built prices/ directory for --verify-published manifest check")
    parser.add_argument("--mtg-cards-db", type=Path, help="Local mtg cards.db (overrides --packs-manifest)")
    parser.add_argument("--mtg-pack", help="Pack tag recorded for --mtg-cards-db")
    parser.add_argument("--tcgdex-repo", type=Path, help="Reuse a local cards-database checkout")
    parser.add_argument("--cache-dir", type=Path, help="Optional directory for per-source gzipped caches")
    parser.add_argument("--preflight-output", type=Path, help="Write GitHub Actions preflight key=value outputs and exit if unchanged")
    parser.add_argument("--github-output", type=Path, help="Append v2/health_ok outputs (usually $GITHUB_OUTPUT)")
    parser.add_argument("--health-output", type=Path, help="Write the publish-health JSON report here")
    parser.add_argument("--health-only", action="store_true", help="Only evaluate the published snapshot's staleness")
    parser.add_argument("--health-gate", action="store_true", help="Exit 3 when any market lags its expected date")
    parser.add_argument("--max-lag-days", type=int, default=0)
    parser.add_argument("--usd-grace-minutes", type=int, default=DEFAULT_GRACE_MINUTES["USD"])
    parser.add_argument("--eur-grace-minutes", type=int, default=DEFAULT_GRACE_MINUTES["EUR"])
    parser.add_argument("--verify-published", action="append", default=[], metavar="URL",
                        help="Range-read URL and require the sources of --expect-v2 (repeatable)")
    parser.add_argument("--verify-full-sha256", action="store_true",
                        help="Download full prices-v2.json (and --expect-v1 if set) and verify exact SHA-256")
    parser.add_argument("--check-r2-base-url", default=None,
                        help="Optional R2 base URL checked during preflight to detect stale CDN vs GitHub state")
    parser.add_argument("--expect-v2", type=Path, help="Built prices-v2.json for --verify-published")
    parser.add_argument("--expect-v1", type=Path, help="Built legacy prices.json for --verify-published --verify-full-sha256")
    parser.add_argument("--min-cards", type=int, default=MIN_CARDS)
    parser.add_argument("--min-mtg-cards", type=int, default=MIN_MTG_CARDS)
    parser.add_argument("--force", action="store_true", help="Check prior coverage even on deferred builds")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild snapshot even if source stamps match, while reusing caches")
    parser.add_argument("--refetch-usd", action="store_true", help="Explicitly pull USD even if TCGCSV is unchanged")
    args = parser.parse_args()
    if args.output_v2 is None and not args.no_v2:
        args.output_v2 = args.output.with_name("prices-v2.json")
    if args.no_v2:
        args.output_v2 = None
    if args.verify_published:
        if not args.expect_v2:
            parser.error("--verify-published requires --expect-v2")
        sys.exit(0 if verify_published(
            args.verify_published,
            args.expect_v2,
            expect_per_game_dir=args.expect_per_game_dir,
            verify_full_sha256=args.verify_full_sha256,
            expect_v1_path=args.expect_v1,
        ) else 4)
    if args.health_only:
        report = health_only(args)
        sys.exit(3 if args.health_gate and not report["ok"] else 0)
    if args.preflight_output is not None:
        up = inspect_upstream(args, args.tcgdex_repo)
        v2_needed = args.output_v2 is not None
        changed = (up.previous is None or not up.identical or (v2_needed and not up.v2_identical)
                   or args.refetch_usd or args.rebuild)
        sources = up.snapshot["sources"]
        values = {
            "changed": "true" if changed else "false",
            "usd_key": f"usd-{cache_token(sources['tcgcsvUpdated'])}",
            "eur_key": f"eur-{cache_token(sources['cardmarketCreatedAt'])}",
            "tcgdex_key": f"tcgdex-{sources['tcgdexCommit'][:12]}-{up.catalog_hash}",
            "mtg_usd_key": f"usd-mtg-{cache_token(sources['tcgcsvUpdated'])}" if up.mtg else "",
            "mtg_eur_key": f"eur-mtg-{cache_token(up.mtg_created)}" if up.mtg and up.mtg_created else "",
            "mtg_map_key": up.mtg.map_key if up.mtg else "",
            "pokemon_pack": up.pokemon.pack if up.pokemon else "",
        }
        if not changed:
            published = up.previous_v2 or up.previous
            dates = ({g: m["updated"] for g, m in published["games"].items()}
                     if published.get("schemaVersion") == V2_SCHEMA else {"pokemon": published["updated"]})
            report = evaluate_health(dates, grace=_grace(args), max_lag_days=args.max_lag_days)
            emit_health(report, extra={"preflight": "all inputs unchanged"})
            values["health_ok"] = str(report["ok"]).lower()
            r2_repair = False
            if args.check_r2_base_url:
                base = args.check_r2_base_url.rstrip("/")
                try:
                    if v2_needed and up.previous_v2 is not None:
                        served_v2 = sources_from_prefix(fetch_prefix(f"{base}/prices/prices-v2.json"))
                        if served_v2 != up.previous_v2.get("sources"):
                            r2_repair = True
                    if not r2_repair and up.previous is not None:
                        served_v1 = sources_from_prefix(fetch_prefix(f"{base}/prices/prices.json"))
                        if served_v1 != up.previous.get("sources"):
                            r2_repair = True
                    for filename, previous in (("prices-v2.json", args.previous_prices_v2),
                                               ("prices.json", args.previous_prices)):
                        if not r2_repair and previous and Path(previous).is_file():
                            served = download(f"{base}/prices/{filename}")
                            r2_repair = hashlib.sha256(served).hexdigest() != file_sha256(Path(previous))
                    pg_prev_dir = getattr(args, "previous_per_game_dir", None) or getattr(args, "per_game_dir", None)
                    if not r2_repair and pg_prev_dir and (Path(pg_prev_dir) / "manifest.json").is_file():
                        local_manifest = json.loads((Path(pg_prev_dir) / "manifest.json").read_bytes())
                        r2_repair = not per_game_origin_matches(
                            f"{base}/prices/manifest.json", pg_prev_dir, local_manifest)
                except (OSError, HTTPException, EOFError, zlib.error, ValueError):
                    r2_repair = True
            values["r2_repair"] = "true" if r2_repair else "false"
        write_outputs(args.preflight_output, values)
        if not changed:
            print("All inputs unchanged. Preflight exited early.")
        return
    sync(args, args.tcgdex_repo)
    if args.health_gate and args.health_output and args.health_output.is_file():
        if not json.loads(args.health_output.read_bytes())["ok"]:
            sys.exit(3)


if __name__ == "__main__":
    main()
