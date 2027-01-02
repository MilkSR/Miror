#!/usr/bin/env python3
"""Publish the web catalog from an authenticated Miror content release.

Run with Python 3.10+ and either cryptography or OpenSSL. The signed database can
bootstrap the set ID map. Use --set-id-map PATH to supply an explicit seed.
"""

import argparse
import base64
import gzip
import zlib
from http.client import HTTPException
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


OUTPUT = Path(__file__).resolve().parents[2] / "docs/s/catalog.json"
RELEASES = "https://api.github.com/repos/MilkSR/Miror/releases"
FILES = ("cards.db", "master_index_v3.bin", "master_index_v3_ids.txt")
KEYS = {
    "0140a43a": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEOocivjh2kxNix2msUUa+WMy4jlK5"
                "kh3h/hSF+pgTE6lWhfZ4ezHTta8Cb/c+6V4pG2ASXfC4B/83X+ZgE6dGUA==",
    "e37bb53f": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE+Sp6mqrcInb34ABINbMCwrVx+94w"
                "nFZYWtUI6uijOjFKJbtzfLCHf+FGV0evv3maf3ETi/youJ45KkkNA2Mpxw==",
}


def content_version(tag):
    if not re.fullmatch(r"content-v[1-9][0-9]{0,9}", tag) or int(tag[9:]) > 0x7fffffff:
        raise ValueError("Expected a content-vN release tag")
    return int(tag[9:])


def parse_pack_tag(tag, expected_pack_id=None):
    """Parse `<pack_id>-v<N>` into `(pack_id, version)` or raise ValueError."""
    match = re.fullmatch(r"([a-z0-9]+(?:-[a-z0-9]+)*)-v([1-9][0-9]{0,9})", str(tag))
    if not match or int(match[2]) > 0x7fffffff:
        raise ValueError(f"Expected a <pack>-vN tag, got {tag!r}")
    pack_id, version = match[1], int(match[2])
    if expected_pack_id is not None and pack_id != expected_pack_id:
        raise ValueError(f"Expected pack_id {expected_pack_id!r}, got {pack_id!r}")
    return pack_id, version


def github_headers():
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "MirorWebCatalogSync/1.0"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    return headers


def download_release(tag, dest):
    validate = parse_pack_tag if tag and tag.startswith("pokemon-v") else content_version
    if tag:
        validate(tag)
    endpoint = RELEASES + ("/tags/" + tag if tag else "/latest")
    with urlopen(Request(endpoint, headers=github_headers()), timeout=30) as response:
        release = json.load(response)
    if tag and release["tag_name"] != tag:
        raise ValueError("GitHub returned a different release")
    tag = release["tag_name"]
    validate(tag)
    assets = {asset["name"]: asset["size"] for asset in release["assets"]}
    for name in FILES:
        size = assets[name]
        if not 0 < size <= 512 * 1024 * 1024:
            raise ValueError(f"Invalid release asset size for {name}")
        print(f"Downloading {tag}/{name} ({size:,} bytes)", flush=True)
        url = f"https://github.com/MilkSR/Miror/releases/download/{tag}/{name}"
        with urlopen(url, timeout=120) as response, (dest / name).open("xb") as out:
            while chunk := response.read(1024 * 1024):
                if out.tell() + len(chunk) > size:
                    raise ValueError(f"Oversized asset: {name}")
                out.write(chunk)
            if out.tell() != size:
                raise ValueError(f"Incomplete download: {name}")
    return tag


def digest(path, body_size=None):
    """Stream exactly the signed bytes, preserving every newline and CR."""
    sha = hashlib.sha256()
    remaining = path.stat().st_size if body_size is None else body_size
    previous = b"\n"
    marker = b"\n#miror-sig-"
    with path.open("rb") as stream:
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError(f"Truncated {path.name}")
            if body_size is not None:
                window = previous + chunk
                if marker in window:
                    raise ValueError("Multiple signature markers")
                previous = window[-len(marker):]
            sha.update(chunk)
            remaining -= len(chunk)
    return sha.digest()


def signed_ids(path):
    size = path.stat().st_size
    with path.open("rb") as stream:
        stream.seek(max(0, size - 4096))
        tail = stream.read()
    separator = tail.rfind(b"\n", 0, -1)
    if separator < 0 or not tail.endswith(b"\n"):
        raise ValueError("Missing trailing signature line")
    line = tail[separator + 1:-1]
    if len(line) > 512:
        raise ValueError("Signature line too long")
    parts = line.decode("utf-8").strip().split()
    marker = parts[0] if parts else ""
    ids_digest = digest(path, size - len(tail) + separator + 1)
    if marker == "#miror-sig-v1" and len(parts) == 3:
        _, key_id, encoded = parts
        if key_id not in KEYS:
            raise ValueError("Unknown signing key")
        signature = base64.b64decode(encoded, validate=True)
        if not signature:
            raise ValueError("Empty signature")
        return {
            "scheme": "v1",
            "key_id": key_id,
            "pack_id": "pokemon",
            "pack_version": None,
            "format_gen": None,
            "signature": signature,
            "ids_digest": ids_digest,
        }
    if marker == "#miror-sig-v2" and len(parts) == 6:
        _, key_id, pack_id, raw_version, raw_format_gen, encoded = parts
        if key_id not in KEYS:
            raise ValueError("Unknown signing key")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", pack_id) or len(pack_id) > 64:
            raise ValueError(f"Invalid pack_id in signature: {pack_id!r}")
        if not re.fullmatch(r"[1-9][0-9]*", raw_version) or not re.fullmatch(r"[1-9][0-9]*", raw_format_gen):
            raise ValueError("Non-canonical version or format_gen in v2 signature")
        pack_version = int(raw_version)
        format_gen = int(raw_format_gen)
        if pack_version > 0x7fffffff or format_gen > 0x7fffffff:
            raise ValueError("v2 signature integer exceeds int32 bound")
        signature = base64.b64decode(encoded, validate=True)
        if not signature:
            raise ValueError("Empty signature")
        return {
            "scheme": "v2",
            "key_id": key_id,
            "pack_id": pack_id,
            "pack_version": pack_version,
            "format_gen": format_gen,
            "signature": signature,
            "ids_digest": ids_digest,
        }
    raise ValueError("Unsupported signature or unknown signing key")


def verify_openssl(key, signature, message):
    executable = shutil.which("openssl")
    if not executable and os.name == "nt":
        # Git for Windows ships OpenSSL outside the default PATH.
        bundled = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/usr/bin/openssl.exe"
        if bundled.is_file():
            executable = str(bundled)
    if not executable:
        raise RuntimeError("Signature verification requires cryptography or OpenSSL")
    with tempfile.TemporaryDirectory() as temp:
        pem = Path(temp) / "key.pem"
        sig = Path(temp) / "signature.der"
        pem.write_bytes(b"-----BEGIN PUBLIC KEY-----\n" + base64.encodebytes(key) + b"-----END PUBLIC KEY-----\n")
        sig.write_bytes(signature)
        subprocess.run([executable, "dgst", "-sha256", "-verify", str(pem), "-signature", str(sig)],
                       input=message, check=True)


def verify_release(directory, version, pack_id="pokemon", format_gen=1):
    """ContentSignature.kt wire format (v2 and legacy v1). No SQLite operations before this succeeds."""
    if not 0 < version <= 0x7fffffff:
        raise ValueError("Invalid content version")
    cards, index, ids = (directory / name for name in FILES)
    parsed = signed_ids(ids)
    key_id = parsed["key_id"]
    signature = parsed["signature"]
    ids_digest = parsed["ids_digest"]
    key = base64.b64decode(KEYS[key_id], validate=True)
    if parsed["scheme"] == "v2":
        if parsed["pack_id"] != pack_id:
            raise ValueError(f"Pack mismatch: signed {parsed['pack_id']!r}, expected {pack_id!r}")
        if parsed["pack_version"] != version:
            raise ValueError(f"Version mismatch: signed {parsed['pack_version']}, expected {version}")
        if parsed["format_gen"] != format_gen:
            raise ValueError(f"Format generation mismatch: signed {parsed['format_gen']}, expected {format_gen}")
        pack_bytes = pack_id.encode("ascii")
        message = (
            b"miror.content.v2\x00"
            + struct.pack(">B", len(pack_bytes))
            + pack_bytes
            + struct.pack(">II", version, format_gen)
            + digest(cards)
            + digest(index)
            + ids_digest
        )
    else:
        message = (b"miror.content.v1\x00" + struct.pack(">I", version)
                   + digest(cards) + digest(index) + ids_digest)
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:
        verify_openssl(key, signature, message)
    else:
        public_key = serialization.load_der_public_key(key)
        if not isinstance(public_key, ec.EllipticCurvePublicKey) or not isinstance(public_key.curve, ec.SECP256R1):
            raise ValueError("Expected ECDSA P-256")
        public_key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
    label = f"{pack_id}-v{version}" if parsed["scheme"] == "v2" else f"v{version}"
    print(f"Verified ECDSA P-256 ({parsed['scheme']}) signature for {label} with key {key_id}")
    return parsed


def latest_manifest(urls):
    packs = {}
    for url in urls:
        try:
            nonce = os.environ.get("GITHUB_RUN_ID", "manual") + "-" + os.environ.get("GITHUB_RUN_ATTEMPT", "1")
            endpoint = url + ("&" if "?" in url else "?") + "run=" + nonce
            with urlopen(Request(endpoint, headers={"User-Agent": "MirorWebCatalogSync/1.0"}), timeout=30) as resp:
                doc = json.load(resp)
            if not isinstance(doc, dict) or type(doc.get("schemaVersion")) is not int or doc["schemaVersion"] != 1 or not isinstance(doc.get("packs"), dict):
                continue
            for game, entry in doc["packs"].items():
                version = entry.get("version") if isinstance(entry, dict) else None
                if type(version) is not int or not 0 < version <= 0x7fffffff:
                    continue
                tag = f"{game}-v{version}"
                if entry.get("tag", tag) != tag or not isinstance(entry.get("files"), list):
                    continue
                names = {item.get("name") for item in entry["files"] if isinstance(item, dict)
                         and isinstance(item.get("name"), str) and (item.get("primaryUrl") or item.get("fallbackUrl"))
                         and type(item.get("rawBytes")) is int and item["rawBytes"] > 0
                         and re.fullmatch(r"[a-fA-F0-9]{64}", str(item.get("rawSha256")))}
                if not names.issuperset(FILES):
                    continue
                if version > packs.get(game, {}).get("version", 0):
                    packs[game] = entry
        except (OSError, HTTPException, ValueError) as exc:
            print(f"Skipping unavailable manifest origin: {exc}")
    if "pokemon" not in packs:
        raise ValueError("No valid Pokemon manifest available")
    return {"packs": packs}


def download_pack_release(manifest_path, dest, pack_id="pokemon"):
    """Download and digest-verify all files of a pack listed in packs-manifest.json."""
    manifest = manifest_path if isinstance(manifest_path, dict) else json.loads(Path(manifest_path).read_bytes())
    pack = (
        manifest
        if isinstance(manifest, dict) and manifest.get("packId") == pack_id and "files" in manifest
        else (manifest.get("packs") or {}).get(pack_id)
    )
    if not isinstance(pack, dict):
        raise ValueError(f"Pack {pack_id!r} not found in {manifest_path}")
    tag = str(pack.get("tag") or f"{pack_id}-v{pack.get('version')}")
    _, version = parse_pack_tag(tag, expected_pack_id=pack_id)
    entries = {e.get("name"): e for e in (pack.get("files") or []) if isinstance(e, dict)}
    for name in FILES:
        entry = entries.get(name)
        if not entry:
            raise ValueError(f"Pack {tag} missing file entry {name}")
        expected_sha = str(entry.get("rawSha256") or "").lower()
        expected_bytes = int(entry["rawBytes"])
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha) or expected_bytes <= 0:
            raise ValueError(f"Invalid digest/size for {tag}/{name}")
        target = Path(dest) / name
        last_error = None
        for url in (entry.get("primaryUrl"), entry.get("fallbackUrl")):
            if not url:
                continue
            try:
                sha, total = hashlib.sha256(), 0
                with urlopen(Request(url, headers={"User-Agent": "MirorWebCatalogSync/1.0"}), timeout=120) as resp, \
                        target.open("wb") as out:
                    stream = gzip.GzipFile(fileobj=resp) if entry.get("transferEncoding") == "gzip" else resp
                    while chunk := stream.read(1024 * 1024):
                        total += len(chunk)
                        if total > expected_bytes:
                            raise ValueError(f"Oversized asset: {name}")
                        sha.update(chunk)
                        out.write(chunk)
                if total != expected_bytes or sha.hexdigest() != expected_sha:
                    raise ValueError(f"Digest mismatch for {name} from {url}")
                last_error = None
                break
            except (OSError, HTTPException, ValueError, EOFError, zlib.error) as exc:
                target.unlink(missing_ok=True)
                last_error = exc
        if last_error is not None:
            raise ValueError(f"Failed to download verified {tag}/{name}: {last_error}")
    return tag, version


# Cached TCGdex variants provide displayPrice. For raw or detailed products
# the first positive metric from TCGdexPriceFetcher.kt's precedence list wins.
USD_KEYS = {
    "normal": "n", "unlimited": "u", "holofoil": "h", "holo": "h",
    "unlimited-holofoil": "l", "reverse-holofoil": "r", "reverse": "r",
    "1st-edition": "f", "1st-edition-holofoil": "F", "market": "m",
}
USD_METRICS = ("marketPrice", "market", "avg", "trend")
USD_ASKS = ("midPrice", "mid", "lowPrice", "low", "directLowPrice", "directLow")
MAX_USD_ASK_CENTS = 1_000_000
KEY_OWNER = {
    "n": "normal", "u": "normal", "f": "normal",
    "h": "holo", "l": "holo", "F": "holo",
    "r": "reverse",
}
EUR_METRICS = ("avg", "trend", "avg30", "avg7", "avg1", "low")
PRICE_KEYS = {
    "USD": {code: key for key, code in reversed(USD_KEYS.items())},
    "EUR": {"a": "avg", "t": "trend", "A": "avg-holo", "T": "trend-holo",
            "e": "fallback", "E": "fallback-holo"},
}


def cents(amount):
    """Keep sub-cent values if the source supplies them."""
    if amount is None:
        return None
    value = Decimal(str(amount)) * 100
    if value <= 0:
        return None
    return int(value) if value == int(value) else float(value)


def first_metric(metrics, fields, max_cents=None):
    for field in fields:
        value = cents(metrics.get(field))
        if value is not None and (max_cents is None or value < max_cents):
            return value
    return None


def usd_metric(metrics):
    return first_metric(metrics, USD_METRICS) or first_metric(metrics, USD_ASKS, MAX_USD_ASK_CENTS)


def add_usd(prices, key, metrics, display=None):
    code = USD_KEYS.get(key.lower())
    value = cents(display) or usd_metric(metrics)
    if code and value:
        prices.setdefault(code, value)


def add_eur(prices, metrics, holo=False, display=None):
    """Retain both the average and trend, and a fallback only if needed."""
    avg, trend, fallback = "ATE" if holo else "ate"
    if value := cents(metrics.get("avg")):
        prices.setdefault(avg, value)
    if value := cents(metrics.get("trend")):
        prices.setdefault(trend, value)
    if avg not in prices and trend not in prices:
        if value := cents(display) or first_metric(metrics, EUR_METRICS[2:]):
            prices.setdefault(fallback, value)


def add_product(prices, product):
    for key, metrics in (product.get("tcgplayer") or {}).items():
        if isinstance(metrics, dict):
            add_usd(prices, key, metrics)
    eur = product.get("cardmarket") or {}
    if eur:
        add_eur(prices, eur)
        add_eur(prices, {key: eur.get(key + "-holo") for key in EUR_METRICS}, True)


# Keep this set alignment in sync with candidateRemoteCardIds in TCGdexPriceFetcher.kt.
# TCGdex's sequential Celebrations numbers cannot be derived from the printed numbers.
CLASSIC_NUMBERS = {
    number: f"CC{index:03}"
    for index, number in enumerate((
        "2_A 4_A 15_A1 73_A 8_A 15_A2 15_A3 24_A 20_A 66_A 9_A 86_A 88_A "
        "93_A 17_A 15_A4 109_A 145_A 107_A 113_A 114_A 54_A 97_A 76_A 60_A"
    ).split(), 1)
}


def candidate_remote_ids(card_id, set_id_map):
    local_set, dash, local_number = card_id.partition("-")
    accepted = {card_id.lower()}
    if not dash:
        return accepted
    group = set_id_map.get(local_set)
    if group is None:
        me = re.fullmatch(r"me(\d+)(\..+)?", local_set, re.I)
        group = "me" + me[1].zfill(2) + (me[2] or "") if me else local_set

    digits = re.sub(r"\D", "", local_number)
    code = local_set.lower()
    number = local_number
    if code.endswith(("tg", "gg")):
        if digits and int(digits) <= 0x7fffffff:
            number = code[-2:] + str(int(digits)).zfill(2)
    elif code == "cel25c":
        if local_number in CLASSIC_NUMBERS:
            group, number = "cel25cc", CLASSIC_NUMBERS[local_number]
    elif code == "ex10" and not digits:
        group = "exu"
    else:
        number = local_number.lstrip("0") or "0"

    numbers = {number}
    if not number.startswith("0"):
        numbers.update(("0" + number, "00" + number))
    prefixed = re.fullmatch(r"(\D+)(\d+)", number)
    if prefixed and int(prefixed[2]) <= 0x7fffffff:
        digits = str(int(prefixed[2]))
        numbers.update((prefixed[1] + digits.zfill(2), prefixed[1] + digits))
    return accepted | {f"{group}-{n}".lower() for n in numbers}


def tag_part(value):
    return re.sub("[^a-z0-9]+", "-", str(value).strip().lower()).strip("-")


def detail_tags(detail):
    """TCGdexPriceFetcher.detailedVariantTags, before market-specific tags."""
    tags = []
    for key, value in detail.items():
        if key in ("pricing", "variantId"):
            continue
        attr = tag_part(key)
        for item in value if isinstance(value, list) else [value]:
            if not attr or item is None or isinstance(item, (list, dict)):
                continue
            raw = str(item).strip()
            if not raw or (attr == "size" and raw.lower() == "standard"):
                continue
            tag = f"variant:{attr}:{tag_part(item)}"
            if _valid_product_tag(tag):
                tags.append(tag)
    return tags


# TCGdexPriceFetcher.selectDetailedPrice and normalizeTcgPlayerVariants.
USD_BY_TYPE = {
    "reverse": ("reverse-holofoil", "reverse", "holofoil", "normal", "unlimited"),
    "holo": ("holofoil", "unlimited-holofoil", "reverse-holofoil", "reverse", "normal"),
    "normal": ("normal", "unlimited", "holofoil", "reverse-holofoil", "reverse"),
    "other": ("normal", "holofoil", "reverse-holofoil", "reverse", "unlimited", "unlimited-holofoil"),
}
USD_ORDER = ("1st-edition-holofoil", "1st-edition", "unlimited-holofoil", "holofoil",
             "reverse-holofoil", "reverse", "normal", "unlimited")


def detailed_usd(source, kind, tags):
    """Select one positive metric for a physical product, including its stamp."""
    stamped = any(f"variant:stamp:{s}" in tags for s in ("1st-edition", "first-edition", "firstedition"))
    values = {}
    for key, metrics in source.items():
        if isinstance(metrics, dict) and (amount := usd_metric(metrics)):
            product = metrics.get("productId")
            values[key.lower()] = (amount, product if product is not None else metrics.get("idProduct"))

    if stamped:
        keys = ("1st-edition-holofoil", "firsteditionholofoil") if kind == "holo" else (
            "1st-edition", "firstedition")
    else:
        # With no printing match, Kotlin falls back to the first normalized key.
        keys = USD_BY_TYPE.get(kind, USD_BY_TYPE["other"]) + USD_ORDER + tuple(sorted(values))
    for key in keys:
        if not stamped and key in ("1st-edition", "1st-edition-holofoil", "firstedition", "firsteditionholofoil"):
            continue
        if key in values:
            amount, product = values[key]
            return amount, product, key
    return None


def detailed_eur(source, kind, has_normal=False, is_shared=True):
    # Cardmarket puts reverse holos in -holo, and only uses -holo for a
    # regular holo when an unstamped normal shares the product without reverse.
    # Shared products exhaust their printing family first; dedicated
    # reverse-only products check each metric pair (avg-holo, avg, ...).
    use_holo = kind == "reverse" or (kind == "holo" and has_normal)
    suffixes = ("-holo", "") if use_holo else ("", "-holo")
    if use_holo and kind == "reverse" and not is_shared:
        fields = (k + s for k in EUR_METRICS for s in suffixes)
    else:
        fields = (k + s for s in suffixes for k in EUR_METRICS)
    amount = first_metric(source, fields)
    if amount:
        return amount, source.get("idProduct"), None
    return None


def product_prices(details, prices):
    """Keep enough information to resolve printings, saved tags and fallback prices."""
    variants = defaultdict(list)
    simple = defaultdict(list)
    products = defaultdict(set)
    eur_plain_normal = set()
    eur_reverse = set()
    eur_non_reverse = set()
    for detail in details:
        cm = (detail.get("pricing") or {}).get("cardmarket") or {}
        raw_cm = cm.get("idProduct") if cm.get("idProduct") is not None else (detail.get("thirdParty") or {}).get("cardmarket")
        cm_pid = tag_part(raw_cm) if raw_cm is not None else ""
        if not cm_pid:
            continue
        kind = (detail.get("type") or "").lower()
        if kind == "reverse":
            eur_reverse.add(cm_pid)
        else:
            eur_non_reverse.add(cm_pid)
            if kind == "normal" and not any(t.startswith("variant:stamp:") for t in detail_tags(detail)):
                eur_plain_normal.add(cm_pid)

    printing_keys = set()
    pending = []
    for detail in details:
        pricing = detail.get("pricing")
        if not pricing:
            continue
        kind = (detail.get("type") or "").lower()
        tags = detail_tags(detail)
        usd_sel = detailed_usd(pricing.get("tcgplayer") or {}, kind, tags)
        if usd_sel:
            usd_pid = tag_part(usd_sel[1]) if usd_sel[1] is not None else ""
            printing_keys.add((usd_pid, kind))
        cm = pricing.get("cardmarket") or {}
        raw_cm = cm.get("idProduct") if cm.get("idProduct") is not None else (detail.get("thirdParty") or {}).get("cardmarket")
        cm_pid = tag_part(raw_cm) if raw_cm is not None else ""
        has_normal = bool(cm_pid and cm_pid in eur_plain_normal and cm_pid not in eur_reverse)
        is_shared = bool(not cm_pid or cm_pid in eur_non_reverse)
        eur_sel = detailed_eur(cm, kind, has_normal, is_shared)
        pending.append((kind, tags, usd_sel, eur_sel))

    for kind, tags, usd_sel, eur_sel in pending:
        if usd_sel:
            usd_pid = tag_part(usd_sel[1]) if usd_sel[1] is not None else ""
            owner = KEY_OWNER.get(USD_KEYS.get(usd_sel[2]))
            if usd_pid and owner and owner != kind and (usd_pid, owner) in printing_keys:
                usd_sel = None
        selections = {"USD": usd_sel, "EUR": eur_sel}
        for currency, selection in selections.items():
            if not selection:
                continue
            amount, product, key = selection
            attributes = tags.copy()
            if product is not None and str(product).strip():
                attributes.append(f"variant:product:{tag_part(product)}")
            if key:
                attributes.append(f"variant:pricekey:{tag_part(key)}")
            attributes = [tag for tag in dict.fromkeys(attributes) if _valid_product_tag(tag)]
            if not attributes:
                continue
            item = [amount, *attributes]
            if item not in variants[currency]:
                variants[currency].append(item)
                products[currency].add(tag_part(product) if product is not None else "")
                # A plain printing can be restored from the shared product ID
                # and separate codes for physical type and TCGplayer price key.
                if tags == [f"variant:type:{kind}"] and kind in ("normal", "reverse", "holo"):
                    if currency == "EUR":
                        simple[currency].append([amount, USD_KEYS[kind]])
                    elif key in USD_ORDER and PRICE_KEYS["USD"][USD_KEYS[key]] == key:
                        simple[currency].append([amount, USD_KEYS[kind], USD_KEYS[key]])

    if not variants:
        return {}
    if "f" in prices or "F" in prices:
        return {"d": dict(variants)}  # Edition selection also uses aggregate products.

    # A single product may have different quotes for normal and reverse.
    # Keeping both lets an unmatched printing use the cheapest detailed quote.
    # Identical quotes collapse to one amount for every printing and tag.
    compact = []
    for currency in ("USD", "EUR"):
        group = variants.get(currency)
        if not group:
            compact.append(None)
        elif all(row[0] == group[0][0] for row in group):
            compact.append(group[0][0])
        elif len(products[currency]) == 1 and len(simple[currency]) == len(group):
            compact.append([next(iter(products[currency])), *simple[currency]])
        else:
            return {"d": dict(variants)}
    return {"p": compact}


def price_data(row, set_id_map):
    """None means the cache is suspect, including its legacy priceMarket."""
    cache = {}
    if row["pricingJson"]:
        try:
            cache = json.loads(row["pricingJson"])
        except json.JSONDecodeError:
            return None
        remote = cache.get("remoteCardId") if isinstance(cache, dict) else None
        if not isinstance(remote, str) or remote.lower() not in candidate_remote_ids(row["id"], set_id_map):
            # For example, ecard3-H1 contains ecard3-1's pricing in both fields.
            return None
    sources = cache.get("sources") or {}
    usd = sources.get("tcgplayer") or {}
    eur = sources.get("cardmarket") or {}
    prices = {}
    for variant in usd.get("variants") or []:
        add_usd(prices, variant["key"], variant.get("metrics") or {}, variant.get("displayPrice"))
    for variant in eur.get("variants") or []:
        add_eur(prices, variant.get("metrics") or {},
                "holo" in variant["key"], variant.get("displayPrice"))
    if usd.get("raw") or eur.get("raw"):
        add_product(prices, {"tcgplayer": usd.get("raw"), "cardmarket": eur.get("raw")})
    # Some sets expose products only through variantsDetailed.
    details = cache.get("variantsDetailed") or []
    for detail in details:
        if product := detail.get("pricing"):
            add_product(prices, product)
    prices.update(product_prices(details, prices))
    if not any(key in prices for key in PRICE_KEYS["USD"]):
        if market := cents(row["priceMarket"]):
            prices["m"] = market
    return prices


def compact_image(url, number, patterns):
    """Index [prefix, zero-padding width, suffix] only for exact matches.

    Scrydex-only / missing-TCGdex image cards normalize to empty string "" so
    viewer.js accepts the catalog entry instead of rejecting null.
    """
    if not url:
        return ""
    if not number:
        return url
    path, tail = url.rsplit("/", 1)
    if tail.startswith(("low.", "high.")):
        path, image_id = path.rsplit("/", 1)
        suffix = "/" + tail
    elif tail.endswith(".png"):
        suffix = "_hires.png" if tail.endswith("_hires.png") else ".png"
        image_id = tail.removesuffix(suffix)
    else:
        return url
    width = 0 if image_id == number else len(image_id)
    if number.rjust(width, "0") != image_id:
        return url
    return patterns.setdefault((path + "/", width, suffix), len(patterns))


def expand_image(value, number, prefixes):
    if not isinstance(value, int):
        return value
    prefix, width, suffix = prefixes[value]
    return prefix + number.rjust(width, "0") + suffix


def build_catalog(db, set_id_map, version, tag):
    patterns, cards = {}, {}
    withheld = 0
    metadata = defaultdict(Counter)
    supertypes = ["Pokémon", "Trainer", "Energy"]
    for row in db.execute("""
        SELECT id, name, number, setId, setName, releaseDate, printedTotal,
               supertype, smallImage, largeImage, pricingJson, priceMarket
        FROM cards ORDER BY setId, CAST(number AS INTEGER), id
    """):
        number = row["number"] or ""
        set_id = row["setId"] or ""
        metadata[set_id][row["setName"] or "", row["releaseDate"] or "", row["printedTotal"]] += 1
        kind = row["supertype"]
        if kind == "Pokemon":
            kind = "Pokémon"
        if kind not in supertypes:
            supertypes.append(kind)
        prices = price_data(row, set_id_map)
        if prices is None:
            withheld += 1
        cards[row["id"]] = [
            row["name"], number, set_id, supertypes.index(kind),
            compact_image(row["smallImage"], number, patterns),
            compact_image(row["largeImage"], number, patterns),
            prices or {},
        ]
    print(f"Withheld {withheld} prices with missing or mismatched remote identities")
    return {
        "contentVersion": version,
        "releaseTag": tag,
        "supertypes": supertypes,
        "imagePrefixes": list(patterns),
        "priceKeys": PRICE_KEYS,
        "priceScale": 100,
        # In v14 basep has one promo with a later date and no printed total.
        # Use the most frequent complete metadata tuple for each set.
        "sets": {key: data.most_common(1)[0][0] for key, data in metadata.items()},
        "setIdMap": set_id_map,
        "cards": cards,
    }


def read_content_meta_set_id_map(db):
    """Read `set_id_map_json` from `content_meta` if present and valid."""
    try:
        row = db.execute("SELECT value FROM content_meta WHERE key = 'set_id_map_json'").fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or not row[0]:
        return None
    try:
        parsed = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, dict) and parsed and all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        return parsed
    return None


def verify_catalog(db, catalog):
    hosts, found = Counter(), Counter()
    rows = 0
    for card_id, small, large in db.execute("SELECT id, smallImage, largeImage FROM cards"):
        row = catalog["cards"][card_id]
        for index, raw_expected in ((4, small), (5, large)):
            expected = raw_expected or ""
            actual = expand_image(row[index], row[1], catalog["imagePrefixes"])
            if actual != expected:
                raise ValueError(f"{card_id} image {index}: {actual!r} != {expected!r}")
            hosts[urlsplit(actual).hostname if actual else "missing"] += 1
        found.update(row[6].keys())
        rows += 1
    if not rows or rows != len(catalog["cards"]):
        raise ValueError(f"Card count mismatch: {rows} vs {len(catalog['cards'])}")
    print(f"Verified {rows:,} rows, {rows * 2:,} exact image fields, "
          f"{len(catalog['sets'])} sets, {len(catalog['imagePrefixes'])} patterns")
    print("Image hosts:", dict(sorted(hosts.items())))
    print("Price fields:", dict(sorted(found.items())))


def valid_mapping(value):
    return isinstance(value, dict) and bool(value) and all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items())


MAX_SAFE_INTEGER = 9_007_199_254_740_991
AGGREGATE_TYPE_KEYS = {"n", "u", "h", "l", "r", "f", "F"}
SCALAR_PRICE_KEYS = AGGREGATE_TYPE_KEYS | {"m", "a", "A", "t", "T", "e", "E"}
PRINTING_NAMES = {
    "normal", "standard", "holo", "holofoil", "reverse",
    "reverse-holo", "reverse-holofoil", "metal", "lenticular",
}
USD_FIELD_KEYS = {
    "normal", "unlimited", "holofoil", "unlimited-holofoil",
    "reverse-holofoil", "1st-edition", "1st-edition-holofoil",
    "reverse", "market", "holo", "firstedition", "firsteditionholofoil",
}
PRODUCT_TAG_RE = re.compile(r"variant:[a-z0-9-]+:[a-z0-9-]+")


def _valid_amount(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value > 0
    except OverflowError:
        return False


def _valid_product_tag(tag):
    if not isinstance(tag, str) or not PRODUCT_TAG_RE.fullmatch(tag):
        return False
    _, attribute, value = tag.split(":")
    if attribute == "type":
        return value in PRINTING_NAMES
    if attribute == "pricekey":
        return value in USD_FIELD_KEYS
    return True


def _valid_detailed_products(products):
    if not isinstance(products, dict) or not products:
        return False
    for currency, quotes in products.items():
        if currency not in ("USD", "EUR"):
            return False
        if not isinstance(quotes, list) or not quotes:
            return False
        for quote in quotes:
            if (
                not isinstance(quote, list)
                or len(quote) <= 1
                or not _valid_amount(quote[0])
                or not all(_valid_product_tag(tag) for tag in quote[1:])
            ):
                return False
    return True


def _valid_compact_products(products):
    if not isinstance(products, list) or len(products) != 2 or not any(p is not None for p in products):
        return False
    for index, product in enumerate(products):
        if product is None or _valid_amount(product):
            continue
        if not isinstance(product, list) or len(product) < 2 or not isinstance(product[0], str):
            return False
        expected_len = 3 if index == 0 else 2
        for row in product[1:]:
            if (
                not isinstance(row, list)
                or len(row) != expected_len
                or not _valid_amount(row[0])
                or not isinstance(row[1], str)
                or row[1] not in ("n", "h", "r")
            ):
                return False
            if index == 0 and (not isinstance(row[2], str) or row[2] not in AGGREGATE_TYPE_KEYS):
                return False
    return True


def _valid_catalog_price_data(prices):
    if not isinstance(prices, dict) or ("d" in prices and "p" in prices):
        return False
    for key, value in prices.items():
        if key == "d":
            if not _valid_detailed_products(value):
                return False
        elif key == "p":
            if not _valid_compact_products(value):
                return False
        elif not (isinstance(key, str) and key in SCALAR_PRICE_KEYS and _valid_amount(value)):
            return False
    return True


def _valid_catalog_image(value, prefix_count):
    return isinstance(value, str) or (type(value) is int and 0 <= value < prefix_count)


def is_valid_catalog_doc(doc):
    if not (
        isinstance(doc, dict)
        and type(doc.get("contentVersion")) is int
        and 1 <= doc["contentVersion"] <= MAX_SAFE_INTEGER
        and type(doc.get("priceScale")) is int
        and doc["priceScale"] == 100
        and doc.get("priceKeys") == PRICE_KEYS
        and isinstance(doc.get("imagePrefixes"), list)
        and valid_mapping(doc.get("setIdMap"))
        and all(isinstance(doc.get(key), dict) and doc[key] for key in ("sets", "cards"))
    ):
        return False
    prefix_count = len(doc["imagePrefixes"])
    if not all(
        isinstance(p, list) and len(p) >= 3 and isinstance(p[0], str)
        and type(p[1]) is int and 0 <= p[1] <= 32 and isinstance(p[2], str)
        for p in doc["imagePrefixes"]
    ):
        return False
    if not all(
        isinstance(s, list) and len(s) >= 2 and isinstance(s[0], str) and isinstance(s[1], str)
        for s in doc["sets"].values()
    ):
        return False
    if not all(
        isinstance(c, list) and len(c) >= 7
        and isinstance(c[0], str) and isinstance(c[1], str) and isinstance(c[2], str)
        and type(c[3]) is int and -MAX_SAFE_INTEGER <= c[3] <= MAX_SAFE_INTEGER
        and _valid_catalog_image(c[4], prefix_count) and _valid_catalog_image(c[5], prefix_count)
        and _valid_catalog_price_data(c[6])
        for c in doc["cards"].values()
    ):
        return False
    return True


def read_optional_json(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError, TypeError):
        return {}


def reconcile_changelogs(manifest, directory):
    directory = Path(directory)
    index = directory / "README.md"
    for game, pack in manifest["packs"].items():
        tag = pack.get("tag") or f"{game}-v{pack['version']}"
        parse_pack_tag(tag, expected_pack_id=game)
        page = directory / f"{tag}.md"
        bullet = f"- [{tag}]({tag}.md)"
        text = index.read_text(encoding="utf-8") if index.is_file() else "# Content Pack Changelogs\n\n"
        if page.is_file():
            if bullet not in text.splitlines():
                index.write_text(text.rstrip() + "\n" + bullet + "\n", encoding="utf-8")
            continue
        try:
            with urlopen(Request(f"{RELEASES}/tags/{tag}", headers=github_headers()),
                         timeout=30) as response:
                release = json.load(response)
        except (OSError, HTTPException, ValueError) as exc:
            print(f"Skipping changelog for {tag}: {exc}")
            continue
        body = release.get("body")
        if not isinstance(body, str) or not body.strip() or not any(
                asset.get("name") == f"{tag}.json" for asset in release.get("assets", [])):
            continue
        directory.mkdir(parents=True, exist_ok=True)
        if not page.exists():
            page.write_text(body.rstrip() + "\n", encoding="utf-8")
        if bullet not in text.splitlines():
            index.write_text(text + ("" if text.endswith("\n") else "\n") + bullet + "\n", encoding="utf-8")


def generate(database_path: Path, set_id_map: dict, version: int, tag: str) -> bytes:
    """Generate the static bundle. Always compare serialized data with the DB."""
    uri = database_path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db_map = read_content_meta_set_id_map(db)
        effective_map = {**(set_id_map if isinstance(set_id_map, dict) else {}), **(db_map or {})}
        if not valid_mapping(effective_map):
            raise ValueError("A valid set ID map is required to bootstrap the catalog")
        catalog = build_catalog(db, effective_map, version, tag)
        encoded = json.dumps(catalog, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        data = encoded.replace("\u2014", "\\u2014").encode("utf-8")
        parsed = json.loads(data)
        if not is_valid_catalog_doc(parsed):
            raise ValueError("Generated catalog violates the viewer contract")
        verify_catalog(db, parsed)
        return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="content-vN or pokemon-vN, or omit to use the latest release")
    parser.add_argument("--packs-manifest", type=Path, help="Optional packs-manifest.json to upgrade from signed pokemon pack")
    parser.add_argument("--pack-release-dir", type=Path, help="Optional local signed pokemon-vN release directory")
    parser.add_argument("--set-id-map", type=Path, help="Optional JSON map to seed the catalog")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="Output catalog.json path")
    parser.add_argument("--reconcile-changelogs", type=Path)
    args = parser.parse_args()
    output_path = args.output
    previous = read_optional_json(output_path)
    previous_valid = is_valid_catalog_doc(previous)
    if args.set_id_map:
        mapping = json.loads(args.set_id_map.read_bytes())
    elif previous_valid:
        mapping = previous["setIdMap"]
    else:
        root = Path(__file__).resolve().parents[2]
        registry = root / "scripts/ContentUpdate/data/pack_identity_registry.json"
        if root.name == "miror_web_mirror":
            registry = root.parent / "data/pack_identity_registry.json"
        seed = read_optional_json(registry)
        mapping = seed.get("set_id_map", {}) if isinstance(seed, dict) else {}
    if args.packs_manifest and args.reconcile_changelogs:
        reconcile_changelogs(json.loads(args.packs_manifest.read_bytes()), args.reconcile_changelogs)

    with tempfile.TemporaryDirectory(prefix="miror-content-") as temp:
        folder = Path(temp)
        if args.pack_release_dir is not None:
            folder = args.pack_release_dir
            if args.tag:
                _, version = parse_pack_tag(args.tag, expected_pack_id="pokemon")
                tag = args.tag
            else:
                parsed = signed_ids(folder / FILES[2])
                if parsed["scheme"] != "v2" or parsed["pack_id"] != "pokemon":
                    raise ValueError("--tag is required for legacy v1 local release directories")
                version = parsed["pack_version"]
                tag = f"pokemon-v{version}"
            verify_release(folder, version, pack_id="pokemon", format_gen=1)
        elif args.packs_manifest is not None:
            tag, version = download_pack_release(args.packs_manifest, folder, pack_id="pokemon")
            verify_release(folder, version, pack_id="pokemon", format_gen=1)
        else:
            tag = download_release(args.tag, folder)
            if tag.startswith("pokemon-v"):
                _, version = parse_pack_tag(tag, expected_pack_id="pokemon")
                verify_release(folder, version, pack_id="pokemon", format_gen=1)
            else:
                version = content_version(tag)
                verify_release(folder, version)
        if previous_valid and version < previous.get("contentVersion", 0):
            print(f"Keeping newer catalog v{previous['contentVersion']}")
            return
        data = generate(folder / FILES[0], mapping, version, tag)

    print(f"{tag}: {len(data):,} bytes raw, {len(gzip.compress(data, compresslevel=9, mtime=0)):,} bytes gzip -9")
    print("SHA-256:", hashlib.sha256(data).hexdigest())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Publish atomically only after the serialized catalog has passed every check.
    with tempfile.TemporaryDirectory(dir=output_path.parent) as temp:
        pending = Path(temp) / output_path.name
        pending.write_bytes(data)
        pending.replace(output_path)


if __name__ == "__main__":
    main()
