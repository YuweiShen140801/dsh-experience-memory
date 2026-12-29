/**
 * PEM — `experience_record` tool: write one manually captured experience into
 * the persistent PEM store, scoped to the current workspace.
 */

import { defineTool } from '@deepseek-ai/dsh-tools'
import { buildExperienceItem, resolveWorkspaceId } from '../storage.js'
import { EXPERIENCE_KINDS, recordInputSchema } from '../schema.js'

/**
 * @param ctx - the plugin context (for workspace resolution).
 * @param store - the open PEM store, or `undefined` while unavailable.
 */
export function defineExperienceRecordTool({ ctx, store }) {
  return defineTool({
    name: 'experience_record',
    description:
      'Record a manually captured procedural experience (a strategy, pitfall, or workflow) into the PEM persistent store for the current workspace. '
      + 'In v0.7 the record is immediately active (`origin: manual`) for search and recall without pre-use approval, and can be suspended or retired anytime via experience_review.',
    parameters: {
      kind: {
        type: 'string',
        enum: EXPERIENCE_KINDS,
        required: true,
        description: 'The kind of experience being recorded.',
      },
      title: {
        type: 'string',
        required: true,
        description: 'A short, non-empty title for the experience.',
      },
      when: {
        type: 'string',
        required: true,
        description: 'When this experience applies (non-empty).',
      },
      preconditions: {
        type: 'array',
        items: { type: 'string' },
        description: 'Conditions that must hold before applying this experience.',
      },
      unless: {
        type: 'array',
        items: { type: 'string' },
        description: 'Conditions under which this experience does not apply.',
      },
      content: {
        type: 'array',
        items: { type: 'string' },
        required: true,
        description: 'Ordered steps or description of the experience (non-empty).',
      },
      expectedEffect: {
        type: 'string',
        required: true,
        description: 'The effect expected from applying the experience (non-empty).',
      },
      checks: {
        type: 'array',
        items: { type: 'string' },
        description: 'Checks to verify the experience worked.',
      },
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          success: { type: 'boolean', const: true },
          itemId: { type: 'string' },
          version: { type: 'integer', const: 1 },
          state: { type: 'string', const: 'candidate' },
        },
        additionalProperties: false,
      },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    },
    async execute(args, exec) {
      if (store === undefined) {
        throw new Error('experience_record is unavailable: the PEM storage domain is not open')
      }
      const parsed = recordInputSchema.safeParse(args)
      if (!parsed.success) {
        const details = parsed.error.issues
          .map(issue => `${issue.path.join('.') || '(root)'}: ${issue.message}`)
          .join('; ')
        throw new Error(`invalid experience input: ${details}`)
      }
      const resolved = await resolveWorkspaceId(ctx, exec.agent)
      if (resolved.error !== undefined) throw new Error(resolved.error)
      const item = buildExperienceItem(parsed.data, resolved.workspaceId)
      await store.items.put(item.itemId, item)
      return { success: true, itemId: item.itemId, version: item.version, state: item.state }
    },
  })
}
