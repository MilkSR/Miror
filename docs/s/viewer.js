(() => {
  'use strict'
  const SAMPLE = 'Miror:ѠⱅͽዬկճᒂღⳛⴇቂⳎΐᛎዑጤᘆᒔⲡᔪⴶⴹቺύᗯᑳቴᐊሗႵⴾᖘጩᎨիΓⲌᑷⰩᐊӿᘾէήᗓⲣᓹᑠⰒцᒶᕮᏈኇᕀᐏᕴώⳗԮሀϨⰜᔆԃ'
  const languages = new Map([
    ['en','English'], ['fr','French'], ['es','Spanish'], ['de','German'],
    ['it','Italian'], ['pt-br','Portuguese (Brazil)'], ['ja','Japanese'], ['ko','Korean'],
    ['zhs','Chinese (Simplified)'], ['zht','Chinese (Traditional)']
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
  const firstTag = /^variant:(?:stamp|pricekey|edition|subtype):(?:1st-edition|first-edition|firstedition)(?:-?holofoil)?$/
  const setStamp = /^variant:stamp:(?:set-logo|\d+(?:st|nd|rd|th)-(?:anniversary|celebration))$/
  const firstEdition = entry => !!entry.isFirstEdition || !!entry.tags?.some(tag => firstTag.test(tag))
  function physicalKey(quote) {
    const attributes = quote.tags.filter(tag => !marketTag.test(tag) && !firstTag.test(tag))
    if (firstEdition(quote)) attributes.push('variant:stamp:1st-edition')
    return attributes.sort().join('|')
  }

  const typeOf = quote => quote.tags.find(tag => tag.startsWith('variant:type:'))
  const priceKeyOf = quote => quote.tags.find(tag => tag.startsWith('variant:pricekey:'))
  const productOf = quote => quote.tags.find(tag => tag.startsWith('variant:product:'))
  function splitIdentityAndFoils(quote) {
    const identity = [], foils = []
    for (const tag of quote.tags) {
      if (marketTag.test(tag) || firstTag.test(tag) || tag === 'variant:size:standard' ||
          tag === 'variant:subtype:unlimited' || tag.startsWith('variant:language:')) continue
      if (tag.startsWith('variant:foil:')) foils.push(tag)
      else identity.push(tag)
    }
    return [identity.sort().join('|'), foils.sort().join('|')]
  }
  const specialKey = quote => quote.tags.filter(tag => tag.startsWith('variant:size:') || tag === 'variant:stamp:staff').sort().join('|')
  function unsharedProductSubset(a, b) {
    const prodA = productOf(a), prodB = productOf(b)
    if (!prodA || prodA !== prodB) return false
    const typeA = typeOf(a)
    if (!typeA || typeA !== typeOf(b)) return false
    if (firstEdition(a) !== firstEdition(b) || specialKey(a) !== specialKey(b)) return false
    const keyA = priceKeyOf(a), keyB = priceKeyOf(b)
    if (keyA && keyB && keyA !== keyB) return false
    const attrsA = a.tags.filter(tag => !marketTag.test(tag) && !firstTag.test(tag) && tag !== 'variant:size:standard' && !tag.startsWith('variant:language:'))
    const attrsB = b.tags.filter(tag => !marketTag.test(tag) && !firstTag.test(tag) && tag !== 'variant:size:standard' && !tag.startsWith('variant:language:'))
    return attrsA.every(tag => attrsB.includes(tag)) || attrsB.every(tag => attrsA.includes(tag))
  }
  function compatibleProductSubset(a, b) {
    const prodA = productOf(a), prodB = productOf(b)
    if (!prodA || prodA !== prodB) return false
    if (!typeOf(a) || firstEdition(a) !== firstEdition(b)) return false
    const keyA = priceKeyOf(a), keyB = priceKeyOf(b)
    if (keyA && keyB && keyA !== keyB) return false
    const [idA, foilsA] = splitIdentityAndFoils(a)
    const [idB, foilsB] = splitIdentityAndFoils(b)
    if (idA !== idB) return false
    return foilsA === foilsB || !foilsA || !foilsB
  }

  // A market ID may cover both Holo and Reverse. A price key may cover
  // several foils. Match within the printing, foil, stamp and other attributes
  // first, using a product ID to distinguish otherwise identical variants.
  function mergeProducts(saved, incoming, replaceUnmatched = false) {
    if (!incoming.length) return replaceUnmatched ? [] : saved
    if (!saved.length) return incoming
    const remaining = new Set(incoming)
    const merged = saved.flatMap(old => {
      const key = physicalKey(old)
      const matches = incoming.filter(item => physicalKey(item) === key)
      const product = old.tags.find(tag => tag.startsWith('variant:product:'))
      const exact = matches.find(item => old.tags.every(tag => item.tags.includes(tag)))
      let next = exact || (product && matches.find(item => item.tags.includes(product)))
      if (!next && product) {
        const unshared = saved.filter(item => productOf(item) === product).length === 1 &&
          incoming.filter(item => productOf(item) === product).length === 1
        const matchFn = unshared ? unsharedProductSubset : compatibleProductSubset
        const subset = incoming.filter(item => remaining.has(item) && matchFn(old, item))
        if (subset.length === 1 && saved.filter(item => matchFn(item, subset[0])).length === 1) {
          next = subset[0]
        }
      }
      // A provider can change or omit an ID. Only an unambiguous physical
      // match can stand in for it.
      if (!next && key && matches.length === 1 && saved.filter(item => physicalKey(item) === key).length === 1) {
        next = matches[0]
      }
      if (!next || !remaining.delete(next)) return replaceUnmatched ? [] : [old]
      return [{...next, tags:[...new Set([...next.tags,...old.tags])]}]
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
      const replace = Boolean(fresh.daily && coversMarket(fresh, currency))
      merged.products[currency] = mergeProducts(saved, incoming, replace)
    }
    return merged
  }

  // Keep the date and source of the field that supplied the price.
  function fieldQuote(provider, key, currency) {
    const amount = key === 'p' ? provider.p?.[currency === 'USD' ? 0 : 1] : provider[key]
    if (!Number.isFinite(amount) || amount <= 0) return null
    return {price:amount / 100, key, metric:provider.metrics?.[key],
      daily:provider.daily, live:!!provider.updated && !provider.daily,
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
  function liveFallback(row, currency, dailyPrices) {
    const quote = priceQuote(row, row.card.livePrices, currency)
    if (!quote?.tags) return quote
    const product = productOf(quote)
    if (product) {
      const dailyList = dailyPrices.products[currency]
      const liveList = row.card.livePrices.products[currency]
      const dailySameId = dailyList.filter(v => productOf(v) === product)
      if (dailySameId.length === 1 && liveList.filter(v => productOf(v) === product).length === 1 &&
          unsharedProductSubset(dailySameId[0], quote)) return null
      if (dailyList.some(v => compatibleProductSubset(v, quote))) return null
    }
    if (currency !== 'USD') return quote
    const key = priceKeyOf(quote)
    const printing = aggregateTypes[usdFields.get(key?.split(':')[2])]?.[1]
    if (product && printing && !quote.tags.includes('variant:type:' + printing) &&
        dailyPrices.products.USD.some(v => v.tags.includes(product) && v.tags.includes(key) &&
          v.tags.includes('variant:type:' + printing))) return null
    return quote
  }

  function matchesPrinting(quote, type) {
    return quote.tags.some(tag => {
      if (!tag.startsWith('variant:type:')) return false
      if (type === 'reverse') return tag.includes('reverse')
      if (type === 'holo') return tag.includes('holo') && !tag.includes('reverse')
      return tag.includes('normal') || tag.includes('standard')
    })
  }

  // An explicitly requested finish is never a penalty. For automatic
  // estimates keep special products behind ordinary ones, even if cheaper.
  const staffOrOversized = 4
  function extraFinish(quote, requested) {
    let rank = 0
    for (const tag of quote.tags) {
      if (marketTag.test(tag) || firstTag.test(tag) || requested.includes(tag) ||
          tag.startsWith('variant:type:') || tag === 'variant:subtype:unlimited' ||
          tag === 'variant:size:standard') continue
      if (tag.startsWith('variant:size:') || tag === 'variant:stamp:staff') return staffOrOversized
      rank = Math.max(rank, setStamp.test(tag) ? 1 : tag.startsWith('variant:foil:') ? 2 : 3)
    }
    return rank
  }

  function ordinaryQuote(variants, requested, printing) {
    // Prefer the requested printing among equally plain products. Break
    // ties by source, then take the lowest valid price in that market.
    const current = v => !!(v.daily || v.live)
    const compare = (a,b) => extraFinish(a,requested) - extraFinish(b,requested) ||
      matchesPrinting(b,printing) - matchesPrinting(a,printing) ||
      current(b) - current(a) || a.price - b.price
    return variants.reduce((best,v) => !best || compare(v,best) < 0 ? v : best, null)
  }

  function estimate(quote, reason = 'Closest variant estimate') {
    return quote && {...quote, estimate:reason}
  }

  // A typed USD field can preserve a printing across a partial update.
  // A live aggregate that duplicates a detailed product is not independent.
  function printingField(sources, products, first, type) {
    for (const source of sources) {
      if (source.updated && !source.daily && products.length) continue
      for (const key of first ? 'Ff' : 'unlhr') {
        if (aggregateTypes[key][1] !== type || fieldCoveredByProduct(products,key)) continue
        const quote = fieldQuote(source,key,'USD')
        if (quote) return quote
      }
    }
    return null
  }

  // The USD fields identify printings. Cardmarket's base metrics and a
  // scalar product are shared estimates. Keep the date of the actual field.
  function aggregateEstimate(sources, currency, first, printing, products) {
    const keys = first ? (printing === 'holo' ? 'Ff' : 'fF') :
      printing === 'reverse' ? 'rhlnum' : printing === 'holo' ? 'lhrnum' : 'unlhrm'
    for (const source of sources) {
      if (!first) {
        const scalar = fieldQuote(source, 'p', currency)
        if (scalar) return scalar
      }
      for (const key of currency === 'EUR' ? (first ? '' : (printing === 'reverse' ? 'ATEate' : 'ateATE')) : keys) {
        if (own(aggregateTypes,key) && fieldCoveredByProduct(products,key)) continue
        const quote = fieldQuote(source,key,currency)
        if (!quote) continue
        return own(aggregateTypes,key) && aggregateTypes[key][1] !== printing ? estimate(quote) : quote
      }
    }
    return null
  }

  function priceQuote(entry, prices, currency) {
    const tags = (entry.tags || []).filter(t => t.startsWith('variant:') && !t.startsWith('variant:language:'))
    const market = tags.filter(t => marketTag.test(t))
    const attributes = tags.filter(t => !marketTag.test(t) && !firstTag.test(t))
    const first = firstEdition(entry)
    const printing = /rev/i.test(entry.printingType) ? 'reverse' :
      /^holo$/i.test(entry.printingType.trim()) ? 'holo' : 'normal'
    const typeTag = attributes.find(t => t.startsWith('variant:type:'))
    const sources = prices.baseline
      ? (prices.daily && coversMarket(prices.fresh, currency) ? [prices.fresh] : [prices.fresh, prices.baseline])
      : [prices]
    const products = marketProducts(prices, currency).filter(v => Number.isFinite(v.price) && v.price > 0)
    const same = products.filter(v => firstEdition(v) === first)
    const pick = variants => ordinaryQuote(variants, attributes, printing)
    const setMark = same[0]?.tags.find(tag => setStamp.test(tag) && same.every(v => v.tags.includes(tag)))
    const contains = v => attributes.every(tag => v.tags.includes(tag))

    // Product and price key are local to one market. A shared ID needs
    // the saved printing to distinguish its rows when there is no type tag.
    if (market.length) {
      const exact = same.filter(v => contains(v) && market.every(tag => v.tags.includes(tag)))
      const matching = typeTag ? exact : exact.filter(v => matchesPrinting(v,printing))
      if (matching.length) return pick(matching)
      if (exact.length) return estimate(pick(exact))
    }

    if (attributes.length) {
      const wanted = typeTag ? attributes : [...attributes,'variant:type:' + printing]
      const key = physicalKey({tags:wanted,isFirstEdition:first})
      const exact = same.filter(v => physicalKey(v) === key)
      if (exact.length) return pick(exact)

      // Automatic saves may omit Unlimited and a mark shared by the set.
      // Do not strip a requested stamp or confuse it with Staff or a promo.
      const omittedMark = wanted.includes(setMark) ? null : setMark
      const plainKey = tags => physicalKey({isFirstEdition:first, tags:tags.filter(tag =>
        tag !== 'variant:subtype:unlimited' && tag !== omittedMark)})
      const plain = plainKey(wanted)
      const equivalent = same.filter(v => plainKey(v.tags) === plain)
      if (equivalent.length) return pick(equivalent)

      // All saved attributes must be present. An additional Staff stamp
      // or a different card size is a last resort unless explicitly saved.
      const subset = pick(same.filter(contains))
      if (subset && extraFinish(subset, attributes) < staffOrOversized) return estimate(subset)
      if (!same.length && typeTag && attributes.length === 1) {
        const type = typeTag.slice('variant:type:'.length)
        if (type !== printing) {
          const field = currency === 'USD'
            ? printingField(sources,products,first,type)
            : aggregateEstimate(sources,currency,first,type,products)
          if (field) return estimate(field)
        }
      }
    }

    // Prefer a matching printing even if its only finish is a foil.
    const matched = ordinaryQuote(same.filter(v => matchesPrinting(v,printing)), [], printing)
    const asPrinting = quote => tags.length ? estimate(quote) : quote
    if (matched) {
      const finish = extraFinish(matched, [])
      if (!finish || (finish === 1 && setMark)) return asPrinting(matched)
      if (finish < staffOrOversized) return estimate(matched)
    }
    if (!first && !products.length) {
      const shared = fieldQuote(sources[0],'p',currency)
      if (shared) return asPrinting(shared)
    }

    // A partial refresh supplying only another printing does not invalidate
    // the shared catalog price for the requested printing.
    if (!first && !matched && same.length && prices.baseline && !prices.baseline.products[currency].length && !prices.daily && !coversMarket(prices.fresh, currency)) {
      const shared = fieldQuote(prices.baseline,'p',currency) ||
        (currency === 'EUR' && aggregateEstimate([prices.baseline],currency,false,printing,[]))
      if (shared) return asPrinting(shared)
    }

    if (currency === 'USD' && !same.length) {
      const field = printingField(sources,products,first,printing)
      if (field) return asPrinting(field)
    }

    // Like the collection estimate, keep a price even for an unavailable
    // printing. Only use another edition when this market has no alternative.
    if (same.length) return estimate(ordinaryQuote(same, [], printing))
    const aggregate = aggregateEstimate(sources,currency,first,printing,products)
    if (aggregate) return asPrinting(aggregate)
    const other = ordinaryQuote(products, [], printing) ||
      aggregateEstimate(sources,currency,!first,printing,products)
    return estimate(other, 'Edition unconfirmed · Closest variant estimate')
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
      if (Number.isFinite(value) && value > 0 && value < limit) return {price:value, metric:key}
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
      const quote = metric(data, usdMetrics) || metric(data, usdAsks, 10000)
      if (quote) quotes.set(name.toLowerCase(), {...quote, product:data.productId ?? data.idProduct})
    }
    return quotes
  }

  function cardmarketQuote(source, type, hasNormal = false, isShared = true) {
    if (!source || (source.unit && source.unit !== 'EUR')) return null
    if (type == null) return metric(source, eurMetrics)
    const useHolo = type === 'reverse' || (type === 'holo' && hasNormal)
    const suffixes = useHolo ? ['-holo',''] : ['','-holo']
    const fields = useHolo && type === 'reverse' && !isShared
      ? eurMetrics.flatMap(key => suffixes.map(suffix => key + suffix))
      : suffixes.flatMap(suffix => eurMetrics.map(key => key + suffix))
    return metric(source, fields)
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
    const prices = {updated, products, metrics:{}}
    function addField(field, quote) {
      if (prices[field] != null) return
      prices[field] = quote.price * 100
      prices.metrics[field] = quote.metric
    }
    const aggregate = tcgPlayerQuotes(usd)
    // Kotlin falls back to the first normalized market when none of the
    // preferred keys exists, including new marketplace-specific printings.
    const ordered = [...usdOrder,...[...aggregate.keys()].sort()]
    for (const key of ordered) {
      const field = usdFields.get(key)
      if (field && aggregate.has(key)) addField(field,aggregate.get(key))
    }
    if (aggregate.size && ![...aggregate.keys()].some(key => usdFields.has(key))) {
      addField('m',aggregate.get(ordered.find(key => aggregate.has(key))))
    }
    const baseMarket = cardmarketQuote(eur)
    if (baseMarket) addField('a', baseMarket)
    const holoMarket = eur && (!eur.unit || eur.unit === 'EUR') ? metric(eur, eurMetrics.map(k => k + '-holo')) : null
    if (holoMarket) addField('A', holoMarket)

    const details = data.variants_detailed
    if (!Array.isArray(details)) return prices
    // A shared product ID needs a price key for the actual printing. A
    // distinct product (e.g. Master Ball) can use a different market key.
    const eurPlainNormal = new Set()
    const eurReverse = new Set()
    const eurNonReverse = new Set()
    for (const detail of details) {
      const rawCmId = detail?.pricing?.cardmarket?.idProduct ?? detail?.thirdParty?.cardmarket
      if (rawCmId == null || !String(rawCmId).trim()) continue
      const key = tagPart(rawCmId)
      const kind = String(detail.type || '').toLowerCase()
      if (kind === 'reverse') eurReverse.add(key)
      else {
        eurNonReverse.add(key)
        if (kind === 'normal' && !productTags(detail).some(t => t.startsWith('variant:stamp:'))) eurPlainNormal.add(key)
      }
    }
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
        const {price,metric,product} = quotes.get(key)
        const attributes = [...tags,'variant:pricekey:' + tagPart(key)]
        const rawTcgId = product ?? tcg?.productId ?? tcg?.idProduct ?? detail?.thirdParty?.tcgplayer
        const id = rawTcgId != null ? tagPart(rawTcgId) : ''
        if (id) {
          attributes.push('variant:product:' + id)
          printingKeys.add(id + ':' + type)
        }
        offers.push({id, type, key, quote:{price, metric, tags:attributes, live:true, updated:updatedDate(tcg) || updated.USD}})
      }
      const cm = detail.pricing.cardmarket
      const rawCmId = cm?.idProduct ?? detail?.thirdParty?.cardmarket
      const cmId = rawCmId != null ? tagPart(rawCmId) : ''
      const quote = cardmarketQuote(
        cm,
        type,
        Boolean(cmId && eurPlainNormal.has(cmId) && !eurReverse.has(cmId)),
        Boolean(!cmId || eurNonReverse.has(cmId)),
      )
      if (quote) {
        const attributes = tags.slice()
        if (cmId) attributes.push('variant:product:' + cmId)
        products.EUR.push({...quote, tags:attributes, live:true, updated:updatedDate(cm) || updated.EUR})
      }
    }
    for (const {id, type, key, quote} of offers) {
      const printing = aggregateTypes[usdFields.get(key)]?.[1]
      if (id && printing && type !== printing && printingKeys.has(id + ':' + printing)) continue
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
  let evidenceVersion = 0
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
  async function checkAfterRender(view, attempt, force = false) {
    if (view.signal.aborted) return
    if ((force || !recentlyChecked()) && !await checkForUpgrade()) {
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
    scheduleCompaction(view)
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
      [...(usd ? 'nuhlrfFm' : 'ateATE')].some(key => prices[key] > 0))
  }

  function dailyMarket(card, currency) {
    if (coversMarket(card.dailyPrices?.fresh, currency)) return card.dailyPrices
    if (coversMarket(card.previousPrices?.fresh, currency)) return card.previousPrices
    return null
  }

  // Keep the bundled market (and its date) if a later snapshot drops it.
  function mergeCardPrices(card) {
    const data = priceSnapshot && own(priceSnapshot.cards, card.cardId)
    card.dailyPrices = data ? mergePrices(card.prices, {...data, daily:true, updated:priceSnapshot.updated}) : null
    const previous = priceSnapshot?.omitted?.get(card.cardId)
    card.previousPrices = previous ? mergePrices(card.prices, previous) : null
    card.merged = card.livePrices ? mergePrices(card.prices, card.livePrices) : null
  }

  const transientStatus = status => status === 408 || status === 429 || status >= 500

  const PRICE_CACHE = 'miror-prices-v1'
  let lastPriceCheckAt = 0
  let priceRefreshInFlight = null

  function snapshotEqual(a, b) {
    if (!a || !b) return false
    if (a.contentVersion !== b.contentVersion || a.updated.USD !== b.updated.USD || a.updated.EUR !== b.updated.EUR) {
      return false
    }
    if (a.fx?.updated !== b.fx?.updated) return false
    if (a.generatedAt !== b.generatedAt || a.revision !== b.revision) return false
    if (a.sources && b.sources) {
      return a.sources.tcgcsvUpdated === b.sources.tcgcsvUpdated &&
        a.sources.cardmarketCreatedAt === b.sources.cardmarketCreatedAt &&
        a.sources.tcgdexCommit === b.sources.tcgdexCommit
    }
    return true
  }

  function isFresherOrEqual(next, current) {
    if (!current) return true
    if (next.updated.USD < current.updated.USD || next.updated.EUR < current.updated.EUR) return false
    if (Number.isInteger(current.contentVersion) && current.contentVersion > 0 &&
        Number.isInteger(next.contentVersion) && next.contentVersion < current.contentVersion) {
      return false
    }
    if (next.updated.USD === current.updated.USD && next.updated.EUR === current.updated.EUR &&
        next.contentVersion === current.contentVersion && Number.isFinite(Date.parse(current.generatedAt))) {
      return Date.parse(next.generatedAt) >= Date.parse(current.generatedAt)
    }
    return true
  }

  async function readCachedPriceSnapshot(url) {
    if (typeof caches === 'undefined') return null
    try {
      const cache = await caches.open(PRICE_CACHE)
      const hit = await cache.match(url)
      if (!hit) return null
      const cached = await hit.json()
      return validPriceSnapshot(cached) ? cached : null
    } catch {
      return null
    }
  }

  function writeCachedPriceSnapshot(url, response) {
    if (typeof caches === 'undefined' || !response) return
    try {
      caches.open(PRICE_CACHE).then(cache => cache.put(url, response)).catch(() => {})
    } catch { /* Cache API can be unavailable in private browsing. */ }
  }

  async function fetchPriceSnapshot(url, attempts, cacheResult = false) {
    const delivery = globalThis.MirorDualOrigin
    if (cacheResult && delivery) {
      let snapshot
      const urls = [
        ...(delivery.buildPerGamePriceUrls ? delivery.buildPerGamePriceUrls('pokemon') : []),
        ...delivery.buildPricesV2Urls(), delivery.buildPriceUrls()[0], url
      ]
      const result = await delivery.fetchJsonWithFallback(urls, {
        validate(data) {
          snapshot = MirorCurrency.viewerSnapshot(data, priceSnapshot)
          return validPriceSnapshot(snapshot) && isFresherOrEqual(snapshot, priceSnapshot)
        }
      })
      if (!result) return null
      // Cache just this viewer's rows and FX, using the existing offline key across upgrades.
      if (!snapshotEqual(snapshot, priceSnapshot) && typeof caches !== 'undefined') writeCachedPriceSnapshot(url, new Response(JSON.stringify(snapshot)))
      return snapshot
    }
    for (let attempt = 0; attempt < attempts; attempt++) {
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 15000)
      try {
        // Keep this CORS-simple (no manual If-None-Match); the browser HTTP
        // cache revalidates natively without triggering a 403 OPTIONS preflight.
        const response = await fetch(url, {signal:controller.signal, cache:'no-cache', credentials:'omit'})
        if (!response.ok) {
          if (transientStatus(response.status)) continue
          break
        }
        const clone = cacheResult ? response.clone() : null
        const next = MirorCurrency.viewerSnapshot(await response.json(), priceSnapshot)
        if (!validPriceSnapshot(next)) return null
        if (clone && !snapshotEqual(next, priceSnapshot) && isFresherOrEqual(next, priceSnapshot)) writeCachedPriceSnapshot(url, clone)
        return next
      } catch (error) {
        if (error instanceof SyntaxError) break
      } finally {
        clearTimeout(timer)
      }
    }
    return null
  }

  function applyPriceSnapshot(snapshot) {
    const omitted = new Map()
    if (priceSnapshot && snapshot) {
      for (const [id, data] of Object.entries(priceSnapshot.cards)) {
        const next = own(snapshot.cards,id)
        if (['USD','EUR'].some(c => coversMarket(data,c) && !coversMarket(next,c))) {
          omitted.set(id,{...data, daily:true, updated:priceSnapshot.updated})
        }
      }
    }
    priceSnapshot = snapshot && {...snapshot, omitted}
    updateMarketHint()
    evidenceVersion++
    if (!currentView) return
    if (priceSnapshot) for (const card of currentView.identities.values()) mergeCardPrices(card)
    if (priceSnapshot || rows.some(row => row.price == null)) patchPrices()
    if (priceSnapshot) scheduleCompaction(currentView)
  }

  function refreshPriceSnapshot() {
    const primary = sources.pricesUpgrade || pricesURL
    if (!primary) return Promise.resolve(null)
    if (priceRefreshInFlight) return priceRefreshInFlight
    priceRefreshInFlight = (async () => {
      const next = await fetchPriceSnapshot(primary, 2, true)
      lastPriceCheckAt = Date.now()
      if (next && (!priceSnapshot || (!snapshotEqual(next, priceSnapshot) && isFresherOrEqual(next, priceSnapshot)))) {
        applyPriceSnapshot(next)
      }
      return next
    })().finally(() => {
      priceRefreshInFlight = null
    })
    return priceRefreshInFlight
  }

  async function loadPriceSnapshot() {
    const primary = sources.pricesUpgrade || pricesURL
    const fallback = sources.pricesUpgrade ? pricesURL : null
    if (!primary) return
    const cached = await readCachedPriceSnapshot(primary)
    if (cached) {
      snapshotPending = false
      applyPriceSnapshot(cached)
    }
    const next = await fetchPriceSnapshot(primary, 2, true)
    lastPriceCheckAt = Date.now()
    if (next) {
      snapshotPending = false
      if (!priceSnapshot || (!snapshotEqual(next, priceSnapshot) && isFresherOrEqual(next, priceSnapshot))) {
        applyPriceSnapshot(next)
      }
      return
    }
    if (fallback) {
      const local = await fetchPriceSnapshot(fallback, 1, false)
      snapshotPending = false
      if (local && !snapshotEqual(local, priceSnapshot) && isFresherOrEqual(local, priceSnapshot)) applyPriceSnapshot(local)
      else if (!priceSnapshot) applyPriceSnapshot(null)
    } else {
      snapshotPending = false
      if (!priceSnapshot) applyPriceSnapshot(null)
    }
  }

  function validCatalog(next) {
    const string = value => typeof value === 'string'
    if (!Number.isSafeInteger(next?.contentVersion) || next.contentVersion < 1 ||
        !record(next.cards) || !record(next.sets) || !record(next.setIdMap) ||
        !Object.keys(next.sets).length || !Object.keys(next.setIdMap).length ||
        next.priceScale !== 100 || !record(next.priceKeys) ||
        !['USD','EUR'].every(k => record(next.priceKeys[k]) && Object.keys(next.priceKeys[k]).length &&
          Object.values(next.priceKeys[k]).every(string)) ||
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
        Number.isSafeInteger(c[3]) && image(c[4]) && image(c[5]) && validPriceData(c[6]))
  }

  async function newerCatalog() {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch(sources.upgrade, {signal:controller.signal, cache:'no-cache', credentials:'omit'})
      if (!response.ok) return false
      const next = await response.json()
      if (!validCatalog(next)) return false
      if (next.contentVersion <= db.contentVersion) return true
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
      evidenceVersion++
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
    if (!loading) loading = (async () => {
      const delivery = globalThis.MirorDualOrigin
      if (delivery?.buildCatalogUrls && delivery.fetchJsonWithFallback) {
        const urls = delivery.buildCatalogUrls(delivery.DEFAULT_ORIGINS, catalogURL)
        const result = await delivery.fetchJsonWithFallback(urls, {
          attemptsPerOrigin: 2, timeoutMs: 12000, cache: 'default', validate: validCatalog
        })
        if (!result) throw Error('catalog')
        return result.data
      }
      const response = await fetch(catalogURL)
      if (!response.ok) throw Error('catalog')
      const next = await response.json()
      if (!validCatalog(next)) throw Error('catalog')
      return next
    })()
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

  // One 429 or 5xx pauses every TCGdex request from this page, not just the
  // current card. Bundled prices and catalog art keep the binder usable.
  let tcgdexPausedUntil = 0
  const tcgdexPaused = () => Date.now() < tcgdexPausedUntil
  function noteTcgdexStatus(response) {
    if (response.status !== 429 && response.status < 500) return
    const retry = Number(response.headers.get('Retry-After'))
    tcgdexPausedUntil = Date.now() + 1000 * Math.min(Math.max(Number.isFinite(retry) ? retry : 0, 60), 900)
  }

  const priceRequests = new Map()
  async function fetchPrices(id) {
    await acquireSlot(priceQueue)
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 12000)
    try {
      if (tcgdexPaused()) return null
      const remote = priceRemoteId(id, db.setIdMap)
      if (!remote || remote === '.' || remote === '..' || remote.length > 512) return null
      const url = 'https://api.tcgdex.net/v2/en/cards/' + encodeURIComponent(remote)
      const response = await fetch(url, {signal:controller.signal, credentials:'omit', cache:'no-store'})
      noteTcgdexStatus(response)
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
  const tcgdexLang = l => ({zhs:'zh-cn', zht:'zh-tw'})[l] || l
  async function lookup(cardId, lang, signal) {
    await acquireSlot(lookupQueue)
    const controller = new AbortController()
    const abort = () => controller.abort()
    signal?.addEventListener('abort', abort, {once:true})
    const timeout = setTimeout(abort, 20000)
    try {
      if (signal?.aborted || tcgdexPaused()) return null
      const preferred = priceRemoteId(cardId, db.setIdMap)
      const candidates = new Set([preferred, ...candidateRemoteCardIds(cardId, db.setIdMap)])
      let searched = 0
      for (const remote of candidates) {
        if (!remote || remote === '.' || remote === '..' || remote.length > 512) continue
        if (tcgdexPaused()) return null
        const url = 'https://api.tcgdex.net/v2/' + tcgdexLang(lang) + '/cards/' + encodeURIComponent(remote)
        const response = await fetch(url, {signal:controller.signal, credentials:'omit'})
        noteTcgdexStatus(response)
        searched++
        if (response.status === 404) continue
        if (!response.ok) return null
        const data = await response.json()
        if (data.id != null && String(data.id).toLowerCase() !== remote.toLowerCase()) continue
        const art = imageBase(data.image)
        // A matching record can lack localized art (e.g. 30th-c-009).
        // Cache the match and let artwork use the catalog image.
        if (!art && !data.name) continue
        return {art, data}
      }
      // Every candidate answered 404 (or returned no usable record).
      if (searched) return MISS
    } catch {
      // Offline, unavailable or rate-limited. Keep the bundled art or the ID tile.
    } finally {
      clearTimeout(timeout)
      signal?.removeEventListener('abort', abort)
      releaseSlot()
    }
    return null
  }

  // Definitive misses (e.g. no localized print) are remembered for this page,
  // so scrolling back never repeats their lookup. Network errors are not
  // misses and stay retryable.
  const MISS = Symbol('miss')
  const misses = new Set()
  function cachedLookup(id, lang, view) {
    if (id.length > 512 || view?.signal.aborted) return null
    const key = lang + ':' + id
    if (live.has(key)) return live.get(key)
    if (misses.has(key)) return null
    // Never attach a new binder to a request owned by a closed binder.
    if (view?.requests.has(key)) return view.requests.get(key)
    const request = lookup(id, lang, view?.signal).then(found => {
      view?.requests.delete(key)
      if (found === MISS) {
        misses.add(key)
        if (misses.size > 8192) misses.delete(misses.values().next().value)
        return null
      }
      const result = found
      if (result && !view?.signal.aborted) {
        live.set(key, result)
        if (live.size > 1024) live.delete(live.keys().next().value)
      }
      return result
    })
    view?.requests.set(key, request)
    return request
  }

  // Only images and localized art are lazy. Card metadata comes from the catalog.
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
    if (primary && !isTcgDexAsset(primary)) return ''
    const dash = card.cardId.indexOf('-')
    const rawNum = String(card.number || (dash >= 0 ? card.cardId.slice(dash + 1) : '')).trim()
    const num = rawNum.replace(/^0+(?=\d)/, '')
    if (!num || !card.setId) return ''
    let ptcgId = ''
    if (card.setId === '30th') ptcgId = 'me55-' + num
    else if (card.setId === '30thc') ptcgId = own(classic30th, num) ? 'me55c-' + classic30th[num] : ''
    else if (card.setId === 'basep' && num === '54') ptcgId = 'miscp-1'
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

  function artwork({card, lang}, high = false) {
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
    if (images && !high) {
      pending.set(frame,start)
      images.observe(frame)
    } else queueMicrotask(start)
    return frame
  }

  // Session tabs contain encoded frames. Keep draft frames out of the released viewer.
  const STORAGE = 'miror.sigil.binders.v12'
  let handledURL = location.href
  let currentView = null
  let binders = [], active = null, serial = 0
  let rows = [], visible = [], groups = [], pages = []
  let filter = 0, currency = 'USD', selected = null
  let toastTimeout, installTimeout
  const display = $('displayCurrency')
  for (const iso of MirorCurrency.currencies) display.add(new Option(iso, iso))
  try {
    const saved = localStorage.getItem('miror.displayCurrency')
    if (MirorCurrency.currencies.includes(saved)) display.value = saved
    if (localStorage.getItem('miror.market') === 'EUR') currency = 'EUR'
  } catch { /* Storage may be unavailable. */ }
  const money = value => MirorCurrency.format(value, currency, display.value, priceSnapshot?.fx)
  function updateMarketHint() {
    $('usd').setAttribute('aria-pressed',String(currency === 'USD'))
    $('eur').setAttribute('aria-pressed',String(currency === 'EUR'))
    const day = priceSnapshot?.fx?.updated
    $('marketHint').textContent = source() + ' (' + currency + ')' +
      (display.value === 'auto' || currency === display.value ? '' : day ? ' · ECB ' + day : ' · Bundled rates')
  }
  const pendingPrice = row => row.price == null && snapshotPending
  const formatPrice = (row, quantity = 1) => row.price != null ? money(row.price * quantity) :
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

  function persist(updateRoute = true) {
    try {
      const saved = binders.map(({sourceCode,code,shareCode,aliases,key,id,count}) =>
        ({sourceCode,code,shareCode,aliases,key,id,count}))
      sessionStorage.setItem(STORAGE, JSON.stringify({binders:saved, current:active?.id ?? null, serial}))
    } catch {
      notify('Session storage unavailable. Keep this page open to switch binders.')
    }
    if (!updateRoute) return
    try {
      const target = active ? new URL(active.shareLink) : null
      const route = target ? target.pathname + target.search + target.hash : '/s/'
      if (new URL(route,location.href).href !== location.href) history.replaceState(null,'',route)
      handledURL = location.href
    } catch {
      notify('Use Copy Link to share this binder.')
    }
  }

  // Legacy streams for the same rows can differ across platforms. Hash the
  // canonical decoded fields locally so those spellings share a tab too.
  async function shareKey({metadata, entries, extensions}) {
    if (extensions?.length || !globalThis.crypto?.subtle) return null
    const input = new TextEncoder().encode(JSON.stringify([metadata,entries]))
    const hash = await crypto.subtle.digest('SHA-256',input)
    return btoa(String.fromCharCode(...new Uint8Array(hash)))
  }

  // Prefer the richer original when two verified links identify the same binder.
  const tagCount = decoded => decoded.entries.reduce((n, row) => n + row.variantTags.length, 0)

  function findBinder(incoming, key) {
    const code = incoming.shareCode
    const match = binder => binder.sourceCode === code || binder.code === code || (key && key === binder.key)
    if (active && match(active)) return active
    // A retired compact alias can have different prices now. Revalidate
    // it as a separate input, unless it supplies a richer original.
    return binders.find(match) || binders.find(binder => binder.aliases.includes(code) &&
      (binder.tagCount == null || tagCount(incoming) > binder.tagCount))
  }

  async function binderSource(binder, incoming) {
    const code = binder.sourceCode || binder.code
    let source = code === incoming?.shareCode ? incoming :
      code === currentView?.decoded.shareCode ? currentView.decoded : await MirorSigil.decodeShare(code)
    // The old storage format saved the original only as a transport alias.
    if (!binder.sourceCode) {
      for (const alias of binder.aliases) {
        try {
          const candidate = await MirorSigil.decodeShare(alias)
          checkExpandedText(candidate.entries)
          if (tagCount(candidate) > tagCount(source)) source = candidate
        } catch { /* Ignore an unreadable legacy alias. */ }
      }
    }
    if (incoming && tagCount(incoming) > tagCount(source)) source = incoming
    checkExpandedText(source.entries)
    return source
  }

  function setShare(binder, decoded, key) {
    // The codec emits the same versioned ASCII fragment for every input format.
    const {shareCode, shareLink} = decoded
    if (binder.code !== shareCode) {
      binder.aliases = [...new Set([binder.code,...binder.aliases])].filter(c => c !== shareCode)
    }
    Object.assign(binder,{code:shareCode, shareCode, shareLink, key})
  }

  function publishShare() {
    $('openApp').setAttribute('href','miror://s#' + active.shareCode)
    persist()
  }

  // Compare only transports revalidated against the same evidence. A past
  // alias may no longer be safe after a provider adds a competing product.
  function mergeTabs() {
    const unique = new Map()
    for (const binder of [...binders]) {
      if (binder.validated !== evidenceVersion) continue
      const key = binder.key || binder.code
      const first = unique.get(key)
      if (!first) {
        unique.set(key,binder)
        continue
      }
      const keep = binder === active ? binder : first
      const drop = keep === first ? binder : first
      if (drop.tagCount > keep.tagCount) {
        keep.sourceCode = drop.sourceCode
        keep.tagCount = drop.tagCount
      }
      keep.aliases = [...new Set([...keep.aliases,drop.code,...drop.aliases])].filter(c => c !== keep.code)
      keep.id = first.id
      binders.splice(binders.indexOf(drop),1)
      unique.set(key,keep)
    }
  }

  // A background original can become equivalent to the visible lean tab.
  // Keep its live card objects, filters and any unambiguous selection.
  function restoreRows(view, source) {
    view.decoded = source
    rows = source.entries.map(entry => physicalRow(entry,view.identities.get(entry.cardId)))
    if (selected) {
      const matches = rows.filter(row => row.card === selected.card && row.quantity === selected.quantity &&
        row.rawCondition === selected.rawCondition && row.isGraded === selected.isGraded &&
        row.gradeScoreTenths === selected.gradeScoreTenths && row.isFirstEdition === selected.isFirstEdition &&
        selected.tags.every(tag => row.tags.includes(tag)))
      if (matches.length === 1) selected = matches[0]
      else hideInspector()
    }
    refreshMetadata()
    scheduleCompaction(view)
  }

  // Reuse live evidence for overlapping cards. Other background IDs need
  // catalog and snapshot data only, without a search index for every row.
  function backgroundIdentities(entries, view) {
    const identities = new Map()
    for (const {cardId} of entries) {
      if (identities.has(cardId)) continue
      let card = view.identities.get(cardId)
      if (!card) {
        card = cardIdentity(cardId,db)
        mergeCardPrices(card)
      }
      identities.set(cardId,card)
    }
    return identities
  }

  // Only the active binder owns live requests and UI state. Decode inactive
  // sources on demand once per catalog/snapshot revision, without fetching.
  function scheduleCompaction(view, delay = 0) {
    if (view.signal.aborted || view !== currentView) return
    const revision = ++view.revision
    const current = () => !view.signal.aborted && view === currentView && view.revision === revision &&
      active && !$('collection').hidden
    clearTimeout(view.timer)
    view.timer = setTimeout(async () => {
      if (!current()) return
      let changed = false
      for (const binder of [active,...binders.filter(b => b !== active)]) {
        if (binder !== active && binder.validated === evidenceVersion) continue
        try {
          const source = binder === active ? view.decoded : await binderSource(binder)
          if (!current()) return
          const identities = binder === active ? view.identities : backgroundIdentities(source.entries,view)
          const resolve = shareResolver(identities, !!priceSnapshot)
          const next = await MirorSigil.compactShare(source,resolve,binder === active ? view.best : source)
          if (!current()) return
          const key = next.shareCode === binder.code && binder.key ? binder.key : await shareKey(next)
          if (!current()) return
          if (!binders.includes(binder)) continue
          if (!binder.sourceCode) {
            binder.sourceCode = source.shareCode
            changed = true
          }
          binder.tagCount = tagCount(source)
          binder.validated = evidenceVersion
          if (next.shareCode === binder.code && key === binder.key) continue
          if (binder === active && key && key === binder.key && next.shareCode.length >= view.best.shareCode.length) continue
          setShare(binder,next,key)
          if (binder === active) {
            view.best = next
            publishShare()
          } else changed = true
        } catch {
          // A failed optional re-encode must not block the other binders.
          if (!current()) return
        }
      }
      const count = binders.length
      mergeTabs()
      if (count !== binders.length) {
        $('title').textContent = 'Binder ' + active.id
        drawTabs()
      }
      if (changed || count !== binders.length) persist(false)
      if (active.sourceCode !== view.decoded.shareCode) {
        const source = await binderSource(active)
        if (current()) restoreRows(view,source)
      }
    },delay)
  }

  function drawTabs() {
    const nav = $('tabs')
    nav.replaceChildren()
    for (const binder of binders) {
      const tab = element('div',binder === active ? 'tab active' : 'tab')
      const title = 'Binder ' + binder.id
      const select = element('button','',title + ' · ' + countLabel(binder.count))
      select.setAttribute('aria-current', String(binder === active))
      select.onclick = () => { if (binder !== active) openCode(binder.code,binder) }
      const close = element('button','circle')
      close.setAttribute('aria-label','Close ' + title)
      close.append(icon('cross'))
      close.onclick = () => removeBinder(binder)
      tab.append(select,close)
      nav.append(tab)
    }
    const add = element('button','plain','+ Add Binder')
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
    operation++
    setLoading(false)
    currentView?.controller.abort()
    currentView = null
    active = null
    if ($('sheet').open) $('sheet').close()
    rows = visible = pages = groups = []
    hideInspector()
    if (images) images.disconnect()
    $('homeForm').append($('loader'))
    $('welcome').hidden = false
    $('collection').hidden = $('add').hidden = true
    tiles.clear()
    $('sections').replaceChildren()
    $('tabs').replaceChildren()
    $('openApp').removeAttribute('href')
    clearOpening()
    dots()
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
    if (current && binders.length) {
      const next = binders[Math.min(index,binders.length-1)]
      openCode(next.code,next)
    }
    else drawTabs()
  }

  let operation = 0
  function setLoading(busy) {
    $('sample').disabled = $('submit').disabled = busy
    $('submit').firstChild.textContent = busy ? 'Loading… ' : 'View '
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

  async function openCode(input, target) {
    const token = ++operation
    $('loadError').textContent = ''
    setLoading(true)
    try {
      const [incoming] = await Promise.all([MirorSigil.decodeShare(input), catalog()])
      if (token !== operation) return
      checkExpandedText(incoming.entries)
      const key = await shareKey(incoming)
      if (token !== operation) return
      const {shareCode:code} = incoming
      let binder = target || findBinder(incoming,key)
      const decoded = binder ? await binderSource(binder,incoming) : incoming
      if (token !== operation || (binder && !binders.includes(binder))) return
      if (binder && binder === active && decoded.shareCode === currentView.decoded.shareCode) {
        if ($('sheet').open) $('sheet').close()
        $('code').value = ''
        if (key && key === binder.key && incoming.shareCode.length < currentView.best.shareCode.length) {
          currentView.best = incoming
          setShare(binder,incoming,key)
          publishShare()
          scheduleCompaction(currentView)
        } else persist()
        return
      }
      const checkNow = decoded.metadata.catalogAssetVersion > db.contentVersion ||
        decoded.entries.some(entry => !own(db.cards, entry.cardId))
      const catalogData = db
      const {items, identities} = buildRows(decoded.entries, catalogData)
      if (priceSnapshot) for (const card of identities.values()) mergeCardPrices(card)
      if (!binder) {
        binder = {code,aliases:[],id:++serial}
        binders.push(binder)
      }
      binder.sourceCode = decoded.shareCode
      binder.tagCount = tagCount(decoded)
      binder.count = total(items)
      binder.validated = null
      currentView?.controller.abort()
      const controller = new AbortController()
      const view = {controller, signal:controller.signal, identities, requests:new Map(), catalog:catalogData,
        decoded, best:incoming, revision:0}
      view.signal.addEventListener('abort', () => clearTimeout(view.timer), {once:true})
      currentView = view
      active = binder
      rows = items
      hideInspector()
      if ($('sheet').open) $('sheet').close()
      $('code').value = ''
      $('welcome').hidden = true
      $('collection').hidden = $('add').hidden = false
      $('title').textContent = 'Binder ' + active.id
      clearOpening()
      dots()
      updateStats()
      setShare(binder,incoming,key)
      publishShare()
      drawTabs()
      $('sortBy').value = 'set'
      resetFilters()
      window.scrollTo(0,0)
      scheduleCompaction(view)
      // Never block the first render on a remote catalog upgrade.
      if (checkNow) checkAfterRender(view,0,true)
      else requestAnimationFrame(() => scheduleCheck(view,0))
    } catch (error) {
      if (token !== operation) return
      clearOpening()
      if (!active) dots()
      if (active && !$('sheet').open) showLoader()
      const reason = (error.message || 'Invalid code').replace(/[.!]+$/, '')
      $('loadError').textContent = reason.slice(0,200) +
        (error instanceof RangeError || /^(Incomplete|Corrupted|This browser) /.test(reason) ? '.' :
          '. Check that you pasted the entire link or code.')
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
    const {livePrices, merged, prices} = row.card
    const daily = dailyMarket(row.card,currency)
    if (!daily) return priceQuote(row, merged || prices, currency)
    const quote = priceQuote(row, daily, currency)
    const liveDate = livePrices?.updated?.[currency]
    const dailyDate = daily.fresh?.updated?.[currency]
    if (livePrices && liveDate && (!dailyDate || liveDate > dailyDate)) {
      const newer = priceQuote(row, livePrices, currency)
      if (newer && (!quote || !newer.estimate || quote.estimate)) return newer
    }
    if (livePrices && (!quote || quote.estimate)) {
      const live = liveFallback(row, currency, daily)
      if (live && (!quote || !live.estimate)) return live
    }
    return quote
  }

  // 0.16.3 tries exact tags, then attributes, then the cheapest remaining
  // product. Its printing filter applies only when no non-language tags
  // remain. Guard that selection too, especially for shared product IDs.
  function appProduct(row, offers) {
    const tags = row.tags.filter(t => t.startsWith('variant:') && !t.startsWith('variant:language:'))
    let choices
    if (tags.length) {
      choices = offers.filter(q => tags.every(t => q.tags.includes(t)))
      const attributes = tags.filter(t => !marketTag.test(t))
      if (!choices.length && attributes.length) {
        choices = offers.filter(q => attributes.every(t => q.tags.includes(t)))
      }
    } else {
      const printing = /rev/i.test(row.printingType) ? 'reverse' : /^holo$/i.test(row.printingType) ? 'holo' : 'normal'
      choices = offers.filter(q => matchesPrinting(q,printing))
      if (row.isFirstEdition) {
        const first = (choices.length ? choices : offers).filter(firstEdition)
        if (first.length) choices = first
      }
    }
    return (choices.length ? choices : offers).reduce((best,q) => !best || q.price < best.price ? q : best,null)
  }

  // Keep the codec independent of price file formats. Only detailed daily
  // rows supply positive evidence. Include older and live details as vetoes.
  function shareResolver(identities, verified = true) {
    const cache = new Map()
    function evidence(card) {
      const daily = [], all = [], markets = []
      let ambiguous = false
      for (const currency of ['USD','EUR']) {
        const current = card.dailyPrices?.fresh
        if (verified && current && !card.missing) daily.push(...catalogProducts(current,currency))
        for (const source of [current,card.previousPrices?.fresh,card.prices,card.livePrices]) {
          if (!source) continue
          const offers = source.products?.[currency] || catalogProducts(source,currency)
          if (!offers.length) continue
          markets.push(offers)
          all.push(...offers)
          // Providers can replace IDs between snapshots. Compare coexisting
          // offers within each provider, retaining IDs even on price ties.
          const byVariant = new Map()
          for (const q of offers) {
            const id = q.tags.find(t => t.startsWith('variant:product:'))
            if (!id) continue
            const key = physicalKey(q)
            const previous = byVariant.get(key)
            if (previous && previous !== id) ambiguous = true
            byVariant.set(key,id)
          }
        }
      }
      return {daily,all,markets,ambiguous}
    }
    return entry => {
      const card = identities.get(entry.cardId)
      if (!cache.has(card)) cache.set(card,evidence(card))
      const {daily,all,markets,ambiguous} = cache.get(card)
      const row = physicalRow(entry,card)
      const first = firstEdition(row)
      return {
        usd:marketQuote(row,'USD'), eur:marketQuote(row,'EUR'), first, lang:row.lang,
        // A recipient may have only the bundled catalog, without daily or live prices.
        catalogUsd:priceQuote(row,card.prices,'USD'), catalogEur:priceQuote(row,card.prices,'EUR'),
        app:markets.map(offers => appProduct(row,offers)),
        details:daily.filter(q => firstEdition(q) === first),
        variants:all.filter(q => firstEdition(q) === first), ambiguous
      }
    }
  }

  function applyPrices(card, prices) {
    card.livePrices = prices
    mergeCardPrices(card)
    patchPrices(card)
    if (currentView) scheduleCompaction(currentView,100)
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

  function inspectPrices(row, view) {
    const {card} = row
    if (card.missing || (card.inspected && priceRequests.has(card.cardId))) return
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
    if (!result) return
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
    const amount = priced.length ? money(estimate) : pending ? 'Loading…' : 'Unavailable'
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

  const fieldLabels = {
    n:'Normal', h:'Holo', r:'Reverse Holo', f:'1st Edition', F:'1st Edition Holo',
    u:'Unlimited', l:'Unlimited Holo',
    a:'Regular', t:'Regular', e:'Regular', A:'Reverse Holo', T:'Reverse Holo', E:'Reverse Holo'
  }
  const attributeLabels = {
    normal:'Standard', holofoil:'Holo', reverse:'Reverse Holo', 'reverse-holofoil':'Reverse Holo',
    pokeball:'Poké Ball', 'poke-ball':'Poké Ball', 'pok-ball':'Poké Ball', masterball:'Master Ball',
    'pre-release':'Pre-Release', prerelease:'Pre-Release', '1999-2000-copyright':'1999-2000 Copyright',
    '1999-2000':'1999-2000', gamestop:'GameStop', mcdonalds:"McDonald's"
  }
  const variantWords = {
    pokemon:'Pokémon', poke:'Poké', ex:'ex', gx:'GX', vmax:'VMAX', vstar:'VSTAR', wotc:'WOTC', eb:'EB'
  }
  function variantAttribute(value) {
    return own(attributeLabels,value) || value.replace(/^pok-mon-/, 'pokemon-')
      .replace(/^(dusk|love|friend|quick)ball$/, '$1-ball').split('-')
      .map(word => own(variantWords,word) || word.charAt(0).toUpperCase() + word.slice(1)).join(' ')
  }

  // Label the selected product, never the saved printing. A Reverse Poké Ball
  // can sell under "holofoil", and a Shadowless card under "unlimited".
  function priceVariant(quote) {
    // Shared amounts (p) and generic markets (m) identify no printing.
    if (quote.key) return own(fieldLabels,quote.key) || ''
    const tags = quote.tags.filter(tag => !firstTag.test(tag))
    const values = key => tags.filter(tag => tag.startsWith('variant:' + key + ':'))
      .map(tag => tag.split(':')[2]).filter(Boolean)
    const key = quote.tags.find(tag => tag.startsWith('variant:pricekey:'))?.split(':')[2]
    const type = values('type')[0] || aggregateTypes[usdFields.get(key)]?.[1]
    const subtypes = [...values('edition'), ...values('subtype')]
    if (firstEdition(quote)) subtypes.unshift('1st-edition')
    else if (!subtypes.length && key?.startsWith('unlimited')) subtypes.push('unlimited')
    const edition = subtypes.shift()
    const sizes = values('size').filter(size => size !== 'standard').map(variantAttribute)
    const printing = type && variantAttribute(type)
    const base = [...sizes, edition && variantAttribute(edition), edition && printing === 'Standard' ? '' : printing]
      .filter(Boolean).join(' ')
    const extras = [...subtypes, ...values('foil'), ...values('stamp')].map(variantAttribute)
    return [...new Set([base, ...extras].filter(Boolean))].join(' · ')
  }

  const metricLabels = {
    avg:'Average Price', trend:'Trend Price', avg30:'30-Day Average', avg7:'7-Day Average',
    avg1:'1-Day Average', midPrice:'Mid Price', mid:'Mid Price', lowPrice:'Low Price',
    low:'Low Price', directLowPrice:'Direct Low', directLow:'Direct Low'
  }
  function priceMetric(quote) {
    const metric = quote.metric?.replace(/-holo$/, '') || ({a:'avg', A:'avg', t:'trend', T:'trend'})[quote.key]
    return own(metricLabels,metric) || 'Market Price'
  }

  function renderQuote(row) {
    const detail = $('detail')
    detail.querySelector('.priceVariant').textContent = row.quote ? priceVariant(row.quote) : ''
    detail.querySelector('.priceMetric').textContent = row.quote ? priceMetric(row.quote) : ''
    detail.querySelector('.unitPrice').textContent = formatPrice(row)
    if (row.quantity > 1) {
      detail.querySelector('.rowTotal').textContent = formatPrice(row,row.quantity)
    }
    const date = priceDate(row)
    const status = detail.querySelector('.quoteStatus')
    status.hidden = !row.quote
    status.textContent = [priceSource(row), date && 'Updated ' + date,
      row.price != null && row.lang !== 'en' && row.lang !== 'ja' && 'English market reference'].filter(Boolean).join(' · ')
    if (row.quote?.estimate) status.append(element('span','estimate',' · ' + row.quote.estimate))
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
    const price = element('div','priceBlock')
    price.setAttribute('aria-live','polite')
    price.setAttribute('aria-atomic','true')
    const amount = element('div')
    amount.append(element('strong','unitPrice'),element('small','',source() + ' · each'))
    const labels = element('div','priceLabels')
    labels.append(element('strong','priceVariant'),element('small','priceMetric'))
    price.append(amount,labels,element('p','quoteStatus'))
    const fields = element('dl')
    const details = [
      ['Printing', (row.isFirstEdition ? '1st Edition · ' : '') + (row.printingType || 'Standard')],
      ['Language', languages.get(row.lang)],
      ['Condition', condition(row) || 'Unspecified'],
      ['Quantity', row.quantity]
    ]
    if (row.isGraded && row.rawCondition) details.splice(3,0,['Raw condition',row.rawCondition])
    if (row.quantity > 1) details.push(['Estimated total','','rowTotal'])
    for (const [key,value, className] of details) {
      const line = element('div')
      line.append(element('dt','',key),element('dd',className,value))
      fields.append(line)
    }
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
    $('detail').replaceChildren(artwork(row,true),title,element('p','',subtitle),price,fields,tags,markets)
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

  async function copyLink() {
    const value = active.shareLink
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
        window.prompt('Copy Link',value)
        return
      }
    }
    notify('Link copied')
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
  $('copyLink').onclick = copyLink
  $('loader').onsubmit = event => {
    event.preventDefault()
    openCode($('code').value)
  }
  // A single-line input silently drops pasted line breaks, gluing
  // "link\nEnjoy!" into one word. Keep each line a separate word instead.
  $('code').addEventListener('paste', event => {
    const text = event.clipboardData?.getData('text/plain')
    if (!text || !/[\r\n]/.test(text)) return
    event.preventDefault()
    const input = $('code')
    const normalized = text
      .replace(/((?:miror:\/\/(?:s|sigil)|https?:\/\/(?:www\.)?miror\.dog\/s))[ \t\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]*(?:\r\n?|\n)[ \t\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]*(?=[?#/])/gi, '$1')
      .replace(/([?#=]|\/(?:s|sigil)\/)[ \t\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]*(?:\r\n?|\n)[ \t\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]*(?=(?:[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]|%(?:c2%ad|e2%80%(?:8[b-f]|a[a-e])|e2%81%a[0-9]|ef%bb%bf))*(?:1|%31|(?:Miror|M|MIROR-SIGIL|MIROR-COMPAT-1)(?::|%3[aA])))/gi, '$1')
      .replace(/\r\n?|\n/g, ' ')
    input.setRangeText(normalized, input.selectionStart, input.selectionEnd, 'end')
    input.dispatchEvent(new Event('input', {bubbles:true}))
  })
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
  updateMarketHint()
  display.onchange = () => {
    try { localStorage.setItem('miror.displayCurrency', display.value) } catch {}
    updateMarketHint()
    refresh()
  }
  for (const option of ['USD','EUR']) {
    $(option.toLowerCase()).onclick = () => {
      currency = option
      try { localStorage.setItem('miror.market', currency) } catch {}
      updateMarketHint()
      refresh()
    }
  }

  const CARPET_PALETTE = [
    '#35e7ff', '#35e7ff', '#35e7ff',
    '#d7beff', '#d7beff', '#d7beff',
    '#9cffe0', '#9cffe0',
    '#b8f8ff', '#b8f8ff',
    '#7ef2a6'
  ]

  const randomSeed = () => Math.floor(Math.random() * 2147483645) + 1
  let welcomeSeed = randomSeed()

  function carpetSeed(code) {
    if (!code) return welcomeSeed
    let hash = 2166136261
    for (let i = 0; i < code.length; i++) {
      hash = Math.imul(hash ^ code.charCodeAt(i), 16777619)
    }
    return ((hash >>> 0) % 2147483645) + 1
  }

  function traceTriangle(ctx, r, ox = 0, oy = 0) {
    ctx.beginPath()
    for (let i = 0; i < 3; i++) {
      const angle = -Math.PI / 2 + i * (Math.PI * 2 / 3)
      const x = ox + Math.cos(angle) * r
      const y = oy + Math.sin(angle) * r
      if (i === 0) ctx.moveTo(x, y)
      else ctx.lineTo(x, y)
    }
    ctx.closePath()
  }

  function traceWave(ctx, w, amp, crests, oy = 0) {
    const seg = w / crests
    ctx.moveTo(-w / 2, oy)
    for (let i = 0; i < crests; i++) {
      const x0 = -w / 2 + i * seg
      const dir = i % 2 === 0 ? -1 : 1
      ctx.quadraticCurveTo(x0 + seg / 2, oy + dir * amp * 1.45, x0 + seg, oy)
    }
  }

  function drawCarpetShape(ctx, roll, rand, alpha, color, accent, hero) {
    if (roll < .10) {
      // Spiral
      ctx.lineWidth = hero ? 4.2 : 3.1
      ctx.beginPath()
      const maxAngle = Math.PI * 4.4
      for (let i = 0; i <= 48; i++) {
        const t = i / 48
        const angle = t * maxAngle
        const r = t * 15.5
        const x = Math.cos(angle) * r
        const y = Math.sin(angle) * r
        if (i === 0) ctx.moveTo(x, y)
        else ctx.lineTo(x, y)
      }
      ctx.stroke()
    } else if (roll < .19) {
      // Rounded squiggle (3 crests)
      ctx.lineWidth = hero ? 4.4 : 3.2
      ctx.beginPath()
      traceWave(ctx, 35, 6.8, 3)
      ctx.stroke()
    } else if (roll < .26) {
      // Double parallel squiggle
      ctx.lineWidth = hero ? 3.2 : 2.4
      ctx.beginPath()
      traceWave(ctx, 28, 3.6, 3, -5)
      traceWave(ctx, 28, 3.6, 3, 5)
      ctx.stroke()
    } else if (roll < .34) {
      // Jagged zig-zag (5 segments)
      ctx.lineWidth = hero ? 4.0 : 2.9
      ctx.beginPath()
      const w = 33
      const seg = w / 5
      const amp = 6.2
      ctx.moveTo(-w / 2, amp * 0.5)
      for (let i = 1; i <= 5; i++) {
        ctx.lineTo(-w / 2 + i * seg, i % 2 === 0 ? amp : -amp)
      }
      ctx.stroke()
    } else if (roll < .41) {
      // Retro stepped lightning bolt
      ctx.lineWidth = hero ? 4.0 : 3.0
      ctx.beginPath()
      ctx.moveTo(-12, -10)
      ctx.lineTo(3, -10)
      ctx.lineTo(-3, -1)
      ctx.lineTo(12, -1)
      ctx.lineTo(-1, 10)
      ctx.stroke()
    } else if (roll < .51) {
      // Offset-layered, solid, or hollow triangle
      const r = 12
      const variant = rand()
      if (variant < .55) {
        traceTriangle(ctx, r)
        ctx.globalAlpha = alpha * 0.34
        ctx.fill()
        ctx.globalAlpha = alpha
        ctx.strokeStyle = accent
        ctx.lineWidth = hero ? 3.0 : 2.5
        traceTriangle(ctx, r, 4.2, 3.2)
        ctx.stroke()
      } else if (variant < .8) {
        traceTriangle(ctx, r)
        ctx.globalAlpha = alpha * 0.5
        ctx.fill()
      } else {
        traceTriangle(ctx, r)
        ctx.lineWidth = hero ? 3.6 : 2.7
        ctx.stroke()
      }
    } else if (roll < .59) {
      // Offset-layered diamond / rotated square
      const s = 13
      const h = s / 2
      ctx.rotate(Math.PI / 4)
      ctx.globalAlpha = alpha * 0.34
      ctx.fillRect(-h, -h, s, s)
      ctx.globalAlpha = alpha
      ctx.strokeStyle = accent
      ctx.lineWidth = hero ? 2.9 : 2.4
      ctx.strokeRect(-h + 4, -h + 3.5, s, s)
    } else if (roll < .67) {
      // Offset-layered ring / dotted ring
      if (rand() < .5) {
        ctx.beginPath()
        ctx.arc(0, 0, 8.8, 0, Math.PI * 2)
        ctx.globalAlpha = alpha * 0.30
        ctx.fill()
        ctx.globalAlpha = alpha
        ctx.strokeStyle = accent
        ctx.lineWidth = 2.6
        ctx.beginPath()
        ctx.arc(3.8, -2.8, 8.8, 0, Math.PI * 2)
        ctx.stroke()
      } else {
        ctx.lineWidth = hero ? 3.3 : 2.6
        ctx.beginPath()
        ctx.arc(0, 0, 8.8, 0, Math.PI * 2)
        ctx.stroke()
        if (rand() < .5) {
          ctx.beginPath()
          ctx.arc(2.4, -1.8, 2.3, 0, Math.PI * 2)
          ctx.fill()
        }
      }
    } else if (roll < .72) {
      // Solid rounded confetti bar / pill
      const half = 10.5
      ctx.lineWidth = hero ? 6.2 : 4.8
      ctx.globalAlpha = alpha * 0.56
      ctx.beginPath()
      ctx.moveTo(-half, 0)
      ctx.lineTo(half, 0)
      ctx.stroke()
    } else if (roll < .76) {
      // Sweeping arc / boomerang
      ctx.lineWidth = hero ? 4.0 : 3.0
      ctx.beginPath()
      ctx.arc(0, 0, 12.5, -Math.PI * 0.42, Math.PI * 0.42)
      ctx.stroke()
    } else if (roll < .78) {
      // 3-ray starburst fan
      ctx.lineWidth = hero ? 3.4 : 2.6
      ctx.beginPath()
      for (const ang of [-0.55, 0, 0.55]) {
        ctx.moveTo(Math.cos(ang) * 4, Math.sin(ang) * 4)
        ctx.lineTo(Math.cos(ang) * 14, Math.sin(ang) * 14)
      }
      ctx.stroke()
    } else if (roll < .80) {
      // 4-point geometric sparkle star
      const r = 11.5
      ctx.beginPath()
      ctx.moveTo(0, -r)
      ctx.quadraticCurveTo(0, 0, r, 0)
      ctx.quadraticCurveTo(0, 0, 0, r)
      ctx.quadraticCurveTo(0, 0, -r, 0)
      ctx.quadraticCurveTo(0, 0, 0, -r)
      ctx.closePath()
      if (rand() < .5) {
        ctx.globalAlpha = alpha * 0.52
        ctx.fill()
      } else {
        ctx.lineWidth = hero ? 3.0 : 2.4
        ctx.stroke()
      }
    } else {
      // Sigil-inspired pure-path vector marks (8 distinct shapes)
      ctx.lineWidth = hero ? 3.3 : 2.6
      const mark = Math.floor(rand() * 8)
      ctx.beginPath()
      if (mark === 0) {
        // Diamond-axis (echoing Tifinagh ⴶ)
        ctx.moveTo(0, -10.5)
        ctx.lineTo(8, 0)
        ctx.lineTo(0, 10.5)
        ctx.lineTo(-8, 0)
        ctx.closePath()
        ctx.moveTo(0, -13.5)
        ctx.lineTo(0, 13.5)
      } else if (mark === 1) {
        // Forked rune (echoing Runic ᛎ)
        ctx.moveTo(0, -12.5)
        ctx.lineTo(0, 12.5)
        ctx.moveTo(-7, -11.5)
        ctx.lineTo(0, -4.5)
        ctx.lineTo(7, -11.5)
        ctx.moveTo(-7, 11.5)
        ctx.lineTo(0, 4.5)
        ctx.lineTo(7, 11.5)
      } else if (mark === 2) {
        // Opposing-hooks bar (echoing Glagolitic Ⱙ)
        ctx.moveTo(-11, 0)
        ctx.lineTo(11, 0)
        ctx.moveTo(-11, 0)
        ctx.quadraticCurveTo(-11, -7.5, -4, -7.5)
        ctx.moveTo(11, 0)
        ctx.quadraticCurveTo(11, 7.5, 4, 7.5)
      } else if (mark === 3) {
        // Hourglass / Othala-bowtie (echoing Runic ᛟ)
        ctx.moveTo(-8, -10)
        ctx.lineTo(8, -10)
        ctx.lineTo(-8, 10)
        ctx.lineTo(8, 10)
        ctx.closePath()
      } else if (mark === 4) {
        // Rounded trident (echoing Ψ / Ⱌ)
        ctx.moveTo(0, -11)
        ctx.lineTo(0, 12)
        ctx.moveTo(-8.5, -9)
        ctx.quadraticCurveTo(-8.5, 2, 0, 2)
        ctx.quadraticCurveTo(8.5, 2, 8.5, -9)
      } else if (mark === 5) {
        // Crossed sun-ring (echoing Tifinagh ⴲ / Coptic Ⲑ)
        ctx.arc(0, 0, 8.5, 0, Math.PI * 2)
        ctx.moveTo(-12, 0)
        ctx.lineTo(12, 0)
        ctx.moveTo(0, -12)
        ctx.lineTo(0, 12)
      } else if (mark === 6) {
        // Syllabic chevron-dot (echoing ᑷ / ᗯ)
        ctx.moveTo(-10, -5)
        ctx.lineTo(-3.5, 6)
        ctx.lineTo(0, -1)
        ctx.lineTo(3.5, 6)
        ctx.lineTo(10, -5)
        ctx.stroke()
        ctx.beginPath()
        ctx.arc(0, -8.5, 2.2, 0, Math.PI * 2)
        ctx.fill()
        return
      } else {
        // Portal arch with crossbar (echoing П / ሀ)
        ctx.moveTo(-8.5, 11)
        ctx.lineTo(-8.5, -3)
        ctx.arc(0, -3, 8.5, Math.PI, 0, false)
        ctx.lineTo(8.5, 11)
        ctx.moveTo(-11.5, 3.5)
        ctx.lineTo(11.5, 3.5)
      }
      ctx.stroke()
    }
  }

  const clearOpening = () => document.documentElement.classList.remove('opening')

  function dots() {
    if (document.documentElement.classList.contains('opening')) return
    const canvas = $('mirorDots')
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const scale = Math.min(window.devicePixelRatio || 1,2)
    canvas.width = innerWidth * scale
    canvas.height = innerHeight * scale
    ctx.scale(scale,scale)
    ctx.clearRect(0, 0, innerWidth, innerHeight)
    ctx.lineCap = 'round'
    ctx.lineJoin = 'round'
    let seed = carpetSeed(active?.sourceCode || active?.shareCode)
    const rand = () => (seed = seed * 16807 % 2147483647) / 2147483647
    const cell = 104
    const cols = Math.ceil(innerWidth / cell)
    const rowsCount = Math.ceil(innerHeight / cell)
    for (let row = 0; row < rowsCount; row++) {
      for (let col = 0; col < cols; col++) {
        const px = (col + .18 + rand() * .64) * cell
        const py = (row + .18 + rand() * .64) * cell
        const color = CARPET_PALETTE[Math.floor(rand() * CARPET_PALETTE.length)]
        let accent = color
        for (let tries = 0; tries < 4 && accent === color; tries++) {
          accent = CARPET_PALETTE[Math.floor(rand() * CARPET_PALETTE.length)]
        }
        const tier = rand()
        const hero = tier < .24
        const size = hero ? 1.32 + rand() * .38 : tier < .82 ? .82 + rand() * .34 : .62 + rand() * .22
        const alpha = .84 + rand() * .16
        const angle = rand() * Math.PI * 2
        const roll = rand()
        ctx.save()
        ctx.translate(px, py)
        ctx.rotate(angle)
        ctx.scale(size, size)
        ctx.strokeStyle = color
        ctx.fillStyle = color
        ctx.globalAlpha = alpha
        drawCarpetShape(ctx, roll, rand, alpha, color, accent, hero)
        ctx.restore()

        const fillers = 1 + (rand() < .55 ? 1 : 0)
        for (let f = 0; f < fillers; f++) {
          const fx = (col + rand()) * cell
          const fy = (row + rand()) * cell
          const fc = CARPET_PALETTE[Math.floor(rand() * CARPET_PALETTE.length)]
          const fa = .72 + rand() * .25
          const kind = rand()
          ctx.save()
          ctx.translate(fx, fy)
          ctx.rotate(rand() * Math.PI * 2)
          ctx.strokeStyle = fc
          ctx.fillStyle = fc
          ctx.globalAlpha = fa
          if (kind < .36) {
            ctx.beginPath()
            ctx.arc(0, 0, 2.3 + rand() * 1.5, 0, Math.PI * 2)
            ctx.fill()
          } else if (kind < .52) {
            ctx.lineWidth = 2.0
            ctx.beginPath()
            ctx.arc(0, 0, 2.6, 0, Math.PI * 2)
            ctx.stroke()
          } else if (kind < .80) {
            const half = (9 + rand() * 5) / 2
            ctx.lineWidth = 2.6
            ctx.beginPath()
            ctx.moveTo(-half, 0)
            ctx.lineTo(half, 0)
            ctx.stroke()
          } else {
            const r = 4.2
            ctx.lineWidth = 2.3
            ctx.beginPath()
            ctx.moveTo(-r, 0)
            ctx.lineTo(r, 0)
            ctx.moveTo(0, -r)
            ctx.lineTo(0, r)
            ctx.stroke()
          }
          ctx.restore()
        }
      }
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
          let code, sourceCode
          try { code = MirorSigil.toShareCode(tab.shareCode || tab.code) } catch { continue }
          if (typeof tab.sourceCode === 'string') {
            try { sourceCode = MirorSigil.toShareCode(tab.sourceCode) } catch { /* Legacy fallback below. */ }
          }
          const aliases = Array.isArray(tab.aliases) ? tab.aliases.filter(alias => typeof alias === 'string') : []
          // Equal outgoing links can hide different sources during a
          // snapshot update. Only collapse identical inputs at startup.
          const identity = sourceCode || code
          const previous = unique.get(identity)
          const restored = {sourceCode,code,shareCode:code,aliases,key:tab.key,id:tab.id,count:tab.count}
          if (previous) {
            const keep = tab.id === saved.current ? restored : previous
            keep.aliases = [...new Set([...previous.aliases,...aliases,previous.code,code])].filter(c => c !== keep.code)
            unique.set(identity,keep)
          } else unique.set(identity,restored)
        }
        binders = [...unique.values()]
        if (saved.current !== null) last = binders.find(b => b.id === saved.current) || binders[0]
      }
    } catch { /* Storage can be unavailable in private browsing. */ }
    // Use the viewer's canonical origin for its own route, including local
    // development. Pasted URLs always pass unchanged to the strict parser.
    const route = () => 'https://miror.dog' + location.pathname.replace(/^\/s\/index\.html$/, '/s/') +
      location.search + location.hash
    const incoming = () => location.hash || location.search || !/^\/s\/?(index\.html)?$/.test(location.pathname)
    if (incoming()) openCode(route())
    else if (last) openCode(last.code,last)
    else {
      clearOpening()
      dots()
    }
    function navigate() {
      if (handledURL === location.href) return
      handledURL = location.href
      if (incoming()) openCode(route())
      else {
        showWelcome()
        persist(false)
      }
    }
    window.addEventListener('popstate',navigate)
    window.addEventListener('hashchange',navigate)
    catalog().catch(() => {})
    loadPriceSnapshot()
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'visible') return
      const elapsed = Date.now() - lastPriceCheckAt
      const today = new Date().toISOString().slice(0, 10)
      const behind = priceSnapshot &&
        (priceSnapshot.updated.USD < today || priceSnapshot.updated.EUR < today)
      if (elapsed >= 30 * 60 * 1000 || (behind && elapsed >= 5 * 60 * 1000)) {
        refreshPriceSnapshot()
      }
    })
    window.addEventListener('resize',dots,{passive:true})
  }
  initialize()
})()
