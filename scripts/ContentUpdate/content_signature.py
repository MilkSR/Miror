"""
Detached signatures for Miror content releases (`miror.content.v2`, plus local-only `v1`).

A content pack release is three files that must move together: ``cards.db``,
``master_index_v3.bin`` and ``master_index_v3_ids.txt``. Miror Link relays those files
between phones over an untrusted radio, so the receiver cannot trust the sender to tell
the truth about them. The signature is what lets a device check, offline and unaided,
that a package came from this pipeline regardless of which peer handed it over.

Design notes that are load-bearing rather than stylistic:

*One signature over per-pack identity, version, format generation, and all three digests.*
``miror.content.v2`` binds ``(pack_id, pack_version, format_gen, db_sha256, bin_sha256,
ids_body_sha256)`` into a single signed message:

* ``pack_id`` (``"pokemon"``, ``"mtg"``, future ``"pokemon-jp"``) prevents cross-game pack
  swaps over network or Miror Link relay.
* ``pack_version`` is monotonic independently per pack (``pokemon`` ``15, 16...``;
  ``mtg`` ``1, 2...``), preventing version-pinning or rollback attacks.
* ``format_gen`` (``1`` = Miror ``1.0`` read-only pack format) prevents cross-format
  ingestion and keeps legacy ``0.17.x`` ``#miror-sig-v1`` clients from ingesting ``1.0``
  packs.
* All three file SHA-256 digests live in one signed message so mix-and-match across
  genuine releases is structurally unsigned.

*The signature lives in the package, appended last.*  It travels inside the ids file so a
device can relay exact signed pack bytes without re-signing, and is appended last so
gallery row positions never shift.

ECDSA P-256 rather than Ed25519: Miror's ``minSdk`` is 26, and Ed25519 only reached the
Android platform JCA in API 33. ``SHA256withECDSA`` has been available since API 1 and
pairs directly with iOS ``SecKeyVerifySignature``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import re
import struct
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

CARDS_DB = "cards.db"
INDEX_BIN = "master_index_v3.bin"
INDEX_IDS = "master_index_v3_ids.txt"
RELEASE_FILES = (CARDS_DB, INDEX_BIN, INDEX_IDS)

SIGNATURE_PREFIX = "#miror-sig-"
SIGNATURE_TAG_V2 = "miror-sig-v2"
SIGNATURE_TAG_V1 = "miror-sig-v1"
SIGNATURE_TAG = SIGNATURE_TAG_V2

# Domain separation: a signature produced for any other purpose or format version
# must never be reinterpretable here.
DOMAIN_V2 = b"miror.content.v2\x00"
DOMAIN_V1 = b"miror.content.v1\x00"
DOMAIN = DOMAIN_V2

DEFAULT_PACK_ID = "pokemon"
CURRENT_FORMAT_GEN = 1
MAX_PACK_ID_BYTES = 64
MAX_POSITIVE_INT32 = 0x7FFFFFFF

_PACK_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_CANONICAL_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")
_RESERVED_PACK_IDS = frozenset({"content", "metadata"})


class ContentSignatureError(Exception):
    """Raised for any malformed, missing or invalid release signature."""


@dataclass(frozen=True)
class ParsedSignatureV2:
    key_id: str
    pack_id: str
    pack_version: int
    format_gen: int
    signature: bytes


# -------------------------------------------------------------------- pack validation


def validate_pack_id(pack_id: str) -> str:
    """Validate canonical lowercase pack identifier (e.g. 'pokemon', 'mtg', 'pokemon-jp')."""
    if not isinstance(pack_id, str):
        raise ContentSignatureError(f"pack_id must be a string, got {pack_id!r}")
    if (
        not pack_id
        or len(pack_id) > MAX_PACK_ID_BYTES
        or pack_id in _RESERVED_PACK_IDS
        or not _PACK_ID_RE.fullmatch(pack_id)
    ):
        raise ContentSignatureError(f"invalid canonical pack_id: {pack_id!r}")
    return pack_id


def _validate_positive_int32(value: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= MAX_POSITIVE_INT32):
        raise ContentSignatureError(f"{label} must be in 1..{MAX_POSITIVE_INT32}, got {value!r}")
    return value


def _parse_canonical_int32(token: str, label: str) -> int:
    if not _CANONICAL_POSITIVE_INT_RE.fullmatch(token):
        raise ContentSignatureError(f"non-canonical {label}: {token!r}")
    value = int(token)
    if value > MAX_POSITIVE_INT32:
        raise ContentSignatureError(f"{label} exceeds int32 bound: {value}")
    return value


# --------------------------------------------------------------------------- ids parsing


def is_id_line(line: str) -> bool:
    """True for a line denoting an actual gallery row (not blank, not metadata)."""
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def parse_ids(text: str) -> list[str]:
    """Gallery IDs in file order, with blank lines and metadata removed.

    Mirrors ``GalleryIds.parse`` on the Kotlin side. The two must agree exactly: the row
    count derived here sizes the ``.bin`` byte-count assertion, and the row count derived
    there sizes the runtime fp16 gallery.
    """
    return [line.strip() for line in text.splitlines() if is_id_line(line)]


def split_signature(raw: bytes) -> tuple[bytes, str | None]:
    """Split ids-file bytes into (body, signature_line).

    ``body`` is everything up to and including the newline that precedes the signature
    line, and is exactly what gets hashed. Only the final line is considered, so a
    signature placed anywhere else is not a signature -- position is part of the contract,
    both to keep the hashed input canonical and to guarantee gallery row positions never
    shift.
    """
    if not raw.endswith(b"\n"):
        raise ContentSignatureError("gallery ids must end with a newline")
    without_final_newline = raw[:-1]
    last_line_start = without_final_newline.rfind(b"\n") + 1
    try:
        last_line = without_final_newline[last_line_start:].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContentSignatureError("gallery ids are not valid UTF-8") from exc

    if last_line.strip().startswith(SIGNATURE_PREFIX):
        body = raw[:last_line_start]
        assert_no_signature_in_body(body)
        return body, last_line.strip()
    assert_no_signature_in_body(raw)
    return raw, None


def assert_no_signature_in_body(body: bytes) -> None:
    """A signed release carries exactly one signature line, and it is the last one."""
    for number, line in enumerate(body.split(b"\n"), start=1):
        if line.strip().startswith(SIGNATURE_PREFIX.encode("ascii")):
            raise ContentSignatureError(
                f"gallery ids carry a second signature marker at line {number}"
            )


# ------------------------------------------------------------------------------ hashing


def sha256_file(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.digest()


def ids_body_bytes(path: Path) -> bytes:
    """The gallery rows of an ids file, without any trailing signature line."""
    body, _ = split_signature(Path(path).read_bytes())
    return body


def sha256_ids_body_hex(path: Path) -> str:
    """Hex digest of the ids **body** -- the value recorded and compared everywhere."""
    return hashlib.sha256(ids_body_bytes(path)).hexdigest()


def _validate_digests(db_digest: bytes, bin_digest: bytes, ids_digest: bytes) -> None:
    for name, digest in (("cards.db", db_digest), ("index bin", bin_digest), ("ids", ids_digest)):
        if len(digest) != 32:
            raise ContentSignatureError(f"{name} digest must be 32 bytes, got {len(digest)}")


def build_message_v2(
    pack_id: str,
    pack_version: int,
    format_gen: int,
    db_digest: bytes,
    bin_digest: bytes,
    ids_digest: bytes,
) -> bytes:
    """Exact byte string signed and verified for ``miror.content.v2``.

    Must match ``ContentSignature.kt`` on Android and iOS byte-for-byte:
      DOMAIN_V2 ("miror.content.v2\\x00", 17B)
      || uint8(len(pack_id)) || pack_id_ascii
      || uint32_be(pack_version)
      || uint32_be(format_gen)
      || db_sha256 (32B) || bin_sha256 (32B) || ids_body_sha256 (32B)
    """
    canonical_pack = validate_pack_id(pack_id)
    version = _validate_positive_int32(pack_version, "pack version")
    fmt_gen = _validate_positive_int32(format_gen, "format generation")
    _validate_digests(db_digest, bin_digest, ids_digest)
    pack_bytes = canonical_pack.encode("ascii")
    return (
        DOMAIN_V2
        + struct.pack(">B", len(pack_bytes))
        + pack_bytes
        + struct.pack(">II", version, fmt_gen)
        + db_digest
        + bin_digest
        + ids_digest
    )


def build_message_legacy_v1(
    version: int,
    db_digest: bytes,
    bin_digest: bytes,
    ids_digest: bytes,
) -> bytes:
    """Legacy ``miror.content.v1`` message strictly for local-only 0.17 baseline checks."""
    checked_version = _validate_positive_int32(version, "content version")
    _validate_digests(db_digest, bin_digest, ids_digest)
    return DOMAIN_V1 + struct.pack(">I", checked_version) + db_digest + bin_digest + ids_digest


def build_message(
    version: int,
    db_digest: bytes,
    bin_digest: bytes,
    ids_digest: bytes,
    *,
    pack_id: str = DEFAULT_PACK_ID,
    format_gen: int = CURRENT_FORMAT_GEN,
) -> bytes:
    return build_message_v2(pack_id, version, format_gen, db_digest, bin_digest, ids_digest)


def release_message(
    release_dir: Path,
    version: int,
    *,
    pack_id: str = DEFAULT_PACK_ID,
    format_gen: int = CURRENT_FORMAT_GEN,
) -> bytes:
    """Builds the signed v2 message for a release directory, ignoring any existing signature."""
    directory = Path(release_dir)
    for name in RELEASE_FILES:
        if not (directory / name).is_file():
            raise ContentSignatureError(f"release is missing {name}")
    body, _ = split_signature((directory / INDEX_IDS).read_bytes())
    return build_message_v2(
        pack_id,
        version,
        format_gen,
        sha256_file(directory / CARDS_DB),
        sha256_file(directory / INDEX_BIN),
        hashlib.sha256(body).digest(),
    )


# ------------------------------------------------------------------------------- keys


def load_private_key(pem: bytes | str) -> ec.EllipticCurvePrivateKey:
    data = pem.encode("utf-8") if isinstance(pem, str) else pem
    key = serialization.load_pem_private_key(data, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ContentSignatureError("signing key is not an elliptic-curve private key")
    if not isinstance(key.curve, ec.SECP256R1):
        raise ContentSignatureError(f"signing key must be P-256, got {key.curve.name}")
    return key


def load_public_key(pem: bytes | str) -> ec.EllipticCurvePublicKey:
    data = pem.encode("utf-8") if isinstance(pem, str) else pem
    key = serialization.load_pem_public_key(data)
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise ContentSignatureError("verification key is not an elliptic-curve public key")
    return key


def public_key_der_base64(key: ec.EllipticCurvePublicKey) -> str:
    """X.509 SubjectPublicKeyInfo, base64. This is the form the app embeds."""
    return base64.b64encode(
        key.public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    ).decode("ascii")


def generate_keypair() -> tuple[str, str]:
    """Returns (private_pem, public_pem). Used once; the private key is never regenerated."""
    private = ec.generate_private_key(ec.SECP256R1())
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return private_pem, public_pem


# -------------------------------------------------------------------- sign and verify


def format_signature_line_v2(
    key_id: str,
    pack_id: str,
    pack_version: int,
    format_gen: int,
    signature: bytes,
) -> str:
    if not key_id or any(character.isspace() for character in key_id):
        raise ContentSignatureError("key id must be non-empty and contain no whitespace")
    canonical_pack = validate_pack_id(pack_id)
    checked_version = _validate_positive_int32(pack_version, "pack version")
    checked_format = _validate_positive_int32(format_gen, "format generation")
    encoded = base64.b64encode(signature).decode("ascii")
    return f"#{SIGNATURE_TAG_V2} {key_id} {canonical_pack} {checked_version} {checked_format} {encoded}"


def format_signature_line(
    key_id: str,
    signature: bytes,
    *,
    pack_id: str = DEFAULT_PACK_ID,
    pack_version: int = 1,
    format_gen: int = CURRENT_FORMAT_GEN,
) -> str:
    return format_signature_line_v2(key_id, pack_id, pack_version, format_gen, signature)


def parse_signature_line_v2(line: str) -> ParsedSignatureV2:
    parts = line.strip().split()
    if len(parts) != 6:
        raise ContentSignatureError(f"malformed v2 signature line: {line!r}")
    tag, key_id, raw_pack_id, raw_version, raw_format_gen, encoded = parts
    if tag != f"#{SIGNATURE_TAG_V2}":
        raise ContentSignatureError(f"unsupported signature tag: {tag}")
    if not key_id:
        raise ContentSignatureError("signature key id is empty")
    pack_id = validate_pack_id(raw_pack_id)
    pack_version = _parse_canonical_int32(raw_version, "pack version")
    format_gen = _parse_canonical_int32(raw_format_gen, "format generation")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ContentSignatureError("signature is not valid base64") from exc
    if not signature:
        raise ContentSignatureError("decoded signature is empty")
    return ParsedSignatureV2(
        key_id=key_id,
        pack_id=pack_id,
        pack_version=pack_version,
        format_gen=format_gen,
        signature=signature,
    )


def _parse_signature_line_legacy_v1(line: str) -> tuple[str, bytes]:
    parts = line.strip().split()
    if len(parts) != 3:
        raise ContentSignatureError(f"malformed v1 signature line: {line!r}")
    tag, key_id, encoded = parts
    if tag != f"#{SIGNATURE_TAG_V1}":
        raise ContentSignatureError(f"unsupported legacy v1 signature tag: {tag}")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ContentSignatureError("signature is not valid base64") from exc
    if not signature:
        raise ContentSignatureError("decoded signature is empty")
    return key_id, signature


def sign_release(
    release_dir: Path,
    version: int,
    private_pem: bytes | str,
    key_id: str,
    *,
    pack_id: str = DEFAULT_PACK_ID,
    format_gen: int = CURRENT_FORMAT_GEN,
) -> str:
    """Signs a pack release in place with ``#miror-sig-v2``.

    Re-signing an already-signed release replaces the existing line rather than stacking
    a second one, so this is safe to re-run.
    """
    directory = Path(release_dir)
    for name in RELEASE_FILES:
        if not (directory / name).is_file():
            raise ContentSignatureError(f"release is missing {name}")
    ids_path = directory / INDEX_IDS
    body, _ = split_signature(ids_path.read_bytes())

    message = build_message_v2(
        pack_id,
        version,
        format_gen,
        sha256_file(directory / CARDS_DB),
        sha256_file(directory / INDEX_BIN),
        hashlib.sha256(body).digest(),
    )
    signature = load_private_key(private_pem).sign(
        message,
        ec.ECDSA(hashes.SHA256(), deterministic_signing=True),
    )
    line = format_signature_line_v2(key_id, pack_id, version, format_gen, signature)

    # Written body-first so a crash mid-write cannot leave a file whose signature does
    # not describe the bytes above it.
    ids_path.write_bytes(body + line.encode("ascii") + b"\n")
    return line


def verify_release(
    release_dir: Path,
    version: int,
    public_keys: dict[str, str],
    *,
    pack_id: str = DEFAULT_PACK_ID,
    format_gen: int = CURRENT_FORMAT_GEN,
) -> str:
    """Verifies a ``#miror-sig-v2`` signed pack release. Returns the key id used, or raises."""
    expected_pack = validate_pack_id(pack_id)
    expected_version = _validate_positive_int32(version, "pack version")
    expected_format = _validate_positive_int32(format_gen, "format generation")

    directory = Path(release_dir)
    for name in RELEASE_FILES:
        if not (directory / name).is_file():
            raise ContentSignatureError(f"release is missing {name}")

    body, signature_line = split_signature((directory / INDEX_IDS).read_bytes())
    if signature_line is None:
        raise ContentSignatureError("release carries no signature line")

    parsed = parse_signature_line_v2(signature_line)
    if parsed.pack_id != expected_pack:
        raise ContentSignatureError(
            f"signature pack_id mismatch: signed for {parsed.pack_id!r}, expected {expected_pack!r}"
        )
    if parsed.pack_version != expected_version:
        raise ContentSignatureError(
            f"signature pack_version mismatch: signed for v{parsed.pack_version}, expected v{expected_version}"
        )
    if parsed.format_gen != expected_format:
        raise ContentSignatureError(
            f"signature format_gen mismatch: signed for gen {parsed.format_gen}, expected gen {expected_format}"
        )

    pem = public_keys.get(parsed.key_id)
    if pem is None:
        raise ContentSignatureError(f"signature uses unknown key id {parsed.key_id!r}")

    message = build_message_v2(
        expected_pack,
        expected_version,
        expected_format,
        sha256_file(directory / CARDS_DB),
        sha256_file(directory / INDEX_BIN),
        hashlib.sha256(body).digest(),
    )
    try:
        load_public_key(pem).verify(parsed.signature, message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ContentSignatureError(
            f"signature does not match these files for {expected_pack} v{expected_version} gen={expected_format}"
        ) from exc
    return parsed.key_id


def verify_legacy_v1_local_only(
    release_dir: Path,
    version: int,
    public_keys: dict[str, str],
) -> str:
    """Strictly local-only ``#miror-sig-v1`` check for on-disk 0.17 baseline/adoption.

    Must NEVER be used to accept content received over network OTA or Miror Link relay.
    """
    expected_version = _validate_positive_int32(version, "content version")
    directory = Path(release_dir)
    for name in RELEASE_FILES:
        if not (directory / name).is_file():
            raise ContentSignatureError(f"release is missing {name}")

    body, signature_line = split_signature((directory / INDEX_IDS).read_bytes())
    if signature_line is None:
        raise ContentSignatureError("release carries no signature line")

    key_id, signature = _parse_signature_line_legacy_v1(signature_line)
    pem = public_keys.get(key_id)
    if pem is None:
        raise ContentSignatureError(f"signature uses unknown key id {key_id!r}")

    message = build_message_legacy_v1(
        expected_version,
        sha256_file(directory / CARDS_DB),
        sha256_file(directory / INDEX_BIN),
        hashlib.sha256(body).digest(),
    )
    try:
        load_public_key(pem).verify(signature, message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ContentSignatureError(
            "legacy v1 signature does not match these files at this version"
        ) from exc
    return key_id
