/**
 * PEM — Procedural Experience Memory
 *
 * Host-only entry point. Registers seven tools — `experience_ping`,
 * `experience_record`, `experience_get`, `experience_search`,
 * `experience_list`, `experience_review`, and `experience_delete` — and opens
 * the `pem` storage domain once for the plugin's lifetime, closing it again on
 * unload.
 */

import { classifyError, createDiagnostics } from './autonomous/diagnostics.js'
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
export const inject = ['tools', 'storageDomain']

const PEM_VERSION = '0.9.1'

function defineExperiencePingTool(getHealth) {
  return defineTool({
    name: 'experience_ping',
    description:
      'Check that the PEM host plugin is loaded, its tools are registered, '
      + 'and whether persistent storage and autonomous learning are active. '
      + 'Takes no arguments and returns status, name, version, and health flags.',
    parameters: {},
    output: {
      schema: {
        type: 'object',
        properties: {
          status: { type: 'string', enum: ['ok', 'degraded'], required: true },
          plugin: { type: 'string', const: 'PEM', required: true },
          version: { type: 'string', const: PEM_VERSION, required: true },
          storageReady: { type: 'boolean', required: true },
          autonomyInstalled: { type: 'boolean', required: true },
          diagnosticsEnabled: { type: 'boolean', required: true },
          issue: { type: 'string' },
        },
        additionalProperties: false,
      },
      render: (_args, value) => [
        { type: 'text', text: JSON.stringify(value, null, 2) },
      ],
    },
    async execute() {
      const health = getHealth()
      return {
        status: health.storageReady && health.autonomyInstalled ? 'ok' : 'degraded',
        plugin: 'PEM',
        version: PEM_VERSION,
        storageReady: health.storageReady,
        autonomyInstalled: health.autonomyInstalled,
        diagnosticsEnabled: health.diagnosticsEnabled,
        ...(health.issue ? { issue: health.issue } : {}),
      }
    },
  })
}

export async function apply(ctx, config = {}) {
  const diag = createDiagnostics(config, { version: PEM_VERSION })
  const health = {
    storageReady: false,
    autonomyInstalled: false,
    diagnosticsEnabled: diag.enabled,
    issue: undefined,
  }
  ctx.tools.register(defineExperiencePingTool(() => health))

  const storageDomain = ctx.get('storageDomain')
  if (storageDomain === undefined) {
    health.issue = 'storageDomain service is unavailable'
    ctx.logger.warn('pem: ctx.storageDomain is unavailable; the PEM experience tools are disabled')
    diag.record('startup', {
      storageReady: false,
      autonomyInstalled: false,
      errorClass: 'storage_unavailable',
      errorDetail: health.issue,
    })
    await diag.flush()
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
    const classified = classifyError(error)
    health.issue = `${classified.errorClass}: ${classified.errorDetail}`
    ctx.logger.warn(`pem: failed to open the 'pem' storage domain: ${classified.errorDetail}`)
    diag.record('startup', {
      storageReady: false,
      autonomyInstalled: false,
      ...classified,
    })
    await diag.flush()
    ctx.tools.register(defineExperienceRecordTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceGetTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceSearchTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceListTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceReviewTool({ ctx, store: undefined }))
    ctx.tools.register(defineExperienceDeleteTool({ ctx, store: undefined }))
    return
  }

  health.storageReady = true
  const drain = installAutonomy(ctx, store, config, diag)
  health.autonomyInstalled = true
  diag.record('startup', {
    storageReady: true,
    autonomyInstalled: true,
    autoExtract: config.autoExtract !== false,
    autoRecall: config.autoRecall !== false,
    errorRecall: config.errorRecall !== false,
    rerank: config.rerank === 'off' ? 'off' : 'auto',
    conserve: config.conserve !== false,
  })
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
