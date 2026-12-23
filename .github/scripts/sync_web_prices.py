#!/usr/bin/env python3
"""Build Sigil's daily USD and EUR snapshot with Python 3.10+ and Git."""

import argparse
import gzip
import hashlib
import http.client
import json
import math
import re
import ssl
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from sync_web_catalog import (
    CLASSIC_NUMBERS, KEY_OWNER, OUTPUT, PRICE_KEYS, USD_KEYS, add_product,
    candidate_remote_ids, detail_tags, detailed_eur, detailed_usd, tag_part,
)


DATABASE = "https://github.com/tcgdex/cards-database.git"
TCGCSV = "https://tcgcsv.com/tcgplayer/3"
GUIDE = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_6.json"
USER_AGENT = "MirorWebPriceSync/1.0 (+https://miror.dog)"
HEADERS = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
ATTRIBUTES = ("type", "subtype", "size", "stamp", "foil")
MIN_CARDS = 15_000
CREATED_AT_RE = re.compile(rb'"createdAt"\s*:\s*"([^"]+)"')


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
        except (OSError, HTTPException) as exc:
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
        except (OSError, HTTPException) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def tcgcsv_rows(endpoint):
    data = json.loads(download(f"{TCGCSV}/{endpoint}"))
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
    for field in ("midPrice", "lowPrice", "directLowPrice"):
        value = row.get(field)
        if positive(value) and value < 10_000:
            return value
    return None


def usd_index():
    groups = {row["groupId"] for row in tcgcsv_rows("groups")}
    if not groups or not all(type(g) is int and g > 0 for g in groups):
        raise ValueError("Invalid TCGCSV groups")
    print(f"Downloading {len(groups)} Pokemon groups", flush=True)
    products = defaultdict(dict)
    skipped = Counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for rows in pool.map(tcgcsv_rows, [f"{g}/prices" for g in sorted(groups)]):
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
            if quote in rows[currency]:
                continue
            rows[currency].append(quote)
            if compact[i] is None:
                compact[i] = [product_id]
            if (tags != [f"variant:type:{kind}"] or kind not in ("normal", "holo", "reverse")
                    or product_id != compact[i][0] or (key and USD_KEYS[key] not in "nuhlrfF")):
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


# Mirror viewer.js validPriceData. A bad entry invalidates the whole download.
PRINTINGS = {"normal", "standard", "holo", "holofoil", "reverse",
             "reverse-holo", "reverse-holofoil", "metal", "lenticular"}


def valid_tag(value):
    if not isinstance(value, str) or not re.fullmatch(r"variant:[a-z0-9-]+:[a-z0-9-]+", value):
        return False
    _, key, part = value.split(":")
    if key == "type":
        return part in PRINTINGS
    if key == "pricekey":
        return part in USD_KEYS or part in ("firstedition", "firsteditionholofoil")
    return True


def valid_compact(product, index):
    if product is None or positive(product):
        return True
    return (isinstance(product, list) and len(product) >= 2 and isinstance(product[0], str)
            and all(isinstance(row, list) and len(row) == 3 - index and positive(row[0])
                    and row[1] in ("n", "h", "r") and (index or row[2] in tuple("nuhlrfF"))
                    for row in product[1:]))


def valid_price_data(prices):
    if not isinstance(prices, dict) or ("d" in prices and "p" in prices):
        return False
    for key, value in prices.items():
        if key == "d":
            if not isinstance(value, dict) or not value or value.keys() - {"USD", "EUR"}:
                return False
            for quotes in value.values():
                if not isinstance(quotes, list) or not quotes:
                    return False
                if not all(isinstance(q, list) and len(q) >= 2 and positive(q[0])
                           and all(map(valid_tag, q[1:])) for q in quotes):
                    return False
        elif key == "p":
            if not (isinstance(value, list) and len(value) == 2 and value != [None, None]
                    and all(valid_compact(item, i) for i, item in enumerate(value))):
                return False
        elif (key not in PRICE_KEYS["USD"] and key not in PRICE_KEYS["EUR"]) or not positive(value):
            return False
    return True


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
        # Python 3.11+ also parses compact and week dates. Require YYYY-MM-DD.
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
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


def previous_snapshot(location):
    if not location:
        return None
    location = str(location)
    raw = download(location) if location.startswith(("https://", "http://")) else Path(location).read_bytes()
    snapshot = json.loads(raw)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("sources"), dict):
        raise ValueError("Missing previous source timestamps")
    return snapshot


def source_time(value):
    if not isinstance(value, str):
        raise ValueError("Invalid price source timestamp")
    # Python 3.10 requires a colon in a numeric UTC offset.
    normalized = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value.replace("Z", "+00:00"))
    stamp = datetime.fromisoformat(normalized)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def remote_head(url=DATABASE):
    out = subprocess.check_output(["git", "ls-remote", url, "HEAD"], text=True, timeout=30).strip()
    commit = out.split()[0] if out else ""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"Invalid remote HEAD for {url}: {out!r}")
    return commit


def probe_cardmarket_created_at():
    """Read createdAt from the first 256 bytes via HTTP Range, falling back to full download."""
    try:
        req = Request(GUIDE, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-255"})
        with open_request(req) as response:
            prefix = response.read(512)
            if response.headers.get("Content-Encoding") == "gzip":
                prefix = gzip.decompress(prefix)
            match = CREATED_AT_RE.search(prefix)
            if match and response.status == 206:
                return match.group(1).decode("ascii"), None
            if response.status == 200:
                full = prefix + response.read()
                guide = json.loads(full)
                return guide["createdAt"], guide
    except (OSError, HTTPException, UnicodeDecodeError, ValueError, KeyError):
        pass
    guide = json.loads(download(GUIDE))
    return guide["createdAt"], guide


def cache_token(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def read_gzip_json(path):
    if not path or not path.is_file():
        return None
    try:
        return json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, EOFError, ValueError):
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


def inspect_upstream(args, repo=None):
    catalog_bytes = args.catalog.read_bytes()
    catalog = json.loads(catalog_bytes)
    if catalog.get("priceScale") != 100 or catalog.get("priceKeys") != PRICE_KEYS:
        raise ValueError("Unsupported catalog price encoding")
    commit = (subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
              if repo is not None else remote_head())
    updated = download("https://tcgcsv.com/last-updated.txt").decode().strip()
    eur_created, preloaded_guide = probe_cardmarket_created_at()
    sources = {"tcgcsvUpdated": updated, "cardmarketCreatedAt": eur_created, "tcgdexCommit": commit}
    snapshot = {
        "schemaVersion": 1,
        "contentVersion": catalog["contentVersion"],
        "updated": {"USD": date.fromisoformat(updated[:10]).isoformat(),
                    "EUR": source_time(eur_created).astimezone(timezone.utc).date().isoformat()},
        "sources": sources,
    }
    print("Sources:", sources, flush=True)
    previous = previous_snapshot(args.previous_prices)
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
    catalog_hash = hashlib.sha256(catalog_bytes).hexdigest()[:16]
    return catalog, catalog_hash, snapshot, previous, identical, preloaded_guide


def sync(args, repo=None):
    catalog, catalog_hash, snapshot, previous, identical, preloaded_guide = inspect_upstream(args, repo)
    refetch_usd = getattr(args, "refetch_usd", False)
    rebuild = getattr(args, "rebuild", False)
    if previous is not None and identical and not refetch_usd and not rebuild:
        print("All four inputs unchanged. No output written.")
        return False

    cache_dir = getattr(args, "cache_dir", None)
    sources = snapshot["sources"]
    eur_cache = cache_dir / f"eur-{cache_token(sources['cardmarketCreatedAt'])}.json.gz" if cache_dir else None
    usd_cache = cache_dir / f"usd-{cache_token(sources['tcgcsvUpdated'])}.json.gz" if cache_dir else None
    tcgdex_cache = (cache_dir / f"tcgdex-{sources['tcgdexCommit'][:12]}-{catalog_hash}.json.gz"
                    if cache_dir and repo is None else None)

    cached_eur = read_gzip_json(eur_cache)
    if isinstance(cached_eur, dict) and cached_eur:
        eur = {int(k): v for k, v in cached_eur.items()}
        print(f"Restored {len(eur):,} Cardmarket products from cache", flush=True)
    else:
        guide = preloaded_guide if preloaded_guide is not None else json.loads(download(GUIDE))
        if guide.get("createdAt") != sources["cardmarketCreatedAt"]:
            sources["cardmarketCreatedAt"] = guide["createdAt"]
            snapshot["updated"]["EUR"] = (
                source_time(guide["createdAt"]).astimezone(timezone.utc).date().isoformat()
            )
        eur = {row["idProduct"]: row for row in guide["priceGuides"]}
        write_gzip_json(eur_cache, eur)

    cached_usd = None if refetch_usd else read_gzip_json(usd_cache)
    if isinstance(cached_usd, dict) and cached_usd:
        usd = {int(k): v for k, v in cached_usd.items()}
        print(f"Restored {len(usd):,} TCGplayer products from cache", flush=True)
    else:
        usd = usd_index()
        write_gzip_json(usd_cache, usd)

    if not eur or not usd:
        raise ValueError("Missing price guide")
    print(f"Loaded {len(usd):,} TCGplayer and {len(eur):,} Cardmarket products", flush=True)

    cached_tcgdex = read_gzip_json(tcgdex_cache)
    if (isinstance(cached_tcgdex, dict)
            and isinstance(cached_tcgdex.get("matched"), dict)
            and isinstance(cached_tcgdex.get("skipped"), dict)
            and cached_tcgdex["matched"]):
        print(f"Restored {len(cached_tcgdex['matched']):,} parsed TCGdex cards from cache", flush=True)
        snapshot["cards"] = price_matched_cards(
            cached_tcgdex["matched"], cached_tcgdex["skipped"], usd, eur
        )
    elif repo is not None:
        snapshot["cards"] = build_cards(catalog, repo, usd, eur)
    else:
        with tempfile.TemporaryDirectory(prefix="miror-prices-") as temp:
            cloned = Path(temp) / "cards-database"
            subprocess.run(["git", "clone", "--depth=1", DATABASE, str(cloned)], check=True)
            head = subprocess.check_output(["git", "-C", str(cloned), "rev-parse", "HEAD"], text=True).strip()
            sources["tcgdexCommit"] = head
            matched, skipped = load_tcgdex_cards(catalog, cloned)
            if cache_dir:
                actual_cache = cache_dir / f"tcgdex-{head[:12]}-{catalog_hash}.json.gz"
                write_gzip_json(actual_cache, {"matched": matched, "skipped": dict(skipped)})
            snapshot["cards"] = price_matched_cards(matched, skipped, usd, eur)

    raw = json.dumps(snapshot, separators=(",", ":"), allow_nan=False).encode()
    verify_snapshot(json.loads(raw), args.min_cards)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        pending = Path(temp) / "prices.json"
        pending.write_bytes(raw)
        pending.replace(args.output)
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    print(f"{len(snapshot['cards']):,} cards, {len(raw):,} bytes, {len(compressed):,} bytes gzip -9")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=OUTPUT)
    parser.add_argument("--output", type=Path, default=Path("prices.json"))
    parser.add_argument("--previous-prices", help="Published snapshot URL or local file")
    parser.add_argument("--tcgdex-repo", type=Path, help="Reuse a local cards-database checkout")
    parser.add_argument("--cache-dir", type=Path, help="Optional directory for per-source gzipped caches")
    parser.add_argument("--preflight-output", type=Path, help="Write GitHub Actions preflight key=value outputs and exit if unchanged")
    parser.add_argument("--min-cards", type=int, default=MIN_CARDS)
    parser.add_argument("--force", action="store_true", help="Check prior coverage even on deferred builds")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild snapshot even if source stamps match, while reusing caches")
    parser.add_argument("--refetch-usd", action="store_true", help="Explicitly pull USD even if TCGCSV is unchanged")
    args = parser.parse_args()
    if args.preflight_output is not None:
        _, catalog_hash, snapshot, previous, identical, _ = inspect_upstream(args, args.tcgdex_repo)
        changed = previous is None or not identical or args.refetch_usd or args.rebuild
        sources = snapshot["sources"]
        lines = [
            f"changed={'true' if changed else 'false'}",
            f"usd_key=usd-{cache_token(sources['tcgcsvUpdated'])}",
            f"eur_key=eur-{cache_token(sources['cardmarketCreatedAt'])}",
            f"tcgdex_key=tcgdex-{sources['tcgdexCommit'][:12]}-{catalog_hash}",
        ]
        with args.preflight_output.open("a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
        if not changed:
            print("All four inputs unchanged. Preflight exited early.")
        return
    sync(args, args.tcgdex_repo)


if __name__ == "__main__":
    main()
