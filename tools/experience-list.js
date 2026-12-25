/**
 * PEM — `experience_list` tool: list experiences in the current workspace,
 * optionally filtered by state/kind and paginated.
 */

import { defineTool } from '@deepseek-ai/dsh-tools'
import { resolveWorkspaceId } from '../storage.js'
import { EXPERIENCE_STATES, listExperiences } from '../lifecycle.js'
import { EXPERIENCE_KINDS, listInputSchema } from '../schema.js'

/**
 * @param ctx - the plugin context (for workspace resolution).
 * @param store - the open PEM store, or `undefined` while unavailable.
 */
export function defineExperienceListTool({ ctx, store }) {
  return defineTool({
    name: 'experience_list',
    description:
      'List experiences in the current workspace, optionally filtered by lifecycle state and kind, ordered by last update and paginated. '
      + 'Only summary fields are returned; read a full record with experience_get.',
    parameters: {
      state: {
        type: 'string',
        enum: EXPERIENCE_STATES,
        description: 'Restrict results to this lifecycle state.',
      },
      kind: {
        type: 'string',
        enum: EXPERIENCE_KINDS,
        description: 'Restrict results to this experience kind.',
      },
      limit: {
        type: 'integer',
        description: 'Maximum number of results to return, from 1 to 100; defaults to 20.',
      },
      offset: {
        type: 'integer',
        description: 'Number of results to skip; defaults to 0.',
      },
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          total: { type: 'integer' },
          results: {
            type: 'array',
            items: {
              type: 'object',
              properties: {
                itemId: { type: 'string' },
                title: { type: 'string' },
                kind: { type: 'string', enum: EXPERIENCE_KINDS },
                state: { type: 'string', enum: EXPERIENCE_STATES },
                version: { type: 'integer' },
                createdAt: { type: 'string' },
                updatedAt: { type: 'string' },
              },
              additionalProperties: false,
            },
          },
        },
        additionalProperties: false,
      },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    },
    async execute(args, exec) {
      if (store === undefined) {
        throw new Error('experience_list is unavailable: the PEM storage domain is not open')
      }
      const parsed = listInputSchema.safeParse(args)
      if (!parsed.success) {
        const details = parsed.error.issues
          .map(issue => `${issue.path.join('.') || '(root)'}: ${issue.message}`)
          .join('; ')
        throw new Error(`invalid list input: ${details}`)
      }
      const { state, kind, limit, offset } = parsed.data

      const resolved = await resolveWorkspaceId(ctx, exec.agent)
      if (resolved.error !== undefined) throw new Error(resolved.error)

      const items = [...store.items.entries()].map(([, item]) => item)
      const { total, results } = listExperiences(items, {
        state,
        kind,
        limit,
        offset,
        workspaceId: resolved.workspaceId,
      })
      return {
        total,
        results: results.map(item => ({
          itemId: item.itemId,
          title: item.title,
          kind: item.kind,
          state: item.state,
          version: item.version,
          createdAt: item.createdAt,
          updatedAt: item.updatedAt,
        })),
      }
    },
  })
}
