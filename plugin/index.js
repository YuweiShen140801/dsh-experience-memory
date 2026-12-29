/**
 * PEM — Procedural Experience Memory
 *
 * Host-only entry point. Registers seven tools — `experience_ping`,
 * `experience_record`, `experience_get`, `experience_search`,
 * `experience_list`, `experience_review`, and `experience_delete` — and opens
 * the `pem` storage domain once for the plugin's lifetime, closing it again on
 * unload.
 */

import { installAutonomy } from './autonomous/index.js'
import { defineTool } from '@deepseek-ai/dsh-tools'
import { openPemStore } from './storage.js'
import { defineExperienceRecordTool } from './tools/experience-record.js'
import { defineExperienceGetTool } from './tools/experience-get.js'
import { defineExperienceSearchTool } from './tools/experience-search.js'
import { defineExperienceListTool } from './tools/experience-list.js'
import { defineExperienceReviewTool } from './tools/experience-review.js'
import { defineExperienceDeleteTool } from './tools/experience-delete.js'

export const name = 'pem'
export const inject = ['tools']

const PEM_VERSION = '0.5.0'

const experiencePing = defineTool({
  name: 'experience_ping',
  description:
    'Check that the PEM host plugin is loaded and its tools are registered. '
    + 'Takes no arguments and returns the plugin status, name, and version.',
  parameters: {},
  output: {
    schema: {
      type: 'object',
      properties: {
        status: { type: 'string', const: 'ok', required: true },
        plugin: { type: 'string', const: 'PEM', required: true },
        version: { type: 'string', const: PEM_VERSION, required: true },
      },
      additionalProperties: false,
    },
    render: (_args, value) => [
      { type: 'text', text: JSON.stringify(value, null, 2) },
    ],
  },
  async execute() {
    return { status: 'ok', plugin: 'PEM', version: PEM_VERSION }
  },
})

export async function apply(ctx, config = {}) {
  ctx.tools.register(experiencePing)

  const storageDomain = ctx.get('storageDomain')
  if (storageDomain === undefined) {
    ctx.logger.warn('pem: ctx.storageDomain is unavailable; the PEM experience tools are disabled')
    ctx.tools.register(defineExperienceRecordTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceGetTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceSearchTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceListTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceReviewTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceDeleteTool({ ctx, store: undefined }))
    return
  }

  let store
  try {
    store = await openPemStore(storageDomain)
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error)
    ctx.logger.warn(`pem: failed to open the 'pem' storage domain: ${message}`)
    ctx.tools.register(defineExperienceRecordTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceGetTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceSearchTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceListTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceReviewTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceDeleteTool({ ctx, store: undefined }))
    return
  }

  const drain = installAutonomy(ctx, store, config)
  ctx.effect(() => async () => {
    await drain()
    await store.close()
  }, 'pem.domainClose')
  ctx.tools.register(defineExperienceRecordTool({ ctx, store }))
  ctx.tools.register(defineExperienceGetTool({ ctx, store }))
  ctx.tools.register(defineExperienceSearchTool({ ctx, store }))
  ctx.tools.register(defineExperienceListTool({ ctx, store }))
  ctx.tools.register(defineExperienceReviewTool({ ctx, store }))
  ctx.tools.register(defineExperienceDeleteTool({ ctx, store }))
}
