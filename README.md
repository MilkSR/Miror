<img align="right" width="140" height="140" src="images/app-icon-2026-06-24-masked.png" />

<img src="images/title.svg" width="420" height="50" alt="Miror TCG Scanner" />

**[miror.dog](https://miror.dog/)** · **[Android Beta (Tester Group)](https://groups.google.com/g/mirortcg)** · **[Google Play](https://play.google.com/store/apps/details?id=miror.tcg)** · **[iOS Beta (TestFlight)](https://testflight.apple.com/join/bGuqb5rJ)** · **[Discord](https://discord.com/invite/qJRqXfSZ3n)** · **[Privacy Policy](https://miror.dog/privacy/)**

Miror is a card scanner and collection manager for Pokemon TCG collectors. Point
the camera at a card, let Miror identify it, save the scan, track the copy you
actually own, and keep the collection useful after the card is off the table.

Miror is designed to remain useful without requiring an account or a constant
connection. Card recognition runs on-device, collection data belongs to the user,
and local sharing should feel as natural as showing someone the cards in your
binder.

## What Miror does

- identifies Pokemon cards through the device camera;
- tracks physical copies, printing types, condition, grading, notes, tags, and
  local scan images;
- keeps the collection and card catalog useful offline;
- supports collection backup, restore, and compact Miror Sigil sharing;
- supports direct nearby collection browsing through Miror Link.

Miror runs on both Android (Google Play Beta) and iOS (iPhone and iPad via
TestFlight), sharing core application logic through Kotlin Multiplatform with
Miror Link enabled across both platforms (including cross-platform Android and
iPhone sessions).

## Source availability

Miror is being made source available in stages. In addition to **Miror Link**
(and the narrow collection manifest and signed-content boundaries needed for its
peer-facing behavior), this repository publishes the `miror.dog/s` web collection
viewer, content-pack signing/verification tooling, and the automated content and
daily price publication pipelines.

The Link snapshot reflects the `0.17.x` single-pack (`content-vN`, `#miror-sig-v1`)
Miror Link release line; `1.0` extends Link content relay to per-game
`#miror-sig-v2` packs (`<game>-v<N>`, up to 384/512 MiB) while preserving nearby
collection-browsing compatibility with `0.17.x` devices. The core mobile
application (including the camera scanner, general collection-management code,
and most application screens) remains private.

## Miror Link

Miror Link lets two people nearby connect directly and browse read-only views of
each other's card collections without copying a share code or sending the
collection through a Miror server.

When a nearby match is clear, Miror connects automatically. If several plausible
people are nearby, it asks the user to choose. Optional local card photos are
requested as cards are viewed, and either side can turn photo sharing off.

Link can also offer a newer signed Miror content release to the other device. The
receiving user must approve the transfer, and the package must pass Miror's normal
signature and content checks before anything can be installed.

[Read more about Miror Link](docs/miror-link/README.md)

## Content releases

Miror content packages are published separately from application releases. Their
catalog, embedding gallery, ID manifest, and version are covered by one official
signature. The public verification keys and verification format used by Miror
Link are included in this repository.

## License

Miror uses the PolyForm Perimeter 1.0.1 license. It permits inspecting, using,
modifying, and redistributing the code for noncompetitive purposes.
The source published here is provided under the terms in [LICENSE](LICENSE).
