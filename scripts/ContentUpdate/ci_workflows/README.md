# Private Builder CI Workflow Templates

These templates are designed for the private `miror-builder-private` repository to automate full-set content pack acquisition, independent verification, and signing without exposing signing keys to unprivileged acquisition steps.

## Workflows

### 1. `auto-content-packs.yml`
Strict 4-job isolation (candidates & verdicts travel through private R2 `s3://<BUILDER_CANDIDATE_BUCKET>/candidates/<run_id>/<game>/`, never public GitHub Actions artifacts):
1. **`acquire-and-stage`** (unprivileged, read-only state token, **no signing key**):
   - Restores, verifies, and extracts private state (`manage_builder_state.py`) for every target game (`pokemon`, `mtg`) plus the TFLite model from `models/v3-e38/`.
   - Runs `detect_upstream_updates.py` under the **Full-Set Readiness Policy** (never churns on partial spoiler trickles).
   - Verifies live `packs-manifest.json` baseline version matches private state and pulls/verifies the `#miror-sig-v2` baseline pack.
   - Pulls ready Pokemon sets via `pull_tcgdex_set.py --aggregate-only --update-set-map` (preserving both `remote_set_id` and `local_set_id`) and ready MTG sets via bulk or live Scryfall with the detector’s full promo selection, date cutoff and image checks.
   - Builds the unsigned stage via `update_content.py --unsigned-stage` / `build_mtg_release.py --unsigned-stage` with `--append-headless` and `--anchor-manifest`.
   - Stages the versioned release, index report and detector review reasons with `ci_candidate.py`. Uploads the deterministic tarball and SHA-256 digest to private R2.
2. **`verify-and-classify`** (independent, **no signing key**):
   - Downloads the candidate bundle from private R2 and verifies SHA-256 matches Job 1.
   - Freshly downloads and `#miror-sig-v2`-verifies the live baseline pack.
   - Runs `verify_content_release.py --verdict-json /tmp/verdict.json` with each detector reason as an AMBER flag. A failed verification stays RED. Uploads the verdict with the candidate digest to private R2.
3. **`sign-and-publish-green`** (`GREEN` only, GitHub Environment `production-content-signing`):
   - Re-verifies the candidate SHA-256 digest.
   - Signs (`sign_content_release.py <dir> --pack-id <game> --version <N> --format-gen 1`), builds manifest, prepares and verifies the next private state against the restored version, and publishes to R2 and GitHub Releases using `publish_r2_and_github.py --retain-existing-manifest`.
   - Advances private builder state with `--expected-version` and `--reuse-anchors-from`, syncs `docs/s/catalog.json` for `pokemon`, and dispatches `sync-web-prices.yml` with `rebuild=true`.
4. **`notify-amber-or-red`** (non-`GREEN` verdicts):
   - Opens a GitHub Issue with `candidate_sha256`, `baseline_version`, `artifact_run_id`, and `verdict.json`.

### 2. `approve-amber-release.yml`
Plan-independent digest-bound `workflow_dispatch` for human-reviewed `AMBER` candidates:
- Enforces `github.actor == 'MilkSR'`.
- Downloads candidate bundle & `verdict.json` from private R2, verifies `candidate_sha256`, artifact-bound `baseline_version == live_latest`, refuses non-`AMBER` verdicts, and requires a fresh `AMBER` verdict for the same candidate. Rebuild older candidates that lack the digest-bound verdict or detector reasons.
- Signs, publishes, advances private builder state (`--reuse-anchors-from`), syncs `docs/s/catalog.json` for `pokemon`, and dispatches `sync-web-prices.yml`.

### 3. `miror_web_mirror/workflows/sync-web-catalog.yml`
Triggers on `pokemon-v*` / `content-v*` releases or `workflow_dispatch`, syncing `docs/s/catalog.json` from live `packs-manifest.json` (`--packs-manifest`) with `content-v*` fallback.

## Action Pinning
All `actions/*` steps are pinned to full 40-character commit SHAs (`checkout@v4.2.2`, `setup-python@v5.6.0`, `upload-artifact@v4.6.2`, `download-artifact@v4.3.0`).

## Required Secrets & Variables
| Name | Scope | Purpose |
|------|-------|---------|
| `BUILDER_STATE_READ_KEY_ID` / `BUILDER_STATE_READ_SECRET` | Repo | Read-only access to both private buckets, including models |
| `BUILDER_CANDIDATE_BUCKET` | Repo var | Private candidate bucket, separate from state and the CDN |
| `BUILDER_CANDIDATE_WRITE_KEY_ID` / `BUILDER_CANDIDATE_WRITE_SECRET` | Repo | Candidate bundle, verdict and review files only |
| `BUILDER_STATE_WRITE_KEY_ID` / `BUILDER_STATE_WRITE_SECRET` | `production-content-signing` Env | Private state and changelogs only |
| `MIROR_PUBLIC_PUBLISH_TOKEN` | `production-content-signing` Env | Contents write on `MilkSR/Miror` for Releases and the `web-prices` branch |
| `MIROR_SIGNING_KEY_ID` | `production-content-signing` Env | Existing signing key identifier |
| `MIROR_SIGNING_PRIVATE_KEY_PEM` | `production-content-signing` Env | ECDSA P-256 content signing key (retained; do not rotate unless explicitly ordered) |
| `R2_PUBLISH_KEY_ID` / `R2_PUBLISH_SECRET` | `production-content-signing` Env | Read/write access to CDN objects only |
| `R2_ENDPOINT_URL` | Repo | Cloudflare R2 S3 endpoint |
| `MIROR_WEB_DISPATCH_TOKEN` | `production-content-signing` Env | Dispatch `sync-web-prices.yml` |
| `BUILDER_STATE_BUCKET` | Repo var | Private state bucket name |
| `LIVE_PACKS_MANIFEST_URL` | Repo var | Public `packs-manifest.json` URL for `baseline_version` check |
| `WEB_PRICES_REPO` | Repo var | Target repo for `sync-web-prices.yml` (default `MilkSR/Miror`) |

Both promotion jobs share one concurrency group. They seed a clean staging directory with the restored `latest.json` and verify the new state before public writes. After publishing, the private state files upload first and `latest.json` advances last, before changelog and catalog follow-ups. These are separate remote writes. If state upload fails after publication, reconcile the private state against the signed public version before starting another build.

The workflow repository token stays with private checkout, builder commits and review issues. Dedicated scoped credentials above take precedence whenever configured; when hosted directly in `MilkSR/Miror` (no `pull_request` / `pull_request_target` triggers), workflows fall back to `R2_ACCESS_KEY_ID`/`R2_SECRET_ACCESS_KEY`, `BUILDER_STATE_BUCKET`, and `MilkSR/Miror`-guarded `GITHUB_TOKEN` (with `actions: write` on promotion jobs to dispatch `sync-web-prices.yml`).
