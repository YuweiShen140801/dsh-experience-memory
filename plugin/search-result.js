/**
 * PEM — `experience_search` result contract.
 *
 * Shared by the tool and unit tests. Reflects v0.7 review-free eligibility:
 * results come from `active` experiences across legacy `probation` and active
 * `candidate` items, exposing both `trustLevel` and `origin`.
 */

import {
  EXPERIENCE_KINDS,
  EXPERIENCE_ORIGINS,
  EXPERIENCE_STATES,
  TRUST_LEVELS,
  effectiveTrustLevel,
  originOf,
} from './lifecycle.js'

/** The `output.schema` DSL the `experience_search` tool declares. */
export const SEARCH_RESULT_SCHEMA = {
  type: 'object',
  properties: {
    count: { type: 'integer' },
    results: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          itemId: { type: 'string' },
          version: { type: 'integer' },
          kind: { type: 'string', enum: EXPERIENCE_KINDS },
          title: { type: 'string' },
          when: { type: 'string' },
          unless: { type: 'array', items: { type: 'string' } },
          expectedEffect: { type: 'string' },
          state: { type: 'string', enum: EXPERIENCE_STATES },
          trustLevel: { type: 'string', enum: TRUST_LEVELS },
          origin: { type: 'string', enum: EXPERIENCE_ORIGINS },
          score: { type: 'number' },
          matchedFields: { type: 'array', items: { type: 'string' } },
        },
        additionalProperties: false,
      },
    },
  },
  additionalProperties: false,
}

/** Round a score for clean display without disturbing ranking (already sorted). */
function roundScore(score) {
  return Number(score.toFixed(4))
}

/** Project a ranked entry to the tool's summary shape (no content/workspaceId). */
export function projectResult(entry) {
  const item = entry.item
  return {
    itemId: item.itemId,
    version: item.version,
    kind: item.kind,
    title: item.title,
    when: item.when,
    unless: item.unless ?? [],
    expectedEffect: item.expectedEffect,
    state: item.state,
    trustLevel: effectiveTrustLevel(item),
    origin: originOf(item),
    score: roundScore(entry.score),
    matchedFields: entry.matchedFields,
  }
}
