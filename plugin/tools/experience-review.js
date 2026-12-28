/**
 * PEM — `experience_review` tool: change an experience's lifecycle state.
 * Every transition is gated by an one-time approval through the DSH
 * approval service, and applied atomically via the domain's `update`.
 */

import { defineTool } from '@deepseek-ai/dsh-tools'
import { approveSnapshot, checkSnapshot, scopedSnapshot } from '../storage.js'
import {
  EXPERIENCE_STATES,
  REVIEW_ACTIONS,
  REVIEWED_BY,
  applyTransition,
  transitionState,
} from '../lifecycle.js'
import { reviewInputSchema } from '../schema.js'

/**
 * @param ctx - the plugin context (for workspace resolution and approval).
 * @param store - the open PEM store, or `undefined` while unavailable.
 */
export function defineExperienceReviewTool({ ctx, store }) {
  return defineTool({
    name: 'experience_review',
    description:
      'Review an experience by moving it to a new lifecycle state (accept, reject, suspend, restore, retire). '
      + 'Requires one-time DSH approval, and only legal state transitions are allowed; every change is appended to the review history.',
    parameters: {
      itemId: {
        type: 'string',
        required: true,
        description: 'The id of the experience to review.',
      },
      action: {
        type: 'string',
        enum: REVIEW_ACTIONS,
        required: true,
        description: 'The review action to apply.',
      },
      reason: {
        type: 'string',
        required: true,
        description: 'Why this review action is being applied (non-empty).',
      },
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          success: { type: 'boolean', const: true },
          itemId: { type: 'string' },
          state: { type: 'string', enum: EXPERIENCE_STATES },
          version: { type: 'integer' },
        },
        additionalProperties: false,
      },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    },
    async execute(args, exec) {
      if (store === undefined) {
        throw new Error('experience_review is unavailable: the PEM storage domain is not open')
      }
      const parsed = reviewInputSchema.safeParse(args)
      if (!parsed.success) {
        const details = parsed.error.issues
          .map(issue => `${issue.path.join('.') || '(root)'}: ${issue.message}`)
          .join('; ')
        throw new Error(`invalid review input: ${details}`)
      }
      const { itemId, action, reason } = parsed.data

      const item = await scopedSnapshot(ctx, exec, store, itemId)
      const preliminary = transitionState(item.state, action)
      if (preliminary.error !== undefined) throw new Error(preliminary.error)

      await approveSnapshot(ctx, exec, 'experience_review',
        `Review "${item.title}" (${itemId}): ${action} (${item.state} → ${preliminary.toState}). Reason: ${reason}`, item)

      const updated = await store.items.update(itemId, (current) => {
        exec.signal.throwIfAborted()
        checkSnapshot(current, item)
        const result = applyTransition(current, action, reason, REVIEWED_BY, new Date().toISOString())
        if (result.error !== undefined) throw new Error(result.error)
        return result.item
      })
      return { success: true, itemId, state: updated.state, version: updated.version }
    },
  })
}
