/**
 * PEM — domain-agnostic BM25 coarse retrieval with field weighting.
 *
 * Pure functions with no DSH, storage, or zod imports. Replaces domain-specific
 * stopword lists with corpus-level BM25/IDF weighting across the workspace pool,
 * using only minimal purely grammatical function-word splitting/filtering.
 */

import {
  effectiveTrustLevel,
  isEligibleForUse,
  originOf,
  requireWorkspaceId,
  statsOf,
} from './lifecycle.js'

/** Positive-relevance weights per field. `unless` is never positively scored. */
export const FIELD_WEIGHTS = {
  when: 0.35,
  title: 0.25,
  content: 0.20,
  preconditions: 0.10,
  expectedEffect: 0.10,
}

/** Scored fields, in weight-descending order (also `matchedFields` order). */
export const SEARCH_FIELDS = Object.keys(FIELD_WEIGHTS)

const BM25_K1 = 1.2
const BM25_B = 0.75

// Minimal purely grammatical glue words (never domain vocabulary).
const CJK_PARTICLES = /[的了呢吧吗]/gu
const EN_GRAMMAR = new Set([
  'the', 'a', 'an', 'to', 'of', 'in', 'on', 'for', 'is', 'are', 'be',
  'and', 'or', 'with', 'by', 'as', 'at', 'it', 'this', 'that',
])

const CJK_CHAR_RE = /[\u3400-\u4dbf\u4e00-\u9fff]/
const TOKEN_RE = /[a-z0-9]+(?:[-_.][a-z0-9]+)*|[\u3400-\u4dbf\u4e00-\u9fff]+/g

function isCjk(char) {
  return CJK_CHAR_RE.test(char)
}

/**
 * Split normalized text into tokens: whole English words/identifiers/numbers,
 * or CJK character bigrams (segmented across grammatical particles so particles
 * do not manufacture noisy cross-boundary bigrams).
 */
function tokenizeRaw(text) {
  const normalized = String(text).normalize('NFKC').toLowerCase().replace(CJK_PARTICLES, ' ')
  const tokens = []
  const matches = normalized.match(TOKEN_RE) ?? []
  for (const token of matches) {
    if (isCjk(token[0])) {
      if (token.length === 1) {
        tokens.push(token)
      } else {
        for (let i = 0; i + 1 < token.length; i++) tokens.push(token.slice(i, i + 2))
      }
    } else {
      tokens.push(token)
    }
  }
  return tokens
}

/**
 * Tokenize a query and de-duplicate tokens while preserving first-seen order.
 * Pure English grammar words are dropped only when substantive tokens remain.
 */
export function tokenizeQuery(query) {
  const raw = []
  const seen = new Set()
  for (const token of tokenizeRaw(query)) {
    if (!seen.has(token)) {
      seen.add(token)
      raw.push(token)
    }
  }
  const substantive = raw.filter(t => !EN_GRAMMAR.has(t))
  return substantive.length > 0 ? substantive : raw
}

/** Tokenize a field (string or string[]) into a Set of unique tokens. */
export function tokenizeField(value) {
  const tokens = new Set()
  if (Array.isArray(value)) {
    for (const entry of value) {
      for (const token of tokenizeRaw(entry)) tokens.add(token)
    }
  } else if (typeof value === 'string') {
    for (const token of tokenizeRaw(value)) tokens.add(token)
  }
  return tokens
}

function fieldTermCounts(value) {
  const counts = new Map()
  let length = 0
  const entries = Array.isArray(value) ? value : typeof value === 'string' ? [value] : []
  for (const entry of entries) {
    for (const token of tokenizeRaw(entry)) {
      counts.set(token, (counts.get(token) ?? 0) + 1)
      length++
    }
  }
  return { counts, length }
}

function buildDoc(item) {
  const fields = {}
  const allTerms = new Set()
  for (const field of SEARCH_FIELDS) {
    const info = fieldTermCounts(item[field])
    fields[field] = info
    for (const term of info.counts.keys()) allTerms.add(term)
  }
  return { item, fields, allTerms }
}

function buildCorpusStats(docs, queryTokens) {
  const docCount = docs.length
  const df = new Map()
  for (const token of queryTokens) {
    let count = 0
    for (const doc of docs) {
      if (doc.allTerms.has(token)) count++
    }
    df.set(token, count)
  }
  const avgLen = {}
  for (const field of SEARCH_FIELDS) {
    const total = docs.reduce((sum, d) => sum + d.fields[field].length, 0)
    avgLen[field] = docCount > 0 && total > 0 ? total / docCount : 1
  }
  const idf = new Map()
  for (const token of queryTokens) {
    const freq = df.get(token) ?? 0
    // Robertson-Sparck Jones smoothed IDF: always positive; common terms downweighted.
    idf.set(token, Math.log(1 + (docCount - freq + 0.5) / (freq + 0.5)))
  }
  return { idf, avgLen }
}

function scoreDoc(doc, queryTokens, stats) {
  const { idf, avgLen } = stats
  let totalIdf = 0
  for (const token of queryTokens) totalIdf += idf.get(token) ?? 1
  if (totalIdf <= 0) return { score: 0, matchedFields: [], matchedTokens: [] }

  let score = 0
  const matchedFields = []
  const matchedTokenSet = new Set()
  for (const field of SEARCH_FIELDS) {
    const { counts, length } = doc.fields[field]
    if (length === 0) continue
    const norm = 1 - BM25_B + BM25_B * (length / (avgLen[field] || 1))
    let fieldSum = 0
    let matchedInField = 0
    for (const token of queryTokens) {
      const tf = counts.get(token) ?? 0
      if (tf === 0) continue
      matchedInField++
      matchedTokenSet.add(token)
      const weight = idf.get(token) ?? 1
      fieldSum += weight * ((tf * (BM25_K1 + 1)) / (tf + BM25_K1 * norm))
    }
    if (matchedInField > 0) {
      matchedFields.push(field)
      // Normalize by maximum single-occurrence BM25 sum so field scores stay comparable.
      score += FIELD_WEIGHTS[field] * (fieldSum / (totalIdf * (BM25_K1 + 1)))
    }
  }
  // Gentle demotion for active records that have accumulated a prior conflict.
  if (score > 0 && statsOf(doc.item).conflicts > 0) {
    score *= 0.75
  }
  return { score, matchedFields, matchedTokens: [...matchedTokenSet] }
}

/**
 * Score a single item against query tokens. When `stats` is omitted, uses
 * single-document unit IDF and field length normalization so direct unit calls
 * remain deterministic.
 */
export function scoreItem(item, queryTokens, stats) {
  const doc = buildDoc(item)
  if (!queryTokens.length) return { score: 0, matchedFields: [], matchedTokens: [] }
  const effectiveStats = stats ?? {
    idf: new Map(queryTokens.map(t => [t, 1])),
    avgLen: Object.fromEntries(SEARCH_FIELDS.map(f => [f, doc.fields[f].length || 1])),
  }
  return scoreDoc(doc, queryTokens, effectiveStats)
}

/** Sort: score desc, then `updatedAt` desc, then `itemId` asc (stable). */
function compareRanked(a, b) {
  if (a.score !== b.score) return b.score - a.score
  const aItem = a.item
  const bItem = b.item
  if (aItem.updatedAt !== bItem.updatedAt) {
    return aItem.updatedAt > bItem.updatedAt ? -1 : 1
  }
  if (aItem.itemId < bItem.itemId) return -1
  if (aItem.itemId > bItem.itemId) return 1
  return 0
}

/**
 * Search and rank items in a workspace using BM25 + field weighting.
 *
 * By default (`state` omitted), searches all eligible `active` items in the
 * workspace (including legacy `probation` and review-free `active` candidates).
 * Pass `includeObserve: true` when searching for similar memories during
 * extraction merge/supersede. Pass explicit `state` to restrict by lifecycle state.
 */
export function searchItems(
  items,
  query,
  { kind, limit, workspaceId, state, origins, excludeIds, includeObserve = false, nowMs = Date.now() } = {},
) {
  requireWorkspaceId(workspaceId)
  const queryTokens = tokenizeQuery(query)
  if (queryTokens.length === 0) return { total: 0, results: [] }

  const originSet = origins ? new Set(origins) : undefined
  const excluded = excludeIds ? new Set(excludeIds) : undefined
  const eligible = []
  for (const item of items) {
    if (item.workspaceId !== workspaceId) continue
    if (excluded?.has(item.itemId)) continue
    if (kind !== undefined && item.kind !== kind) continue
    if (state !== undefined) {
      if (item.state !== state) continue
    } else if (includeObserve) {
      const level = effectiveTrustLevel(item, nowMs)
      if (level !== 'active' && level !== 'observe') continue
    } else if (!isEligibleForUse(item, workspaceId, nowMs)) {
      continue
    }
    if (originSet && !originSet.has(originOf(item))) continue
    eligible.push(item)
  }
  if (eligible.length === 0) return { total: 0, results: [] }

  const docs = eligible.map(buildDoc)
  const corpus = buildCorpusStats(docs, queryTokens)
  const ranked = []
  for (const doc of docs) {
    const { score, matchedFields, matchedTokens } = scoreDoc(doc, queryTokens, corpus)
    if (score <= 0) continue
    ranked.push({ item: doc.item, score, matchedFields, matchedTokens })
  }
  ranked.sort(compareRanked)
  const total = ranked.length
  const results = limit === undefined ? ranked : ranked.slice(0, limit)
  return { total, results }
}
