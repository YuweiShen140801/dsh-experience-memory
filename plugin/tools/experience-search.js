/**
 * PEM — `experience_search` tool: rank eligible active experiences in the
 * current workspace using BM25 + field weighting, returning summaries (never
 * full content or workspace identity).
 */

import { defineTool } from '@deepseek-ai/dsh-tools'
import { resolveWorkspaceId } from '../storage.js'
import { searchItems } from '../retrieval.js'
import { EXPERIENCE_KINDS, searchInputSchema } from '../schema.js'
import { projectResult, SEARCH_RESULT_SCHEMA } from '../search-result.js'

/**
 * @param ctx - the plugin context (for workspace resolution).
 * @param store - the open PEM store, or `undefined` while unavailable.
 */
export function defineExperienceSearchTool({ ctx, store }) {
  return defineTool({
    name: 'experience_search',
    description:
      'Search active PEM experiences in the current workspace using BM25 + field weighting and return ranked summaries. '
      + 'Shares unified review-free eligibility with automatic recall: active experiences (tool-verified methods, pitfalls, user feedback, manual records, and legacy reviewed records) are searchable, while observe-only and disabled/expired records are excluded. '
      + 'Check each result\'s `when` (applicable) and `unless` (disabling) conditions before relying on it, and inspect full details with experience_get.',
    parameters: {
      query: {
        type: 'string',
        required: true,
        description: 'Keywords to match against the experiences. Supports Chinese and English.',
      },
      kind: {
        type: 'string',
        enum: EXPERIENCE_KINDS,
        description: 'Restrict results to this experience kind.',
      },
      limit: {
        type: 'integer',
        description: 'Maximum number of results to return, from 1 to 10; defaults to 3.',
      },
    },
    output: {
      schema: SEARCH_RESULT_SCHEMA,
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    },
    async execute(args, exec) {
      if (store === undefined) {
        throw new Error('experience_search is unavailable: the PEM storage domain is not open')
      }
      const parsed = searchInputSchema.safeParse(args)
      if (!parsed.success) {
        const details = parsed.error.issues
          .map(issue => `${issue.path.join('.') || '(root)'}: ${issue.message}`)
          .join('; ')
        throw new Error(`invalid search input: ${details}`)
      }
      const { query, kind, limit } = parsed.data

      const resolved = await resolveWorkspaceId(ctx, exec.agent)
      if (resolved.error !== undefined) throw new Error(resolved.error)

      const items = [...store.items.entries()].map(([, item]) => item)
      const { total, results } = searchItems(items, query, {
        kind,
        limit,
        workspaceId: resolved.workspaceId,
      })
      return { count: total, results: results.map(projectResult) }
    },
  })
}
