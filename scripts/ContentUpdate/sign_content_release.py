#!/usr/bin/env python3
"""
Signs a content pack release directory in place with `#miror-sig-v2`, or verifies it.

`update_content.py` calls the shared v2 signer automatically at the end of a release
build. This CLI signs or verifies standalone per-game pack directories (`pokemon`,
`mtg`, future regional packs like `pokemon-jp`):

    python sign_content_release.py <release-dir> --pack-id pokemon --version 15
    python sign_content_release.py <release-dir> --pack-id mtg --version 1
    python sign_content_release.py <release-dir> --pack-id mtg --version 1 --verify-only

Re-running is safe: an existing signature line is replaced rather than stacked, so the
hashed body never accumulates old signatures.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from content_keys import public_keys, signing_key  # noqa: E402
from content_signature import (  # noqa: E402
    CURRENT_FORMAT_GEN,
    DEFAULT_PACK_ID,
    INDEX_IDS,
    ContentSignatureError,
    parse_ids,
    sign_release,
    split_signature,
    validate_pack_id,
    verify_release,
)


def _report_rows(release_dir: Path) -> int:
    """Row count after stripping the signature -- the number every consumer must agree on."""
    body, _ = split_signature((release_dir / INDEX_IDS).read_bytes())
    return len(parse_ids(body.decode("utf-8")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign or verify a Miror v2 content pack release.")
    parser.add_argument("release_dir", type=Path, help="directory holding the three release files")
    parser.add_argument(
        "--pack-id",
        default=DEFAULT_PACK_ID,
        help="canonical pack identifier (e.g. pokemon, mtg, pokemon-jp)",
    )
    parser.add_argument(
        "--version",
        type=int,
        required=True,
        help="per-pack monotonic version (e.g. 15 for pokemon-v15, 1 for mtg-v1)",
    )
    parser.add_argument(
        "--format-gen",
        type=int,
        default=CURRENT_FORMAT_GEN,
        help="pack format generation (1 = Miror 1.0 read-only pack format)",
    )
    parser.add_argument("--verify-only", action="store_true", help="check an existing v2 signature and exit")
    args = parser.parse_args(argv)

    release_dir: Path = args.release_dir
    if not release_dir.is_dir():
        print(f"error: not a directory: {release_dir}", file=sys.stderr)
        return 2

    try:
        pack_id = validate_pack_id(args.pack_id)
        if not args.verify_only:
            key_id, private_pem = signing_key()
            line = sign_release(
                release_dir,
                args.version,
                private_pem,
                key_id,
                pack_id=pack_id,
                format_gen=args.format_gen,
            )
            print(f"signed {release_dir} as {pack_id}-v{args.version} (gen {args.format_gen}) with key {key_id}")
            print(f"  {line}")

        used = verify_release(
            release_dir,
            args.version,
            public_keys(),
            pack_id=pack_id,
            format_gen=args.format_gen,
        )
        rows = _report_rows(release_dir)
        print(f"verified {release_dir} as {pack_id}-v{args.version} (gen {args.format_gen}) with key {used}")
        print(f"  gallery rows after stripping the signature: {rows}")
        return 0
    except ContentSignatureError as failure:
        print(f"error: {failure}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
