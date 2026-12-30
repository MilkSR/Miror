"""
Loads the content-signing keys from their private or public key documents.

The private repository carries ``CONTENT_SIGNING_KEYS.md`` for release production and
``CONTENT_SIGNING_PUBLIC_KEYS.md`` for verification. The source-available mirror carries
only the public document. Parsing PEM out of markdown is unusual but robust in practice:
PEM has unambiguous delimiters, so the surrounding prose cannot be mistaken for key
material.

The alternative -- a separate `.pem` alongside a doc that describes it -- gives two
artefacts that can drift apart, and the one most likely to be pruned in a cleanup is the
one that actually matters.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from content_signature import ContentSignatureError

ENV_PRIVATE_KEY_PEM = "MIROR_SIGNING_PRIVATE_KEY_PEM"
ENV_KEY_ID = "MIROR_SIGNING_KEY_ID"

KEYS_DOC = Path(__file__).resolve().parent / "CONTENT_SIGNING_KEYS.md"
PUBLIC_KEYS_DOC = Path(__file__).resolve().parent / "CONTENT_SIGNING_PUBLIC_KEYS.md"

_KEY_ID = re.compile(r"`([0-9a-f]{6,})`")
_PEM = re.compile(
    r"-----BEGIN (?P<kind>[A-Z ]+?) KEY-----.*?-----END (?P=kind) KEY-----",
    re.DOTALL,
)


def _document(path: Path | None = None) -> str:
    doc = path or KEYS_DOC
    if not doc.is_file():
        raise ContentSignatureError(f"signing key document not found: {doc}")
    return doc.read_text(encoding="utf-8")


def _env_key_id() -> str | None:
    value = os.environ.get(ENV_KEY_ID, "").strip()
    return value or None


def _env_private_pem() -> str | None:
    value = os.environ.get(ENV_PRIVATE_KEY_PEM, "").strip()
    if not value:
        return None
    if "\\n" in value and "\n" not in value:
        value = value.replace("\\n", "\n").strip()
    return value


def _validate_env_key_id(key_id: str) -> str:
    accepted = public_keys()
    if key_id not in accepted:
        raise ContentSignatureError(
            f"{ENV_KEY_ID}={key_id!r} is not listed in accepted public keys "
            f"{sorted(accepted)}"
        )
    return key_id


def primary_key_id(path: Path | None = None) -> str:
    """The key id currently used for signing, from env vars or the status table."""
    if path is None:
        env_id = _env_key_id()
        if env_id is not None:
            return _validate_env_key_id(env_id)
    for line in _document(path).splitlines():
        if "in use" in line:
            found = _KEY_ID.findall(line)
            if found:
                return found[0]
    raise ContentSignatureError("no key marked 'in use' in the signing key document")


def _blocks(text: str) -> list[tuple[int, str, str]]:
    """(position, kind, pem) for every PEM block, in document order."""
    return [(match.start(), match.group("kind"), match.group(0)) for match in _PEM.finditer(text)]


def _key_id_positions(text: str) -> list[tuple[int, str]]:
    """(position, key id) for every key id mentioned in a heading, in document order."""
    positions: list[tuple[int, str]] = []
    for line_match in re.finditer(r"^###.*$", text, re.M):
        found = _KEY_ID.findall(line_match.group(0))
        if found:
            positions.append((line_match.start(), found[0]))
    return positions


def load_keys(path: Path | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """Returns (private_by_id, public_by_id).

    Each PEM block is attributed to the nearest preceding ``### ... key ID`` heading, so
    adding or reordering key sections needs no change here.
    """
    text = _document(path)
    headings = _key_id_positions(text)
    if not headings:
        raise ContentSignatureError("signing key document declares no key sections")

    private: dict[str, str] = {}
    public: dict[str, str] = {}
    for position, kind, pem in _blocks(text):
        owner = None
        for heading_position, key_id in headings:
            if heading_position < position:
                owner = key_id
            else:
                break
        if owner is None:
            continue
        if kind == "PRIVATE":
            private[owner] = pem
        elif kind == "PUBLIC":
            public[owner] = pem

    if not public:
        raise ContentSignatureError("signing key document contains no public keys")
    return private, public


def public_keys(path: Path | None = None) -> dict[str, str]:
    """Every accepted verification key, by id.

    Verification intentionally defaults to the public-only document. That keeps every
    verifier usable in the source-available mirror without copying the release private
    keys there. An explicit path is still honored for fixtures and migration tooling.
    """
    source = path or PUBLIC_KEYS_DOC
    return load_keys(source)[1]


def signing_key(path: Path | None = None) -> tuple[str, str]:
    """Returns (key_id, private_pem) for the key currently marked in use.

    When ``path`` is omitted, ``MIROR_SIGNING_PRIVATE_KEY_PEM`` and
    ``MIROR_SIGNING_KEY_ID`` take precedence over ``CONTENT_SIGNING_KEYS.md``.
    """
    if path is None:
        env_pem = _env_private_pem()
        env_id = _env_key_id()
        if env_pem is not None or env_id is not None:
            if not env_pem or not env_id:
                raise ContentSignatureError(
                    f"both {ENV_PRIVATE_KEY_PEM} and {ENV_KEY_ID} must be set when using "
                    "environment signing credentials"
                )
            _validate_env_key_id(env_id)
            match = _PEM.search(env_pem)
            if match is None or match.group("kind") != "PRIVATE":
                raise ContentSignatureError(
                    f"{ENV_PRIVATE_KEY_PEM} does not contain a valid PRIVATE KEY PEM block"
                )
            return env_id, match.group(0)
    key_id = primary_key_id(path)
    private, _ = load_keys(path)
    pem = private.get(key_id)
    if pem is None:
        raise ContentSignatureError(f"no private key recorded for in-use key id {key_id!r}")
    return key_id, pem
