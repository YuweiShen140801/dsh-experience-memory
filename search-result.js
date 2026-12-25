/**
 * PEM — `experience_search` result contract.
 *
 * The output schema (value-schema DSL) and the projection are declared here,
 * in a module free of DSH/zod imports, so both the tool and the unit tests
 * share one source of truth. `state` is pinned to {@link SEARCH_DEFAULT_STATE}
 * because search admits only that state.
 */

import { EXPERIENCE_KINDS, SEARCH_DEFAULT_STATE } from './lifecycle.js'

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
          state: { type: 'string', const: SEARCH_DEFAULT_STATE },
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
    score: roundScore(entry.score),
    matchedFields: entry.matchedFields,
  }
}
