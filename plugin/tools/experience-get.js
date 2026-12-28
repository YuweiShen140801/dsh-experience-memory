/**
 * PEM — `experience_get` tool: read one stored experience back, scoped to the
 * current workspace. A missing record, a record from another workspace, and any
 * failure to resolve the workspace all return the same `{ found: false }` result.
 */

import { defineTool } from '@deepseek-ai/dsh-tools'
import { resolveWorkspaceId } from '../storage.js'
import { experienceItemValueSchema, itemIdInput } from '../schema.js'

/**
 * @param ctx - the plugin context (for workspace resolution).
 * @param store - the open PEM store, or `undefined` while unavailable.
 */
export function defineExperienceGetTool({ ctx, store }) {
  return defineTool({
    name: 'experience_get',
    description:
      'Retrieve one stored PEM experience by its itemId. Only experiences recorded in the current workspace are readable; '
      + 'a missing record or a record belonging to another workspace returns found: false.',
    parameters: {
      itemId: {
        type: 'string',
        required: true,
        description: 'The id of the experience to retrieve.',
      },
    },
    output: {
      schema: {
        oneOf: [
          {
            type: 'object',
            properties: { found: { type: 'boolean', const: false } },
            additionalProperties: false,
          },
          {
            type: 'object',
            properties: {
              found: { type: 'boolean', const: true },
              item: experienceItemValueSchema,
            },
            additionalProperties: false,
          },
        ],
      },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    },
    async execute(args, exec) {
      if (store === undefined) {
        return { found: false }
      }
      const resolved = await resolveWorkspaceId(ctx, exec.agent)
      if (resolved.error !== undefined) {
        ctx.logger.warn(`pem: experience_get could not resolve workspace identity: ${resolved.error}`)
        return { found: false }
      }
      const item = store.items.get(itemIdInput.parse(args.itemId))
      if (item === undefined || item.workspaceId !== resolved.workspaceId) {
        return { found: false }
      }
      return { found: true, item }
    },
  })
}
