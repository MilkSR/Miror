(() => {
  'use strict'
  const SAMPLE = 'Miror:ѠⱅͽዬկճᒂღⳛⴇቂⳎΐᛎዑጤᘆᒔⲡᔪⴶⴹቺύᗯᑳቴᐊሗႵⴾᖘጩᎨիΓⲌᑷⰩᐊӿᘾէήᗓⲣᓹᑠⰒцᒶᕮᏈኇᕀᐏᕴώⳗԮሀϨⰜᔆԃ'
  const languages = new Map([
    ['en','English'], ['fr','French'], ['es','Spanish'], ['de','German'],
    ['it','Italian'], ['pt-br','Portuguese (Brazil)']
  ])
  const classic = ('2_A 4_A 15_A1 73_A 8_A 15_A2 15_A3 24_A 20_A 66_A 9_A 86_A 88_A ' +
    '93_A 17_A 15_A4 109_A 145_A 107_A 113_A 114_A 54_A 97_A 76_A 60_A').split(' ')
  const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key) ? object[key] : undefined

  // Match the app's candidate order. Numbers can include extra hyphens.
  function candidateRemoteCardIds(id, map) {
    const dash = id.indexOf('-')
    if (dash === -1) return [id]
    const set = id.slice(0, dash)
    const num = id.slice(dash + 1)
    let group = own(map, set) ?? set.replace(/^me(\d+)(\..+)?$/i,
      (_, n, suffix = '') => 'me' + n.padStart(2, '0') + suffix)
    const digits = num.replace(/\D/g, '')
    const gallery = set.match(/(tg|gg)$/i)
    let number = num
    if (gallery) {
      if (digits && Number(digits) <= 2147483647) {
        number = gallery[1].toLowerCase() + String(Number(digits)).padStart(2, '0')
      }
    } else if (/^cel25c$/i.test(set)) {
      const position = classic.indexOf(num)
      if (position >= 0) {
        group = 'cel25cc'
        number = 'CC' + String(position + 1).padStart(3, '0')
      }
    } else if (/^ex10$/i.test(set) && !digits) {
      group = 'exu'
    } else {
      number = num.replace(/^0+/, '') || '0'
    }
    const numbers = [number]
    if (!number.startsWith('0')) numbers.push('0' + number, '00' + number)
    const prefix = number.match(/^(\D+)(\d+)$/)
    if (prefix && Number(prefix[2]) <= 2147483647) {
      const n = String(Number(prefix[2]))
      numbers.push(prefix[1] + n.padStart(2, '0'), prefix[1] + n)
    }
    const candidates = numbers.map(n => group + '-' + n).concat(id)
    return candidates.filter((v, i) => candidates.findIndex(x => x.toLowerCase() === v.toLowerCase()) === i)
  }

  // Price lookups get one request. Pick the set's printed number format
  // up front instead of probing the other candidates after a 404.
  function priceRemoteId(id, map) {
    const candidates = candidateRemoteCardIds(id, map)
    const [set, number] = id.split('-')
    if (/^swsh\d+tg$/i.test(set)) return id
    if (/^(?:30thc?|me.*|[rz]?sv.*|pgo|swsh(?:9|10|11|12|12pt5))$/i.test(set) && /^\d+$/.test(number)) {
      return candidates.find(v => v.endsWith('-' + number.padStart(3, '0'))) || candidates[0]
    }
    if (/^(?:bwp-BW|ecard[23]-H)\d+$/i.test(id)) {
      const suffix = number.replace(/\d+$/, n => String(Number(n)).padStart(2, '0'))
      return candidates.find(v => v.endsWith('-' + suffix)) || candidates[0]
    }
    return candidates[0].replace(/-gg(\d+)$/, '-GG$1')
  }

  function marketplaceLinks(card) {
    const number = card.number.trim().replace(/^0+/, '') || card.number.trim()
    const words = (...parts) => parts.map(s => s.trim()).filter(Boolean).join(' ')
    const query = (...parts) => encodeURIComponent(words(...parts))
      .replace(/[!'()*]/g, s => '%' + s.charCodeAt(0).toString(16).toUpperCase())
    const search = query(card.name, number)
    const innerUrl = new URL('https://www.tcgplayer.com/search/pokemon/product')
    innerUrl.searchParams.set('productLineName', 'pokemon')
    innerUrl.searchParams.set('q', words(card.name, card.setName))
    innerUrl.searchParams.set('view', 'grid')
    innerUrl.searchParams.set('ProductTypeName', 'Cards')
    const outerUrl = new URL('https://partner.tcgplayer.com/c/6982585/1780961/21018')
    outerUrl.searchParams.set('u', innerUrl.toString())
    return [
      ['PriceCharting', 'https://www.pricecharting.com/search-products?type=prices&q=' +
        query(card.name, number, card.setName) + '&go=Go'],
      ['TCGPlayer', outerUrl.toString()],
      ['Cardmarket', 'https://www.cardmarket.com/en/Pokemon/Products/Search?category=-1&searchString=' +
        search + '&searchMode=v2'],
      ['Sold on eBay', 'https://www.ebay.com/sch/i.html?_nkw=' + search +
        '&_sacat=0&_from=R40&rt=nc&LH_Sold=1&LH_Complete=1&mkcid=1&mkrid=711-53200-19255-0&siteid=0&campid=5339142157&toolid=80004&mkevt=1']
    ]
  }

  function catalogImage(row, index, db) {
    const value = row[index]
    if (typeof value !== 'number') return value
    const [base, width, end] = db.imagePrefixes[value]
    return base + String(row[1]).padStart(width, '0') + end
  }

  const aggregateTypes = {
    n:['normal','normal'], u:['unlimited','normal'], h:['holofoil','holo'],
    l:['unlimited-holofoil','holo'], r:['reverse-holofoil','reverse'],
    f:['1st-edition','normal'], F:['1st-edition-holofoil','holo']
  }

  function catalogProducts(prices, currency) {
    const index = currency === 'USD' ? 0 : 1
    const quote = prices.p?.[index]
    if (Array.isArray(quote)) {
      const [id, ...rows] = quote
      return rows.map(([amount, type, key]) => {
        const tags = ['variant:type:' + aggregateTypes[type][1]]
        if (id) tags.push('variant:product:' + id)
        if (key) tags.push('variant:pricekey:' + aggregateTypes[key][0])
        return {price:amount / 100, tags}
      })
    }
    return prices.d?.[currency]?.map(([cents, ...tags]) => ({price:cents / 100, tags})) || []
  }

  const marketTag = /^variant:(product|pricekey):/
  const firstTag = /^variant:(?:stamp|pricekey):(?:1st-edition|first-edition|firstedition)(?:-?holofoil)?$/
  const setStamp = /^variant:stamp:(?:set-logo|\d+(?:st|nd|rd|th)-(?:anniversary|celebration))$/
  const firstEdition = entry => !!entry.isFirstEdition || !!entry.tags?.some(tag => firstTag.test(tag))
  const hasOtherStamp = entry => entry.tags?.some(tag => tag.startsWith('variant:stamp:') && !firstTag.test(tag))
  function physicalKey(quote) {
    const attributes = quote.tags.filter(tag => !marketTag.test(tag) && !firstTag.test(tag))
    if (firstEdition(quote)) attributes.push('variant:stamp:1st-edition')
    return attributes.sort().join('|')
  }

  // A market ID may cover both Holo and Reverse. A price key may cover
  // several foils. Match within the printing, foil, stamp and other attributes
  // first, using a product ID to distinguish otherwise identical variants.
  function mergeProducts(saved, incoming) {
    if (!saved.length || !incoming.length) return saved.length ? saved : incoming
    const remaining = new Set(incoming)
    const merged = saved.map(old => {
      const key = physicalKey(old)
      const matches = incoming.filter(item => physicalKey(item) === key)
      const product = old.tags.find(tag => tag.startsWith('variant:product:'))
      const exact = matches.find(item => old.tags.every(tag => item.tags.includes(tag)))
      let next = exact || (product && matches.find(item => item.tags.includes(product)))
      // A provider can change or omit an ID. Only an unambiguous physical
      // match can stand in for it.
      if (!next && key && matches.length === 1 && saved.filter(item => physicalKey(item) === key).length === 1) {
        next = matches[0]
      }
      if (!next || !remaining.delete(next)) return old
      return {...next, tags:[...new Set([...next.tags,...old.tags])]}
    })
    return merged.concat([...remaining])
  }

  function marketProducts(prices, currency) {
    if (prices.products) return prices.products[currency]
    const index = currency === 'USD' ? 0 : 1
    const flat = prices.p?.[index]
    let quotes = catalogProducts(prices, currency)
    if (prices.daily && currency === 'USD' && typeof flat === 'number') {
      // Older snapshots may have scalar products. Only same-market fields
      // can supply printing evidence for a scalar.
      const keys = ['n','u','h','l','r'].filter(key => prices[key] === flat)
      quotes = keys.map(key => {
        const [name,type] = aggregateTypes[key]
        return {price:flat / 100, tags:['variant:type:' + type,'variant:pricekey:' + name]}
      })
    }
    return prices.daily ? quotes.map(q => ({...q,daily:true,updated:prices.updated[currency]})) : quotes
  }

  function mergePrices(catalog, fresh) {
    const baseline = {...catalog, products:{}}
    const merged = {...catalog, ...fresh, products:{}, baseline, fresh}
    for (const currency of ['USD','EUR']) {
      const saved = marketProducts(catalog, currency)
      let incoming = marketProducts(fresh, currency)
      // The daily file can compact plain products into aggregate fields.
      // Live aggregates alone do not identify an omitted detailed product.
      if (fresh.daily && currency === 'USD' && !incoming.length &&
          (saved.length || fieldQuote(catalog, 'p', currency))) {
        incoming = ['n','u','h','l','r'].filter(key => fresh[key] > 0).map(key => {
          const [name,type] = aggregateTypes[key]
          return {...fieldQuote(fresh, key, currency),tags:['variant:type:' + type,'variant:pricekey:' + name]}
        })
      }
      baseline.products[currency] = saved
      merged.products[currency] = mergeProducts(saved, incoming)
    }
    return merged
  }

  // Keep the date and source of the field that supplied the price.
  function fieldQuote(prices, key, currency) {
    const provider = prices.fresh || prices
    const amount = key === 'p' ? provider.p?.[currency === 'USD' ? 0 : 1] : provider[key]
    if (amount == null && prices.baseline) return fieldQuote(prices.baseline, key, currency)
    if (typeof amount !== 'number') return null
    return {price:amount / 100, daily:provider.daily, live:!!provider.updated && !provider.daily,
      updated:provider.updated?.[currency]}
  }

  // An aggregate can be a second copy of a special product, e.g. a
  // Poké Ball Reverse sold under the Holofoil price key.
  function fieldCoveredByProduct(products, field) {
    const [key, type] = aggregateTypes[field]
    const first = field === 'f' || field === 'F'
    return products.some(v => v.tags.includes('variant:pricekey:' + key) ||
      (firstEdition(v) === first && v.tags.includes('variant:type:' + type)))
  }

  // A partial API response can omit the other printing that shares this
  // product. The daily market still identifies which row owns the price key.
  function liveFallback(row, currency) {
    const {dailyPrices, livePrices} = row.card
    const quote = priceQuote(row, livePrices, currency)
    if (currency !== 'USD' || !quote?.tags) return quote
    const product = quote.tags.find(t => t.startsWith('variant:product:'))
    const key = quote.tags.find(t => t.startsWith('variant:pricekey:'))
    const printing = aggregateTypes[usdFields.get(key?.split(':')[2])]?.[1]
    if (product && printing && !quote.tags.includes('variant:type:' + printing) &&
        dailyPrices.products.USD.some(v => v.tags.includes(product) && v.tags.includes(key) &&
          v.tags.includes('variant:type:' + printing))) return null
    return quote
  }

  // Standard is the scanner default. Some cards only have a Holo printing,
  // and vintage cards can label the regular printing as Unlimited.
  function ordinaryQuote(entry, prices, currency, products, first, type) {
    const {baseline, fresh} = prices
    const daily = prices.daily || entry.card?.dailyPrices
    if (!daily && !products.length) {
      return (!first && fieldQuote(prices, 'p', currency)) || aggregateEstimate(entry, prices, currency)
    }
    const regular = products.filter(v => firstEdition(v) === first &&
      v.tags.every(t => !t.startsWith('variant:size:') || t === 'variant:size:standard') &&
      v.tags.every(t => !t.startsWith('variant:subtype:') || t === 'variant:subtype:unlimited'))
    // Some sets stamp every card. Never infer promotional stamps or let a
    // set stamp displace an unstamped printing, even when it costs less.
    const unstamped = regular.filter(v => !hasOtherStamp(v))
    const eligible = unstamped.length ? unstamped : regular.filter(v =>
      v.tags.every(t => !t.startsWith('variant:stamp:') || firstTag.test(t) || setStamp.test(t)))
    // A foil can be the card's only finish (e.g. Rainbow). Never let a
    // cheaper chase foil displace a regular printing.
    const plain = eligible.filter(v => !v.tags.some(t => t.startsWith('variant:foil:')))
    const pool = plain.length ? plain : eligible
    // A partial inspector response can omit the catalog's shared product.
    // Keep its estimate until that printing is actually refreshed.
    if (fresh && !fresh.daily && !first && !pool.some(v => v.live && v.tags.includes('variant:type:' + type))) {
      const shared = fieldQuote(baseline, 'p', currency)
      if (shared) return shared
    }
    const standard = type === 'normal'
    const types = standard ? ['normal','holo','reverse'] : [type]
    for (const source of baseline ? [fresh, baseline] : [prices]) {
      const current = v => !baseline || !!(v.daily || v.live) === (source === fresh)
      const candidates = pool.filter(current)
      for (const kind of types) {
        const matches = candidates.filter(v => v.tags.includes('variant:type:' + kind))
        if (matches.length) return matches.reduce((a,b) => a.price <= b.price ? a : b)
        if (currency !== 'USD' || (source.updated && !source.daily && products.length)) continue
        for (const field of first ? 'Ff' : 'unlhr') {
          if (aggregateTypes[field][1] !== kind || !source[field]) continue
          if (!fieldCoveredByProduct(products, field)) return fieldQuote(source, field, currency)
        }
      }
      if (first) continue
      // Preserve shared estimates in sparse catalogs. Once the daily file
      // identifies individual products, an explicit printing needs evidence.
      if (source === baseline ? baseline.products[currency].length : products.length) continue
      if (!standard && daily && products.length) {
        if (currency === 'EUR' && Array.isArray(fresh?.p?.[1])) return fieldQuote(source, 'p', currency)
        continue
      }
      const shared = fieldQuote(source, 'p', currency)
      if (shared) return shared
      if (standard || !daily || currency === 'EUR') {
        const estimate = aggregateEstimate(entry, source, currency)
        if (estimate) return estimate
      }
    }
    return null
  }

  // Product IDs and price keys are market-specific. Prefer the saved physical
  // variant, then use the market tags to distinguish identical printings.
  function priceQuote(entry, prices, currency) {
    const first = firstEdition(entry)
    const products = marketProducts(prices, currency)
    const tags = (entry.tags || []).filter(t => t.startsWith('variant:') && !t.startsWith('variant:language:'))
    const holo = /^holo$/i.test(entry.printingType.trim())
    const reverse = /rev/i.test(entry.printingType)
    const printing = reverse ? 'reverse' : holo ? 'holo' : 'normal'
    if (!tags.length) return ordinaryQuote(entry, prices, currency, products, first, printing)
    const {baseline} = prices
    const stamped = first || hasOtherStamp(entry)
    const constant = stamped ? null : fieldQuote(prices, 'p', currency)
    const market = tags.filter(t => marketTag.test(t))
    const attributes = tags.filter(t => !marketTag.test(t) && !firstTag.test(t))
    const hasType = attributes.some(t => t.startsWith('variant:type:'))
    // Keep the printing constraint even when this side of the snapshot is
    // missing and setPrice is using the catalog. Shared prices have no type.
    const typedDaily = prices.daily || entry.card?.dailyPrices
    if (!hasType && (attributes.length || first || typedDaily)) {
      const type = 'variant:type:' + printing
      // A local ID can select a special product, but can also be shared
      // across printings. Resolve only unambiguous matches in this edition.
      if (typedDaily && market.length && market.length === tags.length) {
        const local = products.filter(v => firstEdition(v) === first && v.tags.includes(type) &&
          market.every(t => v.tags.includes(t)))
        if (local.length === 1) return local[0]
      }
      attributes.push(type)
    }
    // The merged list already includes omitted catalog products. Never widen
    // a saved physical key to a different stamp, size, foil or printing.
    const key = attributes.length ? physicalKey({tags:attributes, isFirstEdition:first}) : ''
    let variants = products.filter(v => key ? physicalKey(v) === key : firstEdition(v) === first)
    if (!variants.length && !first && /^(variant:subtype:unlimited\|)?variant:type:[a-z-]+$/.test(key)) {
      const unlimited = 'variant:subtype:unlimited|'
      const alternate = key.startsWith(unlimited) ? key.slice(unlimited.length) : unlimited + key
      variants = products.filter(v => physicalKey(v) === alternate)
      // Automatic saves can omit a set stamp. Ignore only that mark, and
      // only if this edition has no unstamped printing.
      if (!variants.length && !stamped && products.every(v => firstEdition(v) || hasOtherStamp(v))) {
        variants = products.filter(v => {
          const plain = physicalKey({...v, tags:v.tags.filter(t => !setStamp.test(t))})
          return plain === key || plain === alternate
        })
      }
    }
    if (key && !variants.length) {
      // Legacy catalogs can store a single shared price. Preserve sparse
      // estimates on partial live refreshes for rows without a product ID.
      if (!products.length && !prices.fresh && !prices.daily && constant) return constant
      if (baseline && !prices.fresh.daily && !stamped && !baseline.products[currency].length &&
          !tags.some(t => t.startsWith('variant:product:')) && (constant || currency === 'EUR' || !hasType)) {
        return constant || aggregateEstimate(entry, baseline, currency)
      }
      // Only typed USD fields establish a printing and edition on their own.
      if (currency !== 'USD' || attributes.length !== 1) return null
      for (const provider of typedDaily && !hasType && baseline ? [prices.fresh, baseline] : [prices]) {
        for (const field of first ? 'Ff' : 'lhunr') {
          if (attributes[0] === 'variant:type:' + aggregateTypes[field][1] && provider[field] > 0 &&
              !(prices.updated && !prices.daily && fieldCoveredByProduct(products, field))) {
            return fieldQuote(provider, field, currency)
          }
        }
      }
      return null
    }
    if (!variants.length) {
      if (prices.fresh?.daily && constant && !constant.daily) {
        return aggregateEstimate(entry, prices.fresh, currency) || constant
      }
      return constant ?? aggregateEstimate(entry, prices, currency)
    }
    let candidates = variants.filter(v => market.every(t => v.tags.includes(t)))
    if (!candidates.length && key) candidates = variants
    if (stamped && !candidates.length) return aggregateEstimate(entry, prices, currency)
    if (baseline && !candidates.length) {
      // Live responses may omit any previously selected product or field.
      const saved = constant || (!baseline.products[currency].length && aggregateEstimate(entry, baseline, currency))
      if (saved) return saved
    } else if (baseline) {
      // A cheaper newly supplied foil must not displace an omitted ordinary printing.
      const original = priceQuote(entry, baseline, currency)
      if (candidates.includes(original)) return original
    }
    const pool = candidates.length ? candidates : variants
    return pool.reduce((best, v) => v.price < best.price ? v : best)
  }

  // TCGdexPriceFetcher.resolveBestVariantFromCache uses the Cardmarket
  // market quote for all printings when there are no detailed products.
  // The catalog's priceKeys describes these sparse fields in cents.
  function aggregateEstimate(entry, prices, currency) {
    // First edition is the only stamp represented in the aggregate fields.
    if (hasOtherStamp(entry)) return null
    const holo = /^holo$/i.test(entry.printingType.trim())
    const reverse = /rev/i.test(entry.printingType)
    const first = firstEdition(entry)
    if (first && (currency !== 'USD' || entry.tags?.some(tag => /^variant:(subtype|foil|size):/.test(tag)))) return null
    const requested = currency === 'EUR' ? 'ate' : first ? (holo ? 'F' : 'f') :
      reverse ? 'r' : holo ? 'lh' : 'un'
    const fallback = currency === 'EUR' ? '' : first ? (holo ? 'f' : 'F') :
      reverse ? 'hlnum' : holo ? 'rnum' : 'lhrm'
    // Resolve all metrics for this printing in the current source before
    // trying older fields, then try other printings in the same edition.
    for (const keys of [requested, fallback]) {
      for (const source of prices.baseline ? [prices.fresh, prices.baseline] : [prices]) {
        for (const key of keys) {
          if (source[key] > 0) return fieldQuote(source, key, currency)
        }
      }
    }
    return null
  }

  function unitPrice(entry, prices, currency) {
    return priceQuote(entry, prices, currency)?.price ?? null
  }

  // Normalize TCGdex responses once per identity. Keep detailed product dates
  // with their quotes so the inspector can show the selected market's timestamp.
  const usdMetrics = ['marketPrice','market','avg','trend']
  const usdAsks = ['midPrice','mid','lowPrice','low','directLowPrice','directLow']
  const eurMetrics = ['avg','trend','avg30','avg7','avg1','low']
  const usdOrder = ['1st-edition-holofoil','1st-edition','unlimited-holofoil',
    'holofoil','reverse-holofoil','reverse','normal','unlimited']
  const productKeys = {
    reverse:['reverse-holofoil','reverse','holofoil','normal','unlimited'],
    holo:['holofoil','unlimited-holofoil','reverse-holofoil','reverse','normal'],
    normal:['normal','unlimited','holofoil','reverse-holofoil','reverse'],
    other:['normal','holofoil','reverse-holofoil','reverse','unlimited','unlimited-holofoil']
  }
  const usdFields = new Map(Object.entries(aggregateTypes).map(([field,[key]]) => [key,field]))
  usdFields.set('reverse','r').set('market','m').set('holo','h')
    .set('firstedition','f').set('firsteditionholofoil','F')

  function metric(source, keys, limit = Number.MAX_SAFE_INTEGER / 100) {
    for (const key of keys) {
      const raw = source?.[key]
      const value = typeof raw === 'string' ? Number(raw) : raw
      if (Number.isFinite(value) && value > 0 && value < limit) return value
    }
    return null
  }

  function updatedDate(source) {
    const stamp = source?.updated || source?.updatedAt
    return typeof stamp === 'string' ? stamp.match(/^\d{4}-\d{2}-\d{2}(?=T|\s|$)/)?.[0] : undefined
  }

  function tcgPlayerQuotes(source) {
    const quotes = new Map()
    if (!source || (source.unit && source.unit !== 'USD')) return quotes
    for (const [name, data] of Object.entries(source)) {
      if (!data || typeof data !== 'object' || ['url','unit','updated','updatedAt'].includes(name)) continue
      // A high listing on its own, or a five-figure ask without a market, is not a quote.
      const price = metric(data, usdMetrics) || metric(data, usdAsks, 10000)
      if (price) quotes.set(name.toLowerCase(), {price, product:data.productId ?? data.idProduct})
    }
    return quotes
  }

  function cardmarketPrice(source, type) {
    if (!source || (source.unit && source.unit !== 'EUR')) return null
    if (type == null) return metric(source, eurMetrics)
    return metric(source, eurMetrics.flatMap(key =>
      type === 'holo' ? [key + '-holo',key] : [key,key + '-holo']))
  }

  const tagPart = value => String(value).trim().toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'')
  function productTags(detail) {
    const tags = []
    for (const [attribute, raw] of Object.entries(detail)) {
      if (attribute === 'pricing' || attribute === 'variantId') continue
      const key = tagPart(attribute)
      for (const item of Array.isArray(raw) ? raw : [raw]) {
        if (!key || item == null || typeof item === 'object' || !String(item).trim()) continue
        const value = tagPart(item)
        if (key !== 'size' || value !== 'standard') tags.push('variant:' + key + ':' + value)
      }
    }
    return tags
  }

  function livePrices(data) {
    const usd = data.pricing?.tcgplayer
    const eur = data.pricing?.cardmarket
    const updated = {USD:updatedDate(usd), EUR:updatedDate(eur)}
    const products = {USD:[], EUR:[]}
    const prices = {updated, products}
    const aggregate = tcgPlayerQuotes(usd)
    // Kotlin falls back to the first normalized market when none of the
    // preferred keys exists, including new marketplace-specific printings.
    const ordered = [...usdOrder,...[...aggregate.keys()].sort()]
    for (const key of ordered) {
      const field = usdFields.get(key)
      if (field && aggregate.has(key)) prices[field] ??= aggregate.get(key).price * 100
    }
    if (aggregate.size && ![...aggregate.keys()].some(key => usdFields.has(key))) {
      prices.m = aggregate.get(ordered.find(key => aggregate.has(key))).price * 100
    }
    const market = cardmarketPrice(eur)
    if (market) prices.a = market * 100

    const details = data.variants_detailed
    if (!Array.isArray(details)) return prices
    // A shared product ID needs a price key for the actual printing. A
    // distinct product (e.g. Master Ball) can use a different market key.
    const printingKeys = new Set()
    const offers = []
    for (const detail of details) {
      if (!detail?.pricing) continue
      const type = String(detail.type || '').toLowerCase()
      const tags = productTags(detail)
      const first = tags.some(tag => /^variant:stamp:(1st-edition|first-edition|firstedition)$/.test(tag))
      const tcg = detail.pricing.tcgplayer
      const quotes = tcgPlayerQuotes(tcg)
      // A stamped and an unlimited product may share the same pricing object.
      // Only a matching edition key can supply the stamped product's price.
      const keys = first
        ? (type === 'holo' ? ['1st-edition-holofoil','firsteditionholofoil'] : ['1st-edition','firstedition'])
        : [...(own(productKeys,type) || productKeys.other),...usdOrder,...[...quotes.keys()].sort()]
      const key = keys.find(k => quotes.has(k) && (first || !firstTag.test('variant:pricekey:' + k)))
      if (key) {
        const {price,product} = quotes.get(key)
        const attributes = [...tags,'variant:pricekey:' + tagPart(key)]
        const id = tagPart(product ?? '')
        if (id) attributes.push('variant:product:' + id)
        printingKeys.add(id + ':' + type)
        offers.push({id, type, key, quote:{price, tags:attributes, live:true, updated:updatedDate(tcg) || updated.USD}})
      }
      const cm = detail.pricing.cardmarket
      const price = cardmarketPrice(cm,type)
      if (price) {
        const attributes = tags.slice()
        if (cm.idProduct != null) attributes.push('variant:product:' + tagPart(cm.idProduct))
        products.EUR.push({price, tags:attributes, live:true, updated:updatedDate(cm) || updated.EUR})
      }
    }
    for (const {id, type, key, quote} of offers) {
      const printing = aggregateTypes[usdFields.get(key)]?.[1]
      if (printing && type !== printing && printingKeys.has(id + ':' + printing)) continue
      products.USD.push(quote)
    }
    return prices
  }

  const condition = row => !row.isGraded ? row.rawCondition || '' :
    row.gradeScoreTenths == null ? 'Graded' : 'Graded ' + (row.gradeScoreTenths / 10).toFixed(1)
  const normalize = value => value.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()
  const total = rows => rows.reduce((sum, row) => sum + row.quantity, 0)
  const countLabel = n => n.toLocaleString('en-US') + (n === 1 ? ' card' : ' cards')
  const numeric = new Intl.Collator('en', {numeric:true, sensitivity:'base'}).compare
  const byName = (a, b) => numeric(a.card.name, b.card.name) || numeric(b.card.date, a.card.date) ||
    (a.card === b.card ? 0 : numeric(a.cardId, b.cardId))
  const byPrice = (a,b) => (b.price || 0) - (a.price || 0) || byName(a,b)
  const filters = [
    () => true, r => /rev|holo/i.test(r.printingType) && !/non.?holo/i.test(r.printingType),
    r => r.isFirstEdition, r => r.isGraded, r => r.lang !== 'en'
  ]

  // A dictionary ID is transmitted once but can be referenced by thousands
  // of physical rows. Reject excessive expansion before building any indices.
  const MAX_ROW_CHARS = 8 * 1024 * 1024
  const MAX_CSV_BYTES = 8 * 1024 * 1024
  function checkExpandedText(entries) {
    let remaining = MAX_ROW_CHARS
    for (const entry of entries) {
      remaining -= entry.cardId.length + entry.printingType.length + (entry.rawCondition?.length || 0)
      for (const tag of entry.variantTags) remaining -= tag.length + 1
      if (remaining < 0) {
        throw new RangeError('Binder exceeds the 8,388,608-character row limit. Share it in smaller binders.')
      }
    }
  }

  function indexIdentity(card) {
    card.search = normalize([card.cardId, card.name, card.setName, card.number, '#' + card.number].join(' '))
  }

  function cardIdentity(cardId, db) {
    const row = own(db.cards, cardId)
    const [name, number, setId, type, , , prices] = row || ['Unknown Card', '', '', -1,,,{}]
    const [setName, date, printed] = own(db.sets, setId) || ['Unknown set', '', null]
    const card = {
      cardId, name, number:String(number ?? ''), setId, setName, date:date || '', printed, type,
      prices, missing:!row, resolved:!!row, small:row && catalogImage(row,4,db), large:row && catalogImage(row,5,db),
      shortId:cardId.length > 160 ? cardId.slice(0,157) + '…' : cardId
    }
    indexIdentity(card)
    return card
  }

  function physicalRow(entry, card) {
    const tags = [...new Set(entry.variantTags.join(',').toLowerCase().split(',')
      .map(tag => tag.trim().replace(/\s+/g, ' ')).filter(Boolean))]
    const language = tags.find(t => t.startsWith('variant:language:'))?.slice('variant:language:'.length).trim()
    const lang = languages.has(language) ? language : 'en'
    const search = normalize([entry.printingType, /rev/i.test(entry.printingType) ? 'reverse' : '',
      condition(entry), entry.rawCondition, lang, languages.get(lang),
      entry.isFirstEdition ? '1st edition first' : '', ...entry.variantTags].join(' '))
    return {...entry, card, lang, tags, search}
  }

  function buildRows(entries, catalogData) {
    const identities = new Map()
    const items = entries.map(entry => {
      const id = entry.cardId
      if (!identities.has(id)) identities.set(id, cardIdentity(id, catalogData))
      return physicalRow(entry, identities.get(id))
    })
    return {items, identities}
  }

  const ignore = new Set(('and the of team rocket trainer pokemon ex gx v vmax vstar lv break prime star ' +
    'radiant shining dark light mega alolan galarian hisuian paldean').split(' '))
  function pokemonKey(rows) {
    const counts = new Map(), tokens = new Map()
    for (const row of rows) {
      if (row.card.type !== 0) continue
      const name = row.card.name.trim().toLowerCase().replace(/’/g, "'")
      const base = name.replace(/^.+?(?:'s|s')\s+/, '') || name
      const words = [...new Set(base.split(/[^a-z0-9]+/).filter(w =>
        w.length > 1 && /[a-z]/.test(w) && !ignore.has(w)))]
      tokens.set(row, words)
      for (const word of words) counts.set(word, (counts.get(word) || 0) + 1)
    }
    return row => {
      if (row.card.type !== 0) return ({1:'Trainers',2:'Energy'})[row.card.type] || 'Unknown'
      const word = tokens.get(row).sort((a,b) =>
        counts.get(b) - counts.get(a) || b.length - a.length || numeric(b,a))[0] || row.card.name
      return word.charAt(0).toUpperCase() + word.slice(1)
    }
  }

  function groupCards(rows, sort) {
    const groups = new Map()
    const pokemon = sort === 'pokemon' && pokemonKey(rows)
    for (const row of rows) {
      const {setName, setId, name, date, type} = row.card
      const title = sort === 'set' ? setName : sort === 'price' ? 'Market price' :
        pokemon ? pokemon(row) : name.charAt(0).toUpperCase()
      const key = sort === 'set' ? setId : title
      if (!groups.has(key)) groups.set(key, {key, title, date, type, rows:[]})
      groups.get(key).rows.push(row)
    }
    const sections = [...groups.values()]
    const byNumber = r => Number(r.card.number.replace(/\D/g, '') || 9999)
    for (const group of sections) {
      group.rows.sort((a,b) => {
        if (sort === 'set') return byNumber(a) - byNumber(b) || numeric(a.card.number,b.card.number) || byName(a,b)
        if (sort === 'price') return byPrice(a,b)
        return byName(a,b)
      })
    }
    const rank = s => s.type < 0 ? 3 : s.type
    return sections.sort((a,b) => {
      if (sort === 'set') return numeric(b.date,a.date) || numeric(a.title,b.title)
      return (pokemon && rank(a) - rank(b)) || numeric(a.title,b.title)
    })
  }

  function csvCell(input) {
    let value = String(input ?? '')
    // Prevent a pasted card id or tag from becoming a spreadsheet formula.
    if (/^[\s\u0000-\u001f]*[=+\-@＝＋－＠]/u.test(value)) value = "'" + value
    return '"' + value.replace(/"/g, '""') + '"'
  }

  const $ = id => document.getElementById(id)
  function element(tag, className, label) {
    const node = document.createElement(tag)
    if (className) node.className = className
    if (label != null) node.textContent = label
    return node
  }
  function icon(name) {
    const ns = 'http://www.w3.org/2000/svg'
    const svg = document.createElementNS(ns,'svg')
    const use = document.createElementNS(ns,'use')
    use.setAttribute('href','#' + name)
    svg.setAttribute('aria-hidden','true')
    svg.append(use)
    return svg
  }

  const sources = document.currentScript.dataset
  const catalogURL = new URL(sources.catalog, document.currentScript.src)
  const pricesURL = sources.prices && new URL(sources.prices, document.currentScript.src)
  let db, loading, upgrade, priceSnapshot
  let snapshotPending = !!sources.prices
  const CHECKED = 'miror.sigil.checkedCatalog.v2'
  const CHECK_TTL = 15 * 60 * 1000
  const CHECK_DELAYS = [0, 2000, 10000]
  let checked
  try { checked = JSON.parse(sessionStorage.getItem(CHECKED)) } catch { /* Tab memory only. */ }

  // A fresh result for a newer in-memory version cannot cover an older Pages reload.
  function recentlyChecked() {
    const age = Date.now() - checked?.time
    return checked?.version === db.contentVersion && age >= 0 && age < CHECK_TTL
  }

  // Share in-flight downloads across switches. A failed check gives no evidence
  // of freshness, even if a previous check for the same version succeeded.
  function checkForUpgrade() {
    if (!upgrade) {
      upgrade = newerCatalog().then(valid => {
        checked = valid ? {version:db.contentVersion, time:Date.now()} : null
        try {
          if (checked) sessionStorage.setItem(CHECKED, JSON.stringify(checked))
          else sessionStorage.removeItem(CHECKED)
        } catch { /* Tab memory only. */ }
        return valid
      }).finally(() => { upgrade = null })
    }
    return upgrade
  }

  function scheduleCheck(view, attempt) {
    if (view.signal.aborted || attempt >= CHECK_DELAYS.length) return
    if (view.catalog === db && recentlyChecked()) return
    const timer = setTimeout(() => checkAfterRender(view, attempt), CHECK_DELAYS[attempt])
    view.signal.addEventListener('abort', () => clearTimeout(timer), {once:true})
  }

  // Native shares can carry catalogAssetVersion = 0. Render first, then
  // refresh all variants in place without replacing the user's filters or tab.
  async function checkAfterRender(view, attempt) {
    if (view.signal.aborted) return
    if (!recentlyChecked() && !await checkForUpgrade()) {
      scheduleCheck(view, attempt + 1)
      return
    }
    if (view.signal.aborted || view.catalog === db) return
    for (const card of view.identities.values()) {
      if (!own(db.cards, card.cardId)) continue
      Object.assign(card, cardIdentity(card.cardId,db))
      mergeCardPrices(card)
    }
    view.catalog = db
    refreshMetadata()
  }

  const record = value => value !== null && typeof value === 'object' && !Array.isArray(value)
  const validAmount = amount => Number.isFinite(amount) && amount > 0
  const printingNames = new Set(['normal','standard','holo','holofoil','reverse',
    'reverse-holo','reverse-holofoil','metal','lenticular'])

  function validProductTag(tag) {
    if (typeof tag !== 'string' || !/^variant:[a-z0-9-]+:[a-z0-9-]+$/.test(tag)) return false
    const [, attribute, value] = tag.split(':')
    if (attribute === 'type') return printingNames.has(value)
    if (attribute === 'pricekey') return usdFields.has(value)
    return true
  }

  function validDetailedProducts(products) {
    if (!record(products)) return false
    const currencies = Object.keys(products)
    return currencies.length > 0 && currencies.every(currency => {
      if (currency !== 'USD' && currency !== 'EUR') return false
      const quotes = products[currency]
      return Array.isArray(quotes) && quotes.length > 0 && quotes.every(quote =>
        Array.isArray(quote) && quote.length > 1 && validAmount(quote[0]) &&
        quote.slice(1).every(validProductTag))
    })
  }

  function validCompactProducts(products) {
    // [USD, EUR]. Each side holds null, constant cents or a product ID
    // followed by [cents, printing, USD price key] or [cents, printing].
    return Array.isArray(products) && products.length === 2 && products.some(p => p !== null) &&
      products.every((product, index) => {
        if (product === null || validAmount(product)) return true
        if (!Array.isArray(product) || product.length < 2 || typeof product[0] !== 'string') return false
        return product.slice(1).every(row =>
          Array.isArray(row) && row.length === (index === 0 ? 3 : 2) &&
          validAmount(row[0]) && ['n','h','r'].includes(row[1]) &&
          (index === 1 || (typeof row[2] === 'string' && !!own(aggregateTypes, row[2]))))
      })
  }

  function validPriceData(prices) {
    if (!record(prices) || ('d' in prices && 'p' in prices)) return false
    return Object.keys(prices).every(key => {
      if (key === 'd') return validDetailedProducts(prices.d)
      if (key === 'p') return validCompactProducts(prices.p)
      return (own(aggregateTypes, key) || /^[maAtTeE]$/.test(key)) && validAmount(prices[key])
    })
  }

  function validPriceSnapshot(next) {
    if (next?.schemaVersion !== 1 || !Number.isSafeInteger(next.contentVersion) || next.contentVersion < 1 ||
        !record(next.updated) || Object.keys(next.updated).length !== 2 || !record(next.cards)) return false
    const validDate = date => typeof date === 'string' && /^(?!0000)\d{4}-\d{2}-\d{2}$/.test(date) &&
      Number.isFinite(Date.parse(date)) && new Date(date).toISOString().slice(0,10) === date
    if (!validDate(next.updated.USD) || !validDate(next.updated.EUR)) return false
    const cards = Object.entries(next.cards)
    return cards.length > 0 && cards.every(([id, prices]) =>
      id.trim() && validPriceData(prices) && Object.keys(prices).length > 0)
  }

  function coversMarket(prices, currency) {
    if (!prices) return false
    const usd = currency === 'USD'
    return !!(prices.d?.[currency] || prices.p?.[usd ? 0 : 1] ||
      [...(usd ? 'nuhlrfFm' : 'ate')].some(key => prices[key] > 0))
  }

  // Both overlays start from the catalog. Resolve daily coverage per row,
  // since a market can supply only some of the card's physical printings.
  function mergeCardPrices(card) {
    const data = priceSnapshot && own(priceSnapshot.cards, card.cardId)
    card.dailyPrices = data ? mergePrices(card.prices, {...data, daily:true, updated:priceSnapshot.updated}) : null
    card.merged = card.livePrices ? mergePrices(card.prices, card.livePrices) : null
  }

  const transientStatus = status => status === 408 || status === 429 || status >= 500

  async function fetchPriceSnapshot(url, attempts) {
    for (let attempt = 0; attempt < attempts; attempt++) {
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 15000)
      try {
        const response = await fetch(url, {signal:controller.signal, cache:'default', credentials:'omit'})
        if (!response.ok) {
          if (transientStatus(response.status)) continue
          break
        }
        const next = await response.json()
        return validPriceSnapshot(next) ? next : null
      } catch (error) {
        if (error instanceof SyntaxError) break
      } finally {
        clearTimeout(timer)
      }
    }
    return null
  }

  function applyPriceSnapshot(snapshot) {
    priceSnapshot = snapshot
    if (!currentView) return
    if (priceSnapshot) for (const card of currentView.identities.values()) mergeCardPrices(card)
    recoverMissingPrices(currentView)
    if (priceSnapshot || rows.some(row => row.price == null)) patchPrices()
  }

  async function loadPriceSnapshot() {
    if (!pricesURL) return
    const local = await fetchPriceSnapshot(pricesURL, 1)
    // Only the same-origin request gates recovery. The optional daily
    // upgrade may be slow or unreachable on filtered networks.
    snapshotPending = false
    applyPriceSnapshot(local)
    if (!sources.pricesUpgrade) return
    const next = await fetchPriceSnapshot(sources.pricesUpgrade, 2)
    if (next && (!local || (next.updated.USD >= local.updated.USD && next.updated.EUR >= local.updated.EUR))) {
      applyPriceSnapshot(next)
    }
  }

  function validCatalog(next) {
    const string = value => typeof value === 'string'
    if (!Number.isSafeInteger(next?.contentVersion) || next.contentVersion < db.contentVersion ||
        !record(next.cards) || !record(next.sets) || !record(next.setIdMap) ||
        !Array.isArray(next.imagePrefixes)) return false
    const image = value => string(value) ||
      (Number.isInteger(value) && value >= 0 && value < next.imagePrefixes.length)
    const cards = Object.values(next.cards)
    return cards.length > 0 &&
      next.imagePrefixes.every(p => Array.isArray(p) && string(p[0]) &&
        Number.isInteger(p[1]) && p[1] >= 0 && p[1] <= 32 && string(p[2])) &&
      Object.values(next.sets).every(s => Array.isArray(s) && string(s[0]) && string(s[1])) &&
      Object.values(next.setIdMap).every(string) &&
      cards.every(c => Array.isArray(c) && string(c[0]) && string(c[1]) && string(c[2]) &&
        Number.isInteger(c[3]) && image(c[4]) && image(c[5]) && validPriceData(c[6]))
  }

  async function newerCatalog() {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch(sources.upgrade, {signal:controller.signal, cache:'no-cache', credentials:'omit'})
      if (!response.ok) return false
      const next = await response.json()
      if (!validCatalog(next)) return false
      if (next.contentVersion === db.contentVersion) return true
      // Preserve older IDs with their original image URLs, never their prefix indices.
      for (const [id, row] of Object.entries(db.cards)) {
        if (!own(next.cards,id)) {
          const copy = row.slice()
          copy[4] = catalogImage(row,4,db)
          copy[5] = catalogImage(row,5,db)
          Object.defineProperty(next.cards,id,{value:copy, enumerable:true})
        }
      }
      next.sets = {...db.sets,...next.sets}
      next.setIdMap = {...db.setIdMap,...next.setIdMap}
      db = {...db,...next}
      return true
    } catch {
      // Keep the working Pages copy and resolve individual gaps via TCGdex.
      return false
    } finally {
      clearTimeout(timer)
    }
  }

  async function catalog() {
    if (db) return db
    if (!loading) loading = fetch(catalogURL).then(response => {
      if (!response.ok) throw Error('catalog')
      return response.json()
    })
    try {
      db = await loading
      return db
    } catch {
      loading = null
      throw Error('Could not load the card catalog. Check your connection and try again.')
    }
  }

  function imageBase(value) {
    if (typeof value !== 'string') return null
    const path = value.trim().replace(/\/+$/, '')
    if (!/^https:\/\/assets\.tcgdex\.net\//.test(path)) return null
    const last = path.lastIndexOf('/')
    return path.slice(last + 1).includes('.') ? path.slice(0,last) : path
  }

  const priceQueue = []
  const lookupQueue = []
  let running = 0
  function acquireSlot(queue) {
    if (running >= 6) return new Promise(resolve => queue.push(resolve))
    running++
  }

  // Hand the slot directly to a waiter, giving prices priority over art.
  function releaseSlot() {
    const next = priceQueue.shift() || lookupQueue.shift()
    if (next) next()
    else running--
  }

  const priceRequests = new Map()
  async function fetchPrices(id) {
    await acquireSlot(priceQueue)
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 12000)
    try {
      const remote = priceRemoteId(id, db.setIdMap)
      if (!remote || remote === '.' || remote === '..' || remote.length > 512) return null
      const url = 'https://api.tcgdex.net/v2/en/cards/' + encodeURIComponent(remote)
      const response = await fetch(url, {signal:controller.signal, credentials:'omit', cache:'no-store'})
      if (!response.ok) return null
      const data = await response.json()
      if (data.id != null && String(data.id).toLowerCase() !== remote.toLowerCase()) return null
      return {prices:livePrices(data), art:imageBase(data.image)}
    } catch {
      return null
    } finally {
      clearTimeout(timeout)
      releaseSlot()
    }
  }

  const live = new Map()
  async function lookup(cardId, lang, signal) {
    await acquireSlot(lookupQueue)
    const controller = new AbortController()
    const abort = () => controller.abort()
    signal?.addEventListener('abort', abort, {once:true})
    const timeout = setTimeout(abort, 20000)
    try {
      if (signal?.aborted) return null
      const preferred = priceRemoteId(cardId, db.setIdMap)
      const candidates = new Set([preferred, ...candidateRemoteCardIds(cardId, db.setIdMap)])
      for (const remote of candidates) {
        if (!remote || remote === '.' || remote === '..' || remote.length > 512) continue
        const url = 'https://api.tcgdex.net/v2/' + lang + '/cards/' + encodeURIComponent(remote)
        const response = await fetch(url, {signal:controller.signal, credentials:'omit'})
        if (response.status === 404) continue
        if (!response.ok) break
        const data = await response.json()
        if (data.id != null && String(data.id).toLowerCase() !== remote.toLowerCase()) continue
        const art = imageBase(data.image)
        // A matching record can lack localized art (e.g. 30th-c-009).
        // Cache the match and let artwork use the catalog image.
        if (!art && !data.name) continue
        return {art, data}
      }
    } catch {
      // Offline, unavailable or rate-limited. Keep the bundled art or the ID tile.
    } finally {
      clearTimeout(timeout)
      signal?.removeEventListener('abort', abort)
      releaseSlot()
    }
    return null
  }

  function cachedLookup(id, lang, view) {
    if (id.length > 512 || view?.signal.aborted) return null
    const key = lang + ':' + id
    if (live.has(key)) return live.get(key)
    // Never attach a new binder to a request owned by a closed binder.
    if (view?.requests.has(key)) return view.requests.get(key)
    const request = lookup(id, lang, view?.signal).then(result => {
      view?.requests.delete(key)
      if (result && !view?.signal.aborted) {
        live.set(key, result)
        if (live.size > 1024) live.delete(live.keys().next().value)
      }
      return result
    })
    view?.requests.set(key, request)
    return request
  }

  function applyLiveMetadata(card, {art, data}) {
    const text = value => typeof value === 'string' ? value.trim().slice(0,256) : ''
    const name = text(data.name)
    // The English metadata lookup already returned this card's price data.
    // Keep it separate from the baseline until the card is inspected.
    card.metadataPrices = livePrices(data)
    if (card.inspected) applyPrices(card, card.metadataPrices)
    if (art) {
      card.small = art + '/low.webp'
      card.large = art + '/high.webp'
    }
    if (name) {
      card.name = name
      card.number = text(data.localId) || card.number
      // Group live and bundled variants under the same local set. A mapped
      // TCGdex ID (e.g. sv08.5) is a lookup key, not the binder's set ID.
      const localId = card.cardId.split('-', 1)[0]
      const remoteId = text(data.set?.id)
      const setName = text(data.set?.name)
      const mapped = own(db.setIdMap, localId)
      const useLocal = own(db.sets, localId) ||
        (remoteId && mapped?.toLowerCase() === remoteId.toLowerCase())
      card.setId = useLocal ? localId : remoteId || setName
      const set = own(db.sets, card.setId)
      card.setName = set?.[0] || setName || card.setName
      card.date = set?.[1] || text(data.set?.releaseDate)
      card.printed = set?.[2] ?? null
      card.type = db.supertypes?.indexOf(data.category) ?? -1
      card.resolved = true
      indexIdentity(card)
    }
  }

  // One iterator per active binder, independent of grid paging and visibility.
  // Every physical variant references the same card object.
  async function resolveUnknowns(view) {
    const unknown = [...view.identities.values()].filter(card => card.missing)
    if (!unknown.length) return
    const queue = unknown.values()
    let timer
    function flush() {
      timer = null
      if (!view.signal.aborted) refreshMetadata()
    }
    async function worker() {
      for (const card of queue) {
        if (view.signal.aborted) return
        const result = await cachedLookup(card.cardId, 'en', view)
        if (!view.signal.aborted && card.missing && result) {
          applyLiveMetadata(card, result)
          timer ??= setTimeout(flush, 200)
        }
      }
    }
    await Promise.all(Array.from({length:Math.min(4,unknown.length)}, worker))
    if (timer != null) {
      clearTimeout(timer)
      flush()
    }
  }

  // Only images and localized art are lazy. Metadata is resolved above.
  const pending = new WeakMap()
  const images = typeof IntersectionObserver !== 'undefined' && new IntersectionObserver(records => {
    for (const record of records) {
      if (!record.isIntersecting) continue
      images.unobserve(record.target)
      if (record.target.isConnected) pending.get(record.target)?.()
      pending.delete(record.target)
    }
  }, {rootMargin:'500px'})

  const classic30th = {
    '1':'4','2':'5','3':'11','4':'11g','5':'18','6':'19','7':'25','8':'33','9':'41','10':'43',
    '11':'47','12':'50','13':'57','14':'58','15':'69','16':'85','17':'89','18':'94','19':'99','20':'100',
    '21':'101','22':'106p','23':'106m','24':'106','25':'108','26':'114','27':'123','28':'138','29':'149','30':'203'
  }
  const tcgdexExt = /\.(png|jpg|jpeg)(\?.*)?$/i
  let tcgdexAssetFailures = 0
  let tcgdexAssetsDownUntil = 0

  function isTcgDexAsset(url) {
    return typeof url === 'string' && url.startsWith('https://assets.tcgdex.net/')
  }

  function expandTcgDexAsset(url) {
    if (!isTcgDexAsset(url)) return url ? [url] : []
    const webp = url.replace(tcgdexExt, '.webp$2')
    return webp !== url ? [webp, url] : [url]
  }

  function scrydexFallbackUrl(card, high) {
    const primary = card.small || card.large || ''
    if (!isTcgDexAsset(primary) && card.setId !== 'mep') return ''
    const dash = card.cardId.indexOf('-')
    const rawNum = String(card.number || (dash >= 0 ? card.cardId.slice(dash + 1) : '')).trim()
    const num = rawNum.replace(/^0+(?=\d)/, '')
    if (!num || !card.setId) return ''
    let ptcgId = ''
    if (card.setId === '30th') ptcgId = 'me55-' + num
    else if (card.setId === '30thc') ptcgId = own(classic30th, num) ? 'me55c-' + classic30th[num] : ''
    else ptcgId = card.setId.replace(/\./g, 'pt') + '-' + num
    return ptcgId ? 'https://images.scrydex.com/pokemon/' + encodeURIComponent(ptcgId) + (high ? '/large' : '/small') : ''
  }

  function englishImageCandidates(card, high) {
    const english = high ? card.large || card.small : card.small
    const mirror = scrydexFallbackUrl(card, high)
    const primaryList = expandTcgDexAsset(english)
    const down = Date.now() < tcgdexAssetsDownUntil
    const ordered = down && mirror && primaryList.some(isTcgDexAsset)
      ? [mirror, ...primaryList]
      : [...primaryList, ...(mirror ? [mirror] : [])]
    return [...new Set(ordered.filter(Boolean))]
  }

  function artwork({card, lang}, high = false, eager = false) {
    const view = currentView
    const frame = element('span','art')
    const fallback = element('span','fallback')
    const name = element('strong','',card.name)
    fallback.append(icon('binder'),name,element('span','',card.shortId))
    frame.append(fallback)
    const image = element('img')
    image.alt = ''
    image.decoding = 'async'
    let queue = []
    let current = ''
    function next() {
      if (!queue.length) {
        current = ''
        image.remove()
        return
      }
      current = queue.shift()
      if (!image.isConnected) fallback.after(image)
      image.src = current
    }
    image.onload = () => {
      if (isTcgDexAsset(current)) {
        tcgdexAssetFailures = 0
        tcgdexAssetsDownUntil = 0
      }
      fallback.hidden = true
    }
    image.onerror = () => {
      fallback.hidden = false
      if (isTcgDexAsset(current)) {
        tcgdexAssetFailures++
        if (tcgdexAssetFailures >= 2) {
          tcgdexAssetsDownUntil = Date.now() + 300000
          const mirrorIndex = queue.findIndex(url => !isTcgDexAsset(url))
          if (mirrorIndex > 0) queue.unshift(...queue.splice(mirrorIndex, 1))
        }
      }
      next()
    }
    function show(candidates) {
      queue = [...new Set(candidates.filter(Boolean))]
      if (!queue.length) return
      next()
    }
    async function start() {
      if (!frame.isConnected || view?.signal.aborted) return
      const englishCandidates = englishImageCandidates(card, high)
      // Missing English artwork can arrive with an inspector request. Never
      // start an English card lookup just because a tile became visible.
      if (lang === 'en') return show(englishCandidates)
      const local = await cachedLookup(card.cardId, lang, view)
      if (!frame.isConnected || view?.signal.aborted) return
      if (local?.art) {
        const localized = local.art + (high ? '/high.webp' : '/low.webp')
        if (Date.now() < tcgdexAssetsDownUntil && englishCandidates.length && !isTcgDexAsset(englishCandidates[0])) {
          return show([...englishCandidates, localized])
        }
        return show([localized, ...englishCandidates])
      }
      show(englishCandidates)
    }
    if (images && !eager && !high) {
      pending.set(frame,start)
      images.observe(frame)
    } else queueMicrotask(start)
    return frame
  }

  const STORAGE = 'miror.sigil.binders.v1'
  let currentView = null
  let binders = [], active = null, serial = 0
  let rows = [], visible = [], groups = [], pages = []
  let filter = 0, currency = 'USD', selected = null
  let toastTimeout, installTimeout
  const money = {
    USD:new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}),
    EUR:new Intl.NumberFormat('en-US',{style:'currency',currency:'EUR'})
  }
  const pendingPrice = row => row.price == null && (snapshotPending || row.card.recovering)
  const formatPrice = (row, quantity = 1) => row.price != null ? money[currency].format(row.price * quantity) :
    pendingPrice(row) ? 'Loading…' : 'Unpriced'
  const source = () => currency === 'USD' ? 'TCGplayer' : 'Cardmarket'
  const small = matchMedia('(max-width: 739px)')
  const inspector = $('inspector')
  const collapsed = new Set()

  function notify(message) {
    clearTimeout(toastTimeout)
    $('toast').textContent = message
    $('toast').hidden = false
    toastTimeout = setTimeout(() => { $('toast').hidden = true }, 3800)
  }

  function persist() {
    try {
      sessionStorage.setItem(STORAGE, JSON.stringify({binders, current:active?.id, serial}))
    } catch {
      notify('Session storage unavailable. Keep this page open to switch binders.')
    }
    try {
      const url = new URL('/s/' + (active ? '#' + active.code : ''), location.href)
      if (url.href !== location.href) history.replaceState(null,'',url)
    } catch {
      notify('Use Copy Link to share this binder.')
    }
  }

  function drawTabs() {
    const nav = $('tabs')
    nav.replaceChildren()
    for (const binder of binders) {
      const tab = element('div',binder === active ? 'tab active' : 'tab')
      const title = 'Binder ' + binder.id
      const select = element('button','',title + ' · ' + countLabel(binder.count))
      select.setAttribute('aria-current', String(binder === active))
      select.onclick = () => { if (binder !== active) openCode(binder.code) }
      const close = element('button','circle')
      close.setAttribute('aria-label','Close ' + title)
      close.append(icon('cross'))
      close.onclick = () => removeBinder(binder)
      tab.append(select,close)
      nav.append(tab)
    }
    const add = element('button','plain','+ Load Code')
    add.onclick = showLoader
    nav.append(add)
    nav.querySelector('.active')?.scrollIntoView({block:'nearest',inline:'nearest'})
  }

  function showLoader() {
    $('loadError').textContent = ''
    if (active) {
      $('sheetForm').append($('loader'))
      $('sheet').showModal()
    }
    $('code').focus()
  }

  function showWelcome() {
    currentView?.controller.abort()
    currentView = null
    active = null
    rows = visible = pages = groups = []
    hideInspector()
    if (images) images.disconnect()
    $('homeForm').append($('loader'))
    $('welcome').hidden = $('getApp').hidden = false
    $('collection').hidden = $('add').hidden = true
    tiles.clear()
    $('sections').replaceChildren()
    $('tabs').replaceChildren()
    $('openApp').removeAttribute('href')
    window.scrollTo(0,0)
  }

  function removeBinder(binder) {
    const index = binders.indexOf(binder)
    if (index < 0) return
    // A tab can close during decode or an awaited catalog update. Never
    // let that completion re-add a deleted binder or change the selection.
    operation++
    setLoading(false)
    const current = binder === active
    binders.splice(index, 1)
    if (current) showWelcome()
    persist()
    if (current && binders.length) openCode(binders[Math.min(index,binders.length-1)].code)
    else drawTabs()
  }

  let operation = 0
  function setLoading(busy) {
    $('sample').disabled = $('submit').disabled = busy
    $('submit').firstChild.textContent = busy ? 'Loading… ' : 'Load Sigil '
  }

  function updateStats() {
    const sets = new Set(rows.map(r => r.card.setId).filter(Boolean)).size
    $('stats').textContent = countLabel(active.count) + ' · ' + sets + (sets === 1 ? ' set' : ' sets')
    const missing = total(rows.filter(row => row.card.missing))
    $('missing').textContent = missing.toLocaleString('en-US') + ' not in web catalog yet'
    $('missing').hidden = !missing
  }

  function refreshMetadata() {
    const loaded = tiles.size
    const scroll = inspector.scrollTop
    const focused = document.activeElement
    const market = Array.from(inspector.querySelectorAll('.markets a')).indexOf(focused)
    const focusedRow = [...tiles].find(([,tile]) => tile === focused)?.[0]
    updateStats()
    refresh({keepSelection:true})
    while (tiles.size < loaded && !more.hidden) appendBatch()
    if (selected) inspector.scrollTop = scroll
    if (market >= 0) inspector.querySelectorAll('.markets a')[market]?.focus({preventScroll:true})
    if (focusedRow && pages.includes(focusedRow)) ensureTile(focusedRow)?.focus({preventScroll:true})
  }

  async function openCode(input) {
    const token = ++operation
    $('loadError').textContent = ''
    setLoading(true)
    try {
      const [decoded] = await Promise.all([MirorSigil.decodeShare(input), catalog()])
      if (token !== operation) return
      checkExpandedText(decoded.entries)
      const checkNow = decoded.metadata.catalogAssetVersion > db.contentVersion ||
        decoded.entries.some(entry => !own(db.cards, entry.cardId))
      if (checkNow) await checkForUpgrade()
      if (token !== operation) return
      const {shareCode:code, sigilCode, shareLink} = decoded
      const catalogData = db
      const {items, identities} = buildRows(decoded.entries, catalogData)
      if (priceSnapshot) for (const card of identities.values()) mergeCardPrices(card)
      let binder = binders.find(item => item.code === code)
      if (!binder) {
        binder = {code,id:++serial}
        binders.push(binder)
      }
      binder.count = total(items)
      currentView?.controller.abort()
      const controller = new AbortController()
      const view = {controller, signal:controller.signal, identities, requests:new Map(), catalog:catalogData,
        sigilCode, shareLink}
      currentView = view
      active = binder
      rows = items
      hideInspector()
      if ($('sheet').open) $('sheet').close()
      $('code').value = ''
      $('welcome').hidden = $('getApp').hidden = true
      $('collection').hidden = $('add').hidden = false
      $('title').textContent = 'Binder ' + active.id
      updateStats()
      $('openApp').setAttribute('href','miror://s#' + code)
      $('copyCode').lastChild.textContent = sigilCode ? 'Copy Sigil' : 'Copy Code'
      drawTabs()
      $('sortBy').value = 'set'
      recoverMissingPrices(view)
      resetFilters()
      persist()
      window.scrollTo(0,0)
      resolveUnknowns(view)
      requestAnimationFrame(() => scheduleCheck(view, checkNow ? 1 : 0))
    } catch (error) {
      if (token !== operation) return
      if (active && !$('sheet').open) showLoader()
      const reason = (error.message || 'Invalid code').replace(/[.!]+$/, '')
      $('loadError').textContent = reason.slice(0,200) +
        (error instanceof RangeError ? '.' : '. Check the complete Sigil or share link.')
      $('code').focus()
    } finally {
      if (token === operation) setLoading(false)
    }
  }

  function resetFilters() {
    $('search').value = ''
    filter = 0
    collapsed.clear()
    refresh()
  }

  function caption(tile, row) {
    const {name, number, shortId} = row.card
    tile.querySelector('strong.name').textContent = name
    tile.querySelector('small').textContent =
      (number ? '#' + number : shortId) + ' · ' + formatPrice(row)
    tile.setAttribute('aria-label', [name,shortId,condition(row),row.printingType,
      row.isFirstEdition ? '1st Edition' : '',languages.get(row.lang),countLabel(row.quantity)].filter(Boolean).join(', '))
  }

  const priceSource = row => pendingPrice(row) ? 'Loading prices' : row.price == null ? 'Unavailable' :
    row.quote?.daily ? 'Daily market snapshot' : row.quote?.live ? 'Live TCGdex' : 'Catalog baseline'
  const priceDate = row => row.quote?.updated || ''
  function setPrice(row) {
    row.quote = marketQuote(row,currency)
    row.price = row.quote?.price ?? null
  }

  function marketQuote(row, currency) {
    const {dailyPrices, livePrices, merged, prices} = row.card
    if (!coversMarket(dailyPrices?.fresh, currency)) return priceQuote(row, merged || prices, currency)
    return priceQuote(row, dailyPrices, currency) || (livePrices ? liveFallback(row, currency) : null)
  }

  function applyPrices(card, prices) {
    card.livePrices = prices
    mergeCardPrices(card)
    patchPrices(card)
  }

  function patchPrices(card) {
    for (const row of rows) {
      if (card && row.card !== card) continue
      setPrice(row)
      const tile = tiles.get(row)
      if (tile) caption(tile, row)
    }
    updateValue()
    if (selected && (!card || selected.card === card)) renderQuote(selected)
    if ($('sortBy').value === 'price' && visible.length) reorderPrices()
  }

  // Price sort has one group. Reuse the loaded buttons, moving their siblings
  // around the focused button, and leave the inspector's controls in place.
  function reorderPrices() {
    const sorted = groups[0].rows.sort(byPrice)
    if (sorted.every((row,i) => row === visible[i])) return
    visible = sorted.slice()
    if (!pages.length) return
    pages = visible
    if (selected) updatePosition(pages.indexOf(selected))
    const loaded = new Set(pages.slice(0,tiles.size))
    let anchor = grid.contains(document.activeElement) ? document.activeElement : null
    let movedFocus
    for (const [row,tile] of tiles) {
      if (loaded.has(row)) continue
      if (tile === anchor) {
        movedFocus = row
        anchor = null
      }
      if (images) images.unobserve(tile.querySelector('.art'))
      tile.remove()
      tiles.delete(row)
    }
    for (const row of loaded) {
      const tile = tiles.get(row) || makeTile(row)
      if (tile === anchor) anchor = null
      else grid.insertBefore(tile,anchor)
    }
    if (movedFocus) ensureTile(movedFocus)?.focus({preventScroll:true})
  }

  // Stamped products can lack any usable catalog quote. If the daily file
  // fails or omits the specific variant in both markets, recover it without
  // a click per card. Bound both concurrency and traffic for large binders.
  const MAX_PRICE_RECOVERIES = 48
  const PRICE_WORKERS = 3
  function recoverMissingPrices(view) {
    if (snapshotPending || !sources.prices) return
    // A late upgrade can fill gaps while recovery is running. Rebuild only
    // the waiting list and keep one worker limit and request budget per view.
    const jobs = view.recovery ??= {queue:[], active:0, started:0}
    for (const card of jobs.queue) card.recovering = false
    jobs.queue.length = 0
    for (const row of rows) {
      if (jobs.started + jobs.queue.length >= MAX_PRICE_RECOVERIES) break
      const {card} = row
      if (card.missing || card.inspected || card.recovering ||
          !row.tags.some(tag => tag.startsWith('variant:product:'))) continue
      if (marketQuote(row,'USD') || marketQuote(row,'EUR')) continue
      card.recovering = true
      jobs.queue.push(card)
    }
    async function worker() {
      jobs.active++
      try {
        while (jobs.queue.length && !view.signal.aborted) {
          const card = jobs.queue.shift()
          if (!card.recovering) continue
          jobs.started++
          await requestCardPrices(card,view)
        }
      } finally {
        jobs.active--
      }
    }
    for (let i = jobs.active; i < PRICE_WORKERS && jobs.queue.length; i++) worker()
  }

  function inspectPrices(row, view) {
    const {card} = row
    if (card.inspected && (row.price != null || card.missing || priceRequests.has(card.cardId))) return
    if (card.dailyPrices && row.price != null) return
    if (card.missing) {
      card.inspected = true
      // If still pending, applyLiveMetadata will finish the update.
      if (card.metadataPrices) applyPrices(card, card.metadataPrices)
      return
    }
    requestCardPrices(card,view)
  }

  async function requestCardPrices(card, view) {
    const id = card.cardId
    card.inspected = true
    // Share in-flight work and successful results across variants. A failed
    // lookup must be retryable even if the requesting tab has since closed.
    if (!priceRequests.has(id)) {
      priceRequests.set(id, fetchPrices(id).then(result => {
        if (!result) priceRequests.delete(id)
        return result
      }))
    }
    const result = await priceRequests.get(id)
    if (view.signal.aborted || view !== currentView) return
    const recovering = card.recovering
    card.recovering = false
    if (!result) {
      if (recovering) patchPrices(card)
      return
    }
    if (result.art && (!card.small || !card.large)) {
      card.small ||= result.art + '/low.webp'
      card.large ||= result.art + '/high.webp'
      for (const [row,tile] of tiles) {
        if (row.card === card && !tile.querySelector('img')) tile.querySelector('.art').replaceWith(tileArtwork(row))
      }
      if (selected?.card === card && !$('detail').querySelector('img')) {
        $('detail').querySelector('.art').replaceWith(artwork(selected,true))
      }
    }
    applyPrices(card, result.prices)
  }

  function tileArtwork(row) {
    const art = artwork(row)
    if (row.isFirstEdition) art.append(element('span','badge first','1st'))
    const labels = element('span','labels')
    if (row.lang !== 'en') labels.append(element('span','badge',row.lang.toUpperCase()))
    if (condition(row)) labels.append(element('span','badge',condition(row)))
    art.append(labels)
    if (row.quantity > 1) art.append(element('span','badge quantity','x' + row.quantity))
    return art
  }

  const tiles = new Map()
  function makeTile(row) {
    const tile = element('button','tile')
    tile.append(tileArtwork(row),element('strong','name'),element('small'))
    caption(tile,row)
    tile.onclick = () => {
      inspect(row)
      // Show the complete right pane even when the first row is below the toolbar.
      if (!small.matches) {
        const top = inspector.getBoundingClientRect().top
        const header = document.querySelector('header').offsetHeight
        if (top > header) window.scrollBy(0, top - header)
        tile.scrollIntoView({block:'nearest'})
      }
    }
    if (selected === row) tile.setAttribute('aria-current','true')
    tiles.set(row,tile)
    return tile
  }

  // Materialize in small batches. Searching, totals and CSV always use the whole result.
  let groupIndex, rowIndex, grid
  const more = $('more')
  const nextBatch = typeof IntersectionObserver !== 'undefined' && new IntersectionObserver(records => {
    if (records.some(r => r.isIntersecting) && !more.hidden) appendBatch()
  }, {rootMargin:'600px'})
  function appendBatch() {
    if (nextBatch) nextBatch.unobserve(more)
    let budget = 112
    while (groupIndex < groups.length && budget > 0) {
      const group = groups[groupIndex]
      const folded = collapsed.has(group.key)
      if (!rowIndex) {
        const section = element('section','group')
        const title = element('h2')
        const toggle = element('button','row')
        toggle.setAttribute('aria-expanded', String(!folded))
        const year = $('sortBy').value === 'set' && group.date ? group.date.slice(0,4) + ' · ' : ''
        const arrow = icon('down')
        arrow.classList.add('push')
        toggle.append(element('span','',group.title),element('span','meta','· ' + year + countLabel(total(group.rows))),arrow)
        toggle.onclick = () => {
          if (folded) collapsed.delete(group.key)
          else collapsed.add(group.key)
          const offset = toggle.getBoundingClientRect().top
          const index = groups.indexOf(group)
          drawGroups()
          while ($('sections').children.length <= index && !more.hidden) appendBatch()
          const replacement = $('sections').children[index]?.querySelector('button')
          if (replacement) {
            replacement.focus({preventScroll:true})
            window.scrollBy(0,replacement.getBoundingClientRect().top - offset)
          }
        }
        title.append(toggle)
        section.append(title)
        grid = element('div','grid')
        if (!folded) section.append(grid)
        $('sections').append(section)
      }
      if (!folded) {
        while (rowIndex < group.rows.length && budget > 0) {
          grid.append(makeTile(group.rows[rowIndex++]))
          budget--
        }
        if (rowIndex < group.rows.length) break
      }
      rowIndex = 0
      groupIndex++
    }
    more.hidden = groupIndex === groups.length
    if (!more.hidden && nextBatch) nextBatch.observe(more)
  }

  function ensureTile(row) {
    while (!tiles.has(row) && !more.hidden) appendBatch()
    return tiles.get(row)
  }

  function drawGroups(keepSelection = false) {
    if (images) images.disconnect()
    tiles.clear()
    $('sections').replaceChildren()
    rowIndex = groupIndex = 0
    pages = groups.flatMap(group => collapsed.has(group.key) ? [] : group.rows)
    $('collapse').hidden = !groups.length
    $('collapse').textContent = pages.length ? 'Collapse All' : 'Expand All'
    appendBatch()
    if (selected && (keepSelection || pages.includes(selected))) inspect(selected)
    else hideInspector()
  }

  function refresh({keepSelection = false} = {}) {
    const tokens = normalize($('search').value).trim().split(/\s+/)
    Array.from($('filters').children).forEach((node,i) => node.setAttribute('aria-pressed',String(i === filter)))
    const matched = rows.filter(row => filters[filter](row) &&
      tokens.every(t => row.card.search.includes(t) || row.search.includes(t)))
    for (const row of matched) setPrice(row)
    if (keepSelection && selected && !matched.includes(selected)) setPrice(selected)
    groups = groupCards(matched,$('sortBy').value)
    visible = groups.flatMap(group => group.rows)
    $('count').textContent = !rows.length ? 'This binder is empty.' :
      !visible.length ? 'No cards match.' : countLabel(total(visible)) + ' shown'
    $('clear').hidden = !!visible.length || !rows.length
    $('export').disabled = !visible.length
    updateValue()
    drawGroups(keepSelection)
  }

  function updateValue() {
    const priced = visible.filter(row => row.price != null)
    const estimate = priced.reduce((sum,row) => sum + row.price * row.quantity,0)
    const pending = total(visible.filter(pendingPrice))
    const unpriced = total(visible) - total(priced) - pending
    const amount = priced.length ? money[currency].format(estimate) : pending ? 'Loading…' : 'Unavailable'
    const status = (pending ? ' · ' + pending + ' loading' : '') + (unpriced ? ' · ' + unpriced + ' unpriced' : '')
    $('value').replaceChildren(element('span','','Est. Value: ' + amount),element('small','',source() + status))
    $('valueBar').hidden = !visible.length
  }

  function hideInspector() {
    tiles.get(selected)?.removeAttribute('aria-current')
    selected = null
    if (inspector.open) inspector.close()
    $('detail').replaceChildren()
  }

  function renderQuote(row) {
    const detail = $('detail')
    detail.querySelector('.unitPrice').textContent = formatPrice(row)
    if (row.quantity > 1) {
      detail.querySelector('.rowTotal').textContent = formatPrice(row,row.quantity)
    }
    const date = priceDate(row)
    detail.querySelector('.quoteStatus').textContent = priceSource(row) + (date ? ' · Updated ' + date : '')
  }

  function updatePosition(index) {
    const previous = $('previous'), next = $('next')
    const focused = document.activeElement
    $('position').textContent = index < 0 ? 'Outside results' : (index + 1) + ' of ' + pages.length
    previous.disabled = index <= 0
    next.disabled = index < 0 || index === pages.length - 1
    if ((focused === previous || focused === next) && focused.disabled) {
      const opposite = focused === next ? previous : next
      const target = opposite.disabled ? $('close') : opposite
      target.focus({preventScroll:true})
    }
  }

  function inspect(row) {
    const index = pages.indexOf(row)
    if (index < 0 && row !== selected) return
    tiles.get(selected)?.removeAttribute('aria-current')
    selected = row
    tiles.get(row)?.setAttribute('aria-current','true')
    updatePosition(index)
    const card = row.card
    const title = element('h2','',card.name)
    title.id = 'cardTitle'
    const number = card.number ? '#' + card.number + (card.printed ? '/' + card.printed : '') : ''
    const subtitle = [card.setName,number,row.cardId].filter(Boolean).join(' · ')
    const fields = element('dl')
    const details = [
      ['Printing', (row.isFirstEdition ? '1st Edition · ' : '') + (row.printingType || 'Standard')],
      ['Language', languages.get(row.lang)],
      ['Condition', condition(row) || 'Unspecified'],
      ['Quantity', row.quantity],
      [source() + ' · each', '', 'unitPrice']
    ]
    if (row.isGraded && row.rawCondition) details.splice(3,0,['Raw condition',row.rawCondition])
    if (row.quantity > 1) details.push(['Estimated total','','rowTotal'])
    for (const [key,value, className] of details) {
      const line = element('div')
      line.append(element('dt','',key),element('dd',className,value))
      fields.append(line)
    }
    const status = element('p','quoteStatus')
    status.setAttribute('aria-live','polite')
    const tags = element('div','tags')
    for (const tag of row.variantTags) tags.append(element('span','',tag))
    tags.hidden = !row.variantTags.length
    const markets = element('div','markets')
    for (const [label,url] of marketplaceLinks(card.resolved ? card :
      {name:row.cardId,number:'',setName:''})) {
      const link = element('a','pill',label)
      link.append(icon('out'))
      link.href = url
      link.target = '_blank'
      link.rel = 'noopener noreferrer sponsored'
      markets.append(link)
    }
    $('detail').replaceChildren(artwork(row,true),title,element('p','',subtitle),fields,status,tags,markets)
    renderQuote(row)
    inspectPrices(row, currentView)
    if (!inspector.open) {
      if (small.matches) inspector.showModal()
      else inspector.show()
    }
    inspector.scrollTop = 0
  }

  function page(offset) {
    const index = pages.indexOf(selected)
    if (index < 0) return
    const row = pages[index + offset]
    if (!row) return
    const tile = ensureTile(row)
    inspect(row)
    if (!small.matches) tile?.scrollIntoView({block:'nearest'})
  }

  $('next').onclick = () => page(1)
  $('previous').onclick = () => page(-1)
  $('close').onclick = hideInspector
  inspector.oncancel = event => { event.preventDefault(); hideInspector() }
  small.addEventListener('change',() => {
    if (!selected) return
    inspector.close()
    inspect(selected)
  })
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') $('install').hidden = true
    if (!selected || $('sheet').open || event.altKey || event.ctrlKey || event.metaKey) return
    if (event.target.matches('input,select,textarea')) return
    if (event.key === 'Escape') hideInspector()
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault()
      page(event.key === 'ArrowLeft' ? -1 : 1)
    }
  })
  let start
  inspector.addEventListener('touchstart',event => {
    start = event.touches.length === 1 ? event.touches[0] : null
  },{passive:true})
  inspector.addEventListener('touchend',event => {
    if (!start || !event.changedTouches.length) return
    const dx = event.changedTouches[0].clientX - start.clientX
    const dy = event.changedTouches[0].clientY - start.clientY
    start = null
    if (Math.abs(dx) > Math.max(54, Math.abs(dy) * 1.6)) page(dx < 0 ? 1 : -1)
  },{passive:true})

  function downloadCSV() {
    const header = ['Card ID','Name','Number','Set ID','Set','Printing','1st Edition','Language',
      'Condition','Graded','Grade','Variant tags','Quantity','Source','Currency','Market price','Estimated value',
      'Metadata status','Price source','Price updated']
    // Bound the actual escaped UTF-8, including quote doubling and repeated
    // IDs, without joining the entire export into another large string.
    const encoder = new TextEncoder()
    const chunks = []
    let chunk = '\ufeff' + header.map(csvCell).join(',')
    let bytes = 0
    function flush() {
      const part = encoder.encode(chunk)
      bytes += part.byteLength
      if (bytes > MAX_CSV_BYTES) {
        notify('CSV exceeds 8 MiB. Filter the binder and export fewer rows.')
        return false
      }
      chunks.push(part)
      chunk = ''
      return true
    }
    for (const r of visible) {
      const card = r.card
      const status = !card.resolved ? 'Unresolved' : card.missing ? 'Live' : 'Catalog'
      chunk += '\r\n' + [r.cardId,card.name,card.number,card.setId,card.setName,r.printingType,r.isFirstEdition,r.lang,
        r.rawCondition,r.isGraded,r.gradeScoreTenths == null ? '' : (r.gradeScoreTenths/10).toFixed(1),
        JSON.stringify(r.variantTags),r.quantity,source(),currency,r.price,
        r.price == null ? '' : (r.quantity*r.price).toFixed(2),status,priceSource(r),priceDate(r)].map(csvCell).join(',')
      if (chunk.length >= 65536 && !flush()) return
    }
    if (!flush()) return
    const blob = new Blob(chunks,{type:'text/csv;charset=utf-8'})
    const anchor = element('a')
    anchor.href = URL.createObjectURL(blob)
    anchor.download = 'Miror-Binder-' + active.id + '-' + currency + '.csv'
    document.body.append(anchor)
    anchor.click()
    anchor.remove()
    setTimeout(() => URL.revokeObjectURL(anchor.href),30000)
  }

  async function copy(value,label) {
    try {
      await navigator.clipboard.writeText(value)
    } catch {
      const area = element('textarea')
      area.value = value
      area.style.position = 'fixed'
      area.style.top = '0'
      document.body.append(area)
      area.select()
      let ok = false
      try { ok = document.execCommand('copy') } catch { /* Offer manual copy below. */ }
      area.remove()
      if (!ok) {
        window.prompt('Copy ' + label,value)
        return
      }
    }
    notify(label + ' copied')
  }

  $('getApp').onclick = () => { $('install').hidden = !$('install').hidden }
  $('hideInstall').onclick = () => { $('install').hidden = true }
  $('openApp').onclick = () => {
    clearTimeout(installTimeout)
    installTimeout = setTimeout(() => {
      if (!document.hidden) $('install').hidden = false
    }, 1400)
  }
  document.addEventListener('visibilitychange',() => {
    if (document.hidden) clearTimeout(installTimeout)
  })
  $('copyLink').onclick = () => copy(currentView.shareLink,'Link')
  $('copyCode').onclick = () => copy(active.code,currentView.sigilCode ? 'Sigil' : 'Compatible Code')
  $('loader').onsubmit = event => {
    event.preventDefault()
    openCode($('code').value)
  }
  $('add').onclick = showLoader
  $('dismiss').onclick = () => $('sheet').close()
  $('sample').onclick = () => openCode(SAMPLE)
  $('export').onclick = downloadCSV
  $('clear').onclick = resetFilters
  $('search').oninput = refresh
  $('sortBy').onchange = () => { collapsed.clear(); refresh() }
  $('collapse').onclick = () => {
    const fold = !!pages.length
    collapsed.clear()
    if (fold) for (const group of groups) collapsed.add(group.key)
    drawGroups()
  }
  more.onclick = appendBatch
  Array.from($('filters').children).forEach((button,i) => {
    button.onclick = () => { filter = i; collapsed.clear(); refresh() }
  })
  for (const option of ['USD','EUR']) {
    $(option.toLowerCase()).onclick = () => {
      currency = option
      $('usd').setAttribute('aria-pressed',String(currency === 'USD'))
      $('eur').setAttribute('aria-pressed',String(currency === 'EUR'))
      refresh()
    }
  }

  function dots() {
    const canvas = $('mirorDots')
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const scale = Math.min(window.devicePixelRatio || 1,2)
    canvas.width = innerWidth * scale
    canvas.height = innerHeight * scale
    ctx.scale(scale,scale)
    ctx.fillStyle = '#fff'
    let seed = 917
    const rand = () => (seed = seed * 16807 % 2147483647) / 2147483647
    for (let i = 0; i < Math.max(44,innerHeight * innerWidth / 17000); i++) {
      ctx.globalAlpha = .06 + rand() * .17
      ctx.beginPath()
      ctx.arc(rand()*innerWidth,rand()*innerHeight,.65 + rand() * 1.15,0,Math.PI*2)
      ctx.fill()
    }
  }

  function initialize() {
    let last
    try {
      const saved = JSON.parse(sessionStorage.getItem(STORAGE))
      if (Array.isArray(saved?.binders)) {
        // Older tabs can contain either spelling. Merge equivalent codes
        // while preserving the selected tab's number.
        const unique = new Map()
        serial = Number.isSafeInteger(saved.serial) ? saved.serial : 0
        for (const tab of saved.binders) {
          if (typeof tab?.code !== 'string' || !Number.isSafeInteger(tab.id) || !Number.isSafeInteger(tab.count)) continue
          serial = Math.max(serial,tab.id)
          let code
          try { code = MirorSigil.toShareCode(tab.code) } catch { continue }
          if (!unique.has(code) || tab.id === saved.current) unique.set(code,{code,id:tab.id,count:tab.count})
        }
        binders = [...unique.values()]
        last = binders.find(b => b.id === saved.current) || binders[0]
      }
    } catch { /* Storage can be unavailable in private browsing. */ }
    // Use the viewer's canonical origin for its own route, including local
    // development. Pasted URLs always pass unchanged to the strict parser.
    const route = () => 'https://miror.dog' + location.pathname.replace(/^\/s\/index\.html$/, '/s/') +
      location.search + location.hash
    const incoming = location.hash || location.search || !/^\/s\/?(index\.html)?$/.test(location.pathname)
    if (incoming || last) openCode(incoming ? route() : last.code)
    window.addEventListener('hashchange',() => {
      if (location.hash) openCode(route())
    })
    catalog().then(data => {
      for (const cardId of ['sv4-199','sv10-231','sv3pt5-199']) {
        const card = cardIdentity(cardId,data)
        $('fan').append(artwork({card,lang:'en'},false,true))
      }
    }).catch(() => { $('fan').hidden = true })
    loadPriceSnapshot()
    dots()
    window.addEventListener('resize',dots,{passive:true})
  }
  initialize()
})()
