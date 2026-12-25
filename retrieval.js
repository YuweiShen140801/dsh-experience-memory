/**
 * PEM — deterministic weighted-keyword retrieval.
 *
 * Pure functions with no DSH, storage, or zod imports, so the matching
 * algorithm is independently unit-testable and can later be swapped for
 * embedding or hybrid retrieval without touching the storage or tool layers.
 *
 * Tokenization: Unicode-normalize (NFKC) and lowercase first; keep
 * English words, identifiers, and numbers intact (internal `-`/`_`/`.` are
 * connectors); split runs of CJK ideographs into character bigrams so Chinese
 * is matched without relying on spaces.
 */

import { requireWorkspaceId, SEARCH_DEFAULT_STATE } from './lifecycle.js'

/** Positive-relevance weights per field. Independent constant for tuning. */
export const FIELD_WEIGHTS = {
  when: 0.35,
  title: 0.25,
  content: 0.20,
  preconditions: 0.10,
  expectedEffect: 0.10,
}

/** Scored fields, in weight-descending order (also `matchedFields` order). */
export const SEARCH_FIELDS = Object.keys(FIELD_WEIGHTS)

const CJK_CHAR_RE = /[\u3400-\u4dbf\u4e00-\u9fff]/
const TOKEN_RE = /[a-z0-9]+(?:[-_.][a-z0-9]+)*|[\u3400-\u4dbf\u4e00-\u9fff]+/g

function isCjk(char) {
  return CJK_CHAR_RE.test(char)
}

/**
 * Split normalized text into tokens: a whole word/identifier/number, or a
 * bigram for each consecutive CJK-character pair within a CJK run.
 * @param text - string to tokenize.
 * @returns ordered tokens (may contain duplicates).
 */
function tokenize(text) {
  const normalized = String(text).normalize('NFKC').toLowerCase()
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
 * Tokenize a query and de-duplicate its tokens, preserving first-seen order so
 * repeated words do not artificially inflate scores.
 * @param query - raw query string.
 * @returns unique query tokens.
 */
export function tokenizeQuery(query) {
  const tokens = []
  const seen = new Set()
  for (const token of tokenize(query)) {
    if (!seen.has(token)) {
      seen.add(token)
      tokens.push(token)
    }
  }
  return tokens
}

/**
 * Tokenize one field value (a string or an array of strings) into a set.
 * @param value - field content.
 * @returns a Set of the field's tokens.
 */
export function tokenizeField(value) {
  const tokens = new Set()
  if (Array.isArray(value)) {
    for (const entry of value) {
      for (const token of tokenize(entry)) tokens.add(token)
    }
  } else if (typeof value === 'string') {
    for (const token of tokenize(value)) tokens.add(token)
  }
  return tokens
}

/**
 * Score one item against the query tokens. A field's score is
 * (matched query tokens) / (total query tokens); the item score is the weighted
 * sum over {@link FIELD_WEIGHTS}. `unless` is never scored.
 * @param item - one experience record.
 * @param queryTokens - unique query tokens from {@link tokenizeQuery}.
 * @returns `{ score, matchedFields }`.
 */
export function scoreItem(item, queryTokens) {
  const fields = {
    when: tokenizeField(item.when),
    title: tokenizeField(item.title),
    content: tokenizeField(item.content),
    preconditions: tokenizeField(item.preconditions),
    expectedEffect: tokenizeField(item.expectedEffect),
  }
  let score = 0
  const matchedFields = []
  for (const field of SEARCH_FIELDS) {
    let matched = 0
    for (const queryToken of queryTokens) {
      if (fields[field].has(queryToken)) matched++
    }
    const fieldScore = matched / queryTokens.length
    if (fieldScore > 0) {
      matchedFields.push(field)
      score += FIELD_WEIGHTS[field] * fieldScore
    }
  }
  return { score, matchedFields }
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
 * Search and rank a list of items. `workspaceId` is required — a missing value
 * rejects the search rather than degrading to a global search. Workspace,
 * `state` (default: probation), and optional `kind` filters run before scoring; items with
 * no positive match are dropped; the rest are sorted and sliced to `limit`.
 * @param items - iterable of experience records.
 * @param query - raw query string.
 * @param options - `{ kind?, limit?, workspaceId, state? }`.
 * @returns `{ total, results }`; `results` is `[{ item, score, matchedFields }]`.
 */
export function searchItems(items, query, { kind, limit, workspaceId, state = SEARCH_DEFAULT_STATE } = {}) {
  requireWorkspaceId(workspaceId)
  const queryTokens = tokenizeQuery(query)
  if (queryTokens.length === 0) return { total: 0, results: [] }

  const ranked = []
  for (const item of items) {
    if (item.workspaceId !== workspaceId) continue
    if (item.state !== state) continue
    if (kind !== undefined && item.kind !== kind) continue
    const { score, matchedFields } = scoreItem(item, queryTokens)
    if (score === 0) continue
    ranked.push({ item, score, matchedFields })
  }
  ranked.sort(compareRanked)
  const total = ranked.length
  const results = limit === undefined ? ranked : ranked.slice(0, limit)
  return { total, results }
}
