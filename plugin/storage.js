/**
 * PEM — persistent storage over the DSH `ctx.storageDomain` facility.
 *
 * The domain is declared once, opened once per plugin activation, and closed by
 * the plugin disposer. Workspace identity is derived from the calling agent's
 * trusted runtime context (never from tool arguments), and a failure to resolve
 * it never degrades into shared/global storage.
 */

import { isDeepStrictEqual } from 'node:util'
import { randomUUID } from 'node:crypto'
import { defineDomain, domainTable } from '@deepseek-ai/dsh-storage-domain'
import { assertSameWorkspace, authorize, requireWorkspaceId } from './lifecycle.js'
import { experienceItemSchema } from './schema.js'

/** The PEM domain declaration: name `pem`, version `1`, one `items` table. */
export const pemDomainSpec = defineDomain({
  name: 'pem',
  version: 1,
  tables: {
    items: domainTable(experienceItemSchema),
  },
})

/**
 * Open the PEM domain and return a store handle owning its lifecycle.
 * The caller must invoke `close()` on unload so the domain name frees and the
 * backend unit is released; the facility also rejects a second open of the same
 * name while it is still open.
 * @param storageDomain - the `ctx.storageDomain` facility.
 * @returns `{ items, close }`, where `items` is the `items` table handle.
 */
export async function openPemStore(storageDomain) {
  const domain = await storageDomain.open(pemDomainSpec)
  const items = domain.table('items')
  return {
    items,
    close() {
      return domain.close()
    },
  }
}

/**
 * Build a complete, schema-valid `ExperienceItem` from validated tool input.
 * `itemId` is generated here (guaranteed unique); `version` starts at 1;
 * `state` is `candidate`; timestamps are ISO 8601; `createdBy` is `manual`.
 * @param input - parsed `recordInputSchema` data.
 * @param workspaceId - workspace identity resolved from the runtime context.
 * @returns the full item to store.
 */
export function buildExperienceItem(input, workspaceId, now = new Date().toISOString()) {
  return {
    itemId: randomUUID(),
    version: 1,
    kind: input.kind,
    title: input.title,
    when: input.when,
    ...(input.retrieval && { retrieval: input.retrieval }),
    preconditions: input.preconditions ?? [],
    unless: input.unless ?? [],
    content: input.content,
    expectedEffect: input.expectedEffect,
    checks: input.checks ?? [],
    state: 'candidate',
    trustLevel: 'active',
    origin: 'manual',
    stats: { hits: 0, conflicts: 0 },
    createdAt: now,
    updatedAt: now,
    createdBy: 'manual',
    workspaceId: requireWorkspaceId(workspaceId),
    reviewHistory: [],
  }
}

/**
 * Resolve the current workspace id from the trusted runtime context of the
 * calling agent. Never trusts a model-supplied value, and never falls back to a
 * global/shared store: on any gap it returns `{ error }` with the reason.
 * @param ctx - the plugin context.
 * @param agent - the agent on whose behalf the tool call runs (`exec.agent`).
 * @returns `{ workspaceId }` or `{ error }`.
 */
export async function resolveWorkspaceId(ctx, agent) {
  if (!agent) {
    return { error: 'cannot determine the workspace identity: this tool call has no calling agent' }
  }
  const workspaceRegistry = ctx.get('workspaceRegistry')
  if (workspaceRegistry === undefined) {
    return { error: 'cannot determine the workspace identity: the workspaceRegistry service is unavailable' }
  }

  const workingDirectory = ctx.get('workingDirectory')
  const session = agent.session
  let cwd = session?.header?.cwd
  if (typeof cwd !== 'string' || cwd.length === 0) {
    cwd = workingDirectory !== undefined ? workingDirectory.get(session) : undefined
  }
  if (typeof cwd !== 'string' || cwd.length === 0) {
    return { error: 'cannot determine the workspace identity: the session has no working directory' }
  }

  let workspace
  try {
    workspace = await workspaceRegistry.resolveByPath(cwd)
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error)
    return { error: `cannot determine the workspace identity: resolving '${cwd}' failed: ${message}` }
  }
  if (!workspace) {
    return {
      error: `cannot determine the workspace identity: no workspace owns the session directory '${cwd}'; refusing to fall back to shared storage`,
    }
  }
  try {
    return { workspaceId: requireWorkspaceId(workspace.id) }
  } catch {
    return { error: 'cannot determine the workspace identity: invalid workspaceId' }
  }
}

/** Capture the immutable domain record whose state the approval prompt describes. */
export async function scopedSnapshot(ctx, exec, store, itemId) {
  const resolved = await resolveWorkspaceId(ctx, exec.agent)
  if (resolved.error) throw new Error(resolved.error)
  const item = store.items.get(itemId)
  const access = assertSameWorkspace(item, resolved.workspaceId)
  if (access.error) throw new Error(access.error)
  return structuredClone(item)
}

/** Compare the entire record, including history. State can change back within one millisecond. */
export function checkSnapshot(current, snapshot) {
  const access = assertSameWorkspace(current, snapshot.workspaceId)
  if (access.error) throw new Error(access.error)
  if (!isDeepStrictEqual(current, snapshot)) {
    throw new Error('stale_review: experience changed, review the latest record and request approval again')
  }
}

/** DSH only returns an outcome. Re-resolve the actor's scope after waiting for that decision. */
export async function approveSnapshot(ctx, exec, toolName, reason, snapshot) {
  const approval = ctx.get('approval')
  if (!approval) throw new Error('DSH approval service unavailable')
  const outcome = await approval.request({
    agent: exec.agent,
    toolName,
    callId: exec.callId,
    reason,
    signal: exec.signal,
  })
  const auth = authorize(outcome, toolName)
  if (auth.error) throw new Error(auth.error)
  const resolved = await resolveWorkspaceId(ctx, exec.agent)
  exec.signal.throwIfAborted()
  if (resolved.error || resolved.workspaceId !== snapshot.workspaceId) {
    throw new Error('not_found')
  }
}
