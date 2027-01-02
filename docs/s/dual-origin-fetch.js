/**
 * Dual-origin Cloudflare R2 -> GitHub fallback helper for `miror.dog/s/viewer.js` (#30).
 *
 * Staged inside `MilkSR/MirorTCGScanner` (`scripts/ContentUpdate/miror_web_mirror/docs/s/dual-origin-fetch.js`)
 * to respect workspace isolation. Load before `viewer.js` using the accompanying viewer.patch.
 *
 * Design:
 *  - Tries Cloudflare R2 (`https://cdn.miror.dog/...`) first: `$0` egress, strong `ETag`,
 *    `Access-Control-Allow-Origin: *`, and 60-second edge revalidation without GitHub Raw's
 *    fixed 5-minute Fastly cache or 403 OPTIONS preflight block.
 *  - Automatically fails over to GitHub (`raw.githubusercontent.com/MilkSR/Miror/web-prices/...`
 *    or local Pages `./prices.json` / `./catalog.json`) on network error, timeout, HTTP 4xx/5xx,
 *    or validator rejection.
 *  - Two daily price feeds are published by the same run (#11):
 *      * `prices.json`    -- frozen schema 1 Pokemon feed. `buildPriceUrls()` keeps serving it to the
 *                            current Pokemon-only viewer, whose `validPriceSnapshot` (like 0.17.x apps)
 *                            rejects Magic finishes and inline `d7` keys.
 *      * `prices-v2.json` -- 1.0 multi-game feed (schema 2: Pokemon + Magic, per-card `d7`,
 *                            `sources`, `games`, `d7Window`, `fx`). Use `buildPricesV2Urls()` +
 *                            `validPricesV2Envelope()` for multi-game consumers (e.g. #19 binder viewer).
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory()
  } else {
    root.MirorDualOrigin = factory()
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict'

  const DEFAULT_ORIGINS = Object.freeze({
    r2BaseUrl: 'https://cdn.miror.dog',
    githubWebPricesBaseUrl: 'https://raw.githubusercontent.com/MilkSR/Miror/web-prices',
    githubMainBaseUrl: 'https://raw.githubusercontent.com/MilkSR/Miror/main',
    githubPagesBaseUrl: 'https://miror.dog/s',
  })

  function buildPriceUrls(origins = DEFAULT_ORIGINS) {
    const r2 = (origins.r2BaseUrl || DEFAULT_ORIGINS.r2BaseUrl).replace(/\/+$/, '')
    const gh = (origins.githubWebPricesBaseUrl || DEFAULT_ORIGINS.githubWebPricesBaseUrl).replace(/\/+$/, '')
    const pages = (origins.githubPagesBaseUrl || DEFAULT_ORIGINS.githubPagesBaseUrl).replace(/\/+$/, '')
    return [
      `${r2}/prices/prices.json`,
      `${gh}/prices.json`,
      `${pages}/prices.json`,
    ]
  }

  function buildPricesV2Urls(origins = DEFAULT_ORIGINS) {
    const r2 = (origins.r2BaseUrl || DEFAULT_ORIGINS.r2BaseUrl).replace(/\/+$/, '')
    const gh = (origins.githubWebPricesBaseUrl || DEFAULT_ORIGINS.githubWebPricesBaseUrl).replace(/\/+$/, '')
    return [
      `${r2}/prices/prices-v2.json`,
      `${gh}/prices-v2.json`,
    ]
  }

  function buildPricesManifestUrls(origins = DEFAULT_ORIGINS) {
    const r2 = (origins.r2BaseUrl || DEFAULT_ORIGINS.r2BaseUrl).replace(/\/+$/, '')
    const gh = (origins.githubWebPricesBaseUrl || DEFAULT_ORIGINS.githubWebPricesBaseUrl).replace(/\/+$/, '')
    return [
      `${r2}/prices/manifest.json`,
      `${gh}/prices/manifest.json`,
    ]
  }

  function buildPricesFxUrls(origins = DEFAULT_ORIGINS) {
    const r2 = (origins.r2BaseUrl || DEFAULT_ORIGINS.r2BaseUrl).replace(/\/+$/, '')
    const gh = (origins.githubWebPricesBaseUrl || DEFAULT_ORIGINS.githubWebPricesBaseUrl).replace(/\/+$/, '')
    return [
      `${r2}/prices/fx.json`,
      `${gh}/prices/fx.json`,
    ]
  }

  function buildPerGamePriceUrls(game, origins = DEFAULT_ORIGINS) {
    if (typeof game !== 'string' || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(game)) {
      throw new Error(`Invalid game pack id: ${game}`)
    }
    const r2 = (origins.r2BaseUrl || DEFAULT_ORIGINS.r2BaseUrl).replace(/\/+$/, '')
    const gh = (origins.githubWebPricesBaseUrl || DEFAULT_ORIGINS.githubWebPricesBaseUrl).replace(/\/+$/, '')
    return [
      `${r2}/prices/${game}/prices-v1.json`,
      `${gh}/prices/${game}/prices-v1.json`,
    ]
  }

  const DAY_RE = /^\d{4}-\d{2}-\d{2}$/

  function validDay(day) {
    if (typeof day !== 'string' || !DAY_RE.test(day)) return false
    const date = new Date(day + 'T00:00:00Z')
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === day
  }

  /** Cheap envelope check for prices/<game>/prices-v1.json (Contract 2, schemaVersion = 3). */
  function validPerGamePricesEnvelope(value, expectedGame) {
    if (!value || Array.isArray(value) || typeof value !== 'object' || value.schemaVersion !== 3) return false
    if (expectedGame && value.game !== expectedGame) return false
    if (typeof value.game !== 'string' || !value.game) return false
    const updated = value.updated
    if (!updated || Array.isArray(updated) || !validDay(updated.USD) || !validDay(updated.EUR)) return false
    if (!value.sources || Array.isArray(value.sources) || typeof value.sources !== 'object') return false
    return Boolean(value.cards && !Array.isArray(value.cards) && typeof value.cards === 'object' && Object.keys(value.cards).length)
  }

  /** Cheap envelope check for prices-v2.json (row-level validation stays with the consumer). */
  function validPricesV2Envelope(value) {
    if (!value || Array.isArray(value) || typeof value !== 'object' || value.schemaVersion !== 2) return false
    const updated = value.updated
    if (!updated || Array.isArray(updated) || !validDay(updated.USD) || !validDay(updated.EUR)) return false
    if (!value.sources || Array.isArray(value.sources) || typeof value.sources !== 'object') return false
    if (!value.games || Array.isArray(value.games) || typeof value.games !== 'object' || !Object.keys(value.games).length) return false
    return Boolean(value.cards && !Array.isArray(value.cards) && typeof value.cards === 'object' && Object.keys(value.cards).length)
  }

  /** Extracts `sources` from the first <= 1 KiB of prices-v2.json (same slice the 5-minute watcher reads). */
  function parsePriceSources(prefixText) {
    const match = /"sources"\s*:\s*(\{[^{}]*\})/.exec(String(prefixText || ''))
    if (!match) return null
    try {
      const parsed = JSON.parse(match[1])
      return parsed && typeof parsed === 'object' ? parsed : null
    } catch (_) {
      return null
    }
  }

  function buildPacksManifestUrls(origins = DEFAULT_ORIGINS) {
    const r2 = (origins.r2BaseUrl || DEFAULT_ORIGINS.r2BaseUrl).replace(/\/+$/, '')
    const gh = (origins.githubWebPricesBaseUrl || DEFAULT_ORIGINS.githubWebPricesBaseUrl).replace(/\/+$/, '')
    return [
      `${r2}/packs/packs-manifest.json`,
      `${gh}/packs-manifest.json`,
    ]
  }

  function buildCatalogUrls(origins = DEFAULT_ORIGINS, localCatalogUrl = './catalog.json') {
    const ghMain = (origins.githubMainBaseUrl || DEFAULT_ORIGINS.githubMainBaseUrl).replace(/\/+$/, '')
    return [
      localCatalogUrl,
      `${ghMain}/docs/s/catalog.json`,
    ]
  }

  function isTransientStatus(status) {
    return status === 408 || status === 429 || (status >= 500 && status <= 599)
  }

  /**
   * Fetches JSON from an ordered list of candidate URLs (R2 primary -> GitHub fallback),
   * validating the parsed payload before accepting it so a corrupt/HTML error body on one
   * origin transparently falls through to the surviving origin.
   */
  async function fetchJsonWithFallback(urls, options = {}) {
    const fetchImpl = options.fetchImpl || (typeof fetch === 'function' ? fetch : null)
    if (!fetchImpl) throw new Error('fetch API unavailable')
    const validate = options.validate || (value => value != null && typeof value === 'object')
    const attemptsPerOrigin = Math.max(1, options.attemptsPerOrigin || 1)
    const timeoutMs = Math.max(500, options.timeoutMs || 12000)
    const cacheMode = options.cache || 'no-cache'
    const onOriginLoaded = options.onOriginLoaded || null

    let lastError = null
    for (const url of urls) {
      if (!url) continue
      for (let attempt = 0; attempt < attemptsPerOrigin; attempt++) {
        const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
        const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null
        try {
          const init = {
            cache: cacheMode,
            credentials: options.credentials || 'same-origin',
          }
          if (controller) init.signal = controller.signal
          const response = await fetchImpl(url, init)
          if (!response || !response.ok) {
            const status = response ? response.status : 0
            lastError = new Error(`HTTP ${status} from ${url}`)
            if (isTransientStatus(status) && attempt + 1 < attemptsPerOrigin) continue
            break
          }
          const clone = onOriginLoaded && typeof response.clone === 'function' ? response.clone() : null
          const parsed = await response.json()
          if (!validate(parsed)) {
            lastError = new Error(`Validation rejected payload from ${url}`)
            break
          }
          if (onOriginLoaded) {
            try { onOriginLoaded(url, clone) } catch (_) { /* ignore cache callback failure */ }
          }
          return { data: parsed, originUrl: url }
        } catch (err) {
          lastError = err
          if (err && err.name === 'SyntaxError') break
        } finally {
          if (timer) clearTimeout(timer)
        }
      }
    }
    if (options.throwOnExhausted) {
      throw lastError || new Error('All delivery origins failed')
    }
    return null
  }

  return Object.freeze({
    DEFAULT_ORIGINS,
    buildPriceUrls,
    buildPricesV2Urls,
    buildPricesManifestUrls,
    buildPricesFxUrls,
    buildPerGamePriceUrls,
    validPricesV2Envelope,
    validPerGamePricesEnvelope,
    parsePriceSources,
    buildPacksManifestUrls,
    buildCatalogUrls,
    fetchJsonWithFallback,
  })
})
