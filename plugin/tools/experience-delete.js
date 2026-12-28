/**
 * PEM — `experience_delete` tool: permanently delete a retired experience.
 * Gated by an one-time approval through the DSH approval service.
 */

import { defineTool } from '@deepseek-ai/dsh-tools'
import { approveSnapshot, checkSnapshot, scopedSnapshot } from '../storage.js'
import { canDelete } from '../lifecycle.js'
import { deleteInputSchema } from '../schema.js'

/**
 * @param ctx - the plugin context (for workspace resolution and approval).
 * @param store - the open PEM store, or `undefined` while unavailable.
 */
export function defineExperienceDeleteTool({ ctx, store }) {
  return defineTool({
    name: 'experience_delete',
    description:
      'Permanently delete a retired experience from the PEM store. Requires one-time DSH approval; only retired experiences can be deleted.',
    parameters: {
      itemId: {
        type: 'string',
        required: true,
        description: 'The id of the retired experience to delete.',
      },
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          success: { type: 'boolean', const: true },
          itemId: { type: 'string' },
        },
        additionalProperties: false,
      },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    },
    async execute(args, exec) {
      if (store === undefined) {
        throw new Error('experience_delete is unavailable: the PEM storage domain is not open')
      }
      const parsed = deleteInputSchema.safeParse(args)
      if (!parsed.success) {
        const details = parsed.error.issues
          .map(issue => `${issue.path.join('.') || '(root)'}: ${issue.message}`)
          .join('; ')
        throw new Error(`invalid delete input: ${details}`)
      }
      const { itemId } = parsed.data

      const item = await scopedSnapshot(ctx, exec, store, itemId)
      if (!canDelete(item)) {
        throw new Error(`only retired experiences can be deleted; this experience is in state '${item.state}'`)
      }

      await approveSnapshot(ctx, exec, 'experience_delete',
        `Permanently delete the experience "${item.title}" (${itemId}) from the PEM store`, item)

      // Retired is terminal. Concurrent deletes are settled by the domain's boolean result.
      const current = store.items.get(itemId)
      checkSnapshot(current, item)
      if (!canDelete(current)) throw new Error('stale_review')
      if (!await store.items.delete(itemId)) throw new Error('not_found')
      return { success: true, itemId }
    },
  })
}
