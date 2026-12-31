// Loaded before viewer.js. Only the daily price snapshot supplies live rates.
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory()
  else root.MirorCurrency = factory()
})(globalThis, function () {
  'use strict'
  const seed = Object.freeze({
    USD: 1.0677, EUR: 1, GBP: 0.83538, CAD: 1.5321, AUD: 1.6424, JPY: 173.58,
    CHF: 0.9237, SEK: 11.2335, NOK: 10.6288, DKK: 7.4747, PLN: 4.443, NZD: 1.9853,
    SGD: 1.3892, HKD: 8.3699, MXN: 21.3089, BRL: 6.0621, CNY: 7.1355, KRW: 1430.08
  })
  const currencies = Object.freeze(Object.keys(seed))
  const validRate = value => Number.isFinite(value) && value >= 0.00001 && value <= 3000
  function validRates(fx) {
    return fx?.base === 'EUR' && /^\d{4}-\d{2}-\d{2}$/.test(fx.updated) &&
      fx.rates?.EUR === 1 && validRate(fx.rates.USD) &&
      currencies.every(iso => !(iso in fx.rates) || validRate(fx.rates[iso]))
  }

  // Keep the viewer's validated Pokémon rows, per-game dates and FX together in Cache Storage.
  // The 0.17 feed stays untouched. A legacy response cannot erase previously accepted rates.
  function viewerSnapshot(data, previous) {
    if (!data) return null
    const prior = previous?.fx
    const fx = validRates(data.fx) && (!validRates(prior) || data.fx.updated >= prior.updated) ? data.fx : prior
    if (data.schemaVersion === 1) return {...data, fx}
    const single = data.schemaVersion === 3 && data.game === 'pokemon'
    const game = single ? {updated: data.updated, cards: data.coverage?.cards}
      : data.schemaVersion === 2 && data.games?.pokemon
    const contentVersion = single ? data.packVersion : data.contentVersion
    if (!game?.updated || !data.cards || Array.isArray(data.cards)) return null
    if (single && (!Number.isSafeInteger(contentVersion) || contentVersion < 1 || !(game.cards > 0))) return null
    const cards = Object.create(null)
    for (const [id, row] of Object.entries(data.cards)) {
      if (single && id.includes(':')) return null
      if (id.includes(':')) continue
      if (!row || typeof row !== 'object' || Array.isArray(row)) return null
      const {d7, ...prices} = row
      cards[id] = prices
    }
    if (Object.keys(cards).length !== game.cards) return null
    return {schemaVersion: 1, contentVersion, sources: data.sources,
      updated: game.updated, cards, fx}
  }

  const formatters = new Map()
  function format(value, market, display, fx) {
    const iso = currencies.includes(display) ? display : market
    const rates = validRates(fx) && fx.rates[iso] && fx.rates[market] ? fx.rates : seed
    if (!formatters.has(iso)) formatters.set(iso, new Intl.NumberFormat('en-US', {style:'currency', currency:iso}))
    const formatter = formatters.get(iso)
    const scale = 10 ** formatter.resolvedOptions().maximumFractionDigits
    // Quotes and totals are native USD/EUR cents. Round once in the target minor unit.
    const numerator = BigInt(Math.round(value * 100)) * BigInt(Math.round(rates[iso] * 100000)) * BigInt(scale)
    const denominator = BigInt(Math.round(rates[market] * 100000)) * 100n
    const minor = (numerator + denominator / 2n) / denominator
    return formatter.format(Number(minor) / scale)
  }
  return Object.freeze({currencies, format, viewerSnapshot})
})
