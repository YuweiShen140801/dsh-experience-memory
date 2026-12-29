/**
 * PEM v0.7 — autonomous trace observation, layered extraction with Top-3
 * existing memory context, and add / merge / supersede persistence.
 */

import { BlockAssembler, createUserMessage } from '@deepseek-ai/dsh-llm'
import { effectiveTrustLevel, originOf, recordConflict, statsOf } from '../lifecycle.js'
import { searchItems } from '../retrieval.js'
import { buildExperienceItem } from '../storage.js'
import { extractionInstruction, planExtraction, validateExtraction } from './policy.js'

const sensitive = /(?:\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]|(?:密码|密钥|令牌)\s*[:：=是]|\bBearer\s+|\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|-----BEGIN .*PRIVATE KEY|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b1[3-9]\d{9}\b)/i
const transient = /取消操作|拒绝授权|用户拒绝|\b(cancelled|canceled|user denied|user rejected|aborted)\b/i
const scrub = s => s.replace(/\/(Users|home)\/[^/\s]+/g, '/$1/<user>')

export function textOf(content) {
  return content?.filter(b => b.type === 'text').map(b => b.text).join('\n').trim() ?? ''
}

export function isPrivate(query) {
  return sensitive.test(query) || /不要(?:记录|记住|保存|提取)|别记住|do not (?:remember|store|save)/i.test(query)
}

export function observe(trace, type, data) {
  if (type === 'assistant/message') {
    // Only public text from the last assistant message. Never read reasoning blocks.
    const answer = textOf(data.message.content)
    if (sensitive.test(answer)) trace.private = true
    trace.answer = !trace.private && answer.length <= 4000 ? scrub(answer) : ''
    return
  }
  if (type === 'tool/call') {
    if (trace.calls.has(data.callId) || trace.calls.size >= 64) throw new Error('invalid call sequence')
    trace.calls.set(data.callId, data)
    return
  }
  if (type !== 'tool/result') return
  const msg = data.message
  const call = trace.calls.get(msg.toolCallId)
  if (!call || call.step !== data.step || trace.seen.has(msg.toolCallId)) return
  trace.seen.add(msg.toolCallId)
  if (call.name.startsWith('experience_') || typeof msg.isError !== 'boolean') return
  const output = textOf(msg.content)
  const args = typeof call.arguments === 'string' ? call.arguments : JSON.stringify(call.arguments)
  if (!output || !args) return
  if (sensitive.test(args) || sensitive.test(output)) {
    trace.private = true
    return
  }
  const ok = !msg.isError
  const cancelled = !ok && transient.test(output)
  const cleanArgs = scrub(args)
  const cleanOutput = scrub(output)
  const id = 'r' + (trace.results.length + 1)
  trace.results.push({
    id,
    tool: call.name,
    step: call.step,
    args: cleanArgs,
    output: cleanOutput,
    ok,
    cancelled,
  })
  trace.refs.set(id, msg.toolCallId)

  // Track real tool errors for mid-turn pitfall recall and post-injection conflict feedback.
  if (!ok && !cancelled) {
    const errRecord = {
      tool: call.name,
      step: data.step,
      args: cleanArgs.slice(0, 600),
      error: cleanOutput.slice(0, 800),
    }
    trace.pendingError = errRecord
    trace.errors?.push(errRecord)
  }
}

function summarizeExisting(items, trace) {
  const byId = new Map()
  // Always surface items recalled in the current or previous turn so user corrections
  // or contradictions can cleanly merge or supersede them.
  const priorityIds = [
    ...(trace.recalledIds ? [...trace.recalledIds] : []),
    ...(trace.previous?.recalledIds ?? []),
  ]
  for (const id of priorityIds) {
    const found = items.find(i => i.itemId === id && i.workspaceId === trace.workspaceId)
    if (found && effectiveTrustLevel(found) !== 'disabled') byId.set(found.itemId, found)
  }

  const queryParts = [
    trace.query,
    ...trace.results.slice(-3).map(r => `${r.tool} ${r.output.slice(0, 200)}`),
  ]
  const { results } = searchItems(items, queryParts.join('\n'), {
    workspaceId: trace.workspaceId,
    limit: 3,
    includeObserve: true,
  })
  for (const { item } of results) {
    if (byId.size >= 3) break
    if (!byId.has(item.itemId)) byId.set(item.itemId, item)
  }

  return [...byId.values()].slice(0, 3).map(item => ({
    id: item.itemId,
    trustLevel: effectiveTrustLevel(item),
    origin: originOf(item),
    kind: item.kind,
    title: item.title,
    when: item.when,
    unless: item.unless ?? [],
    steps: item.content,
    checks: item.checks ?? [],
  }))
}

export async function learn(ctx, trace, existingItems, signal, options = {}) {
  const previous = trace.previous
    ? { ...trace.previous, scope: trace.workspaceId, private: false }
    : undefined
  const packet = planExtraction({
    turn: trace.turn,
    scope: trace.workspaceId,
    private: !!trace.private,
    query: scrub(trace.query),
    answer: trace.answer || '',
    previous,
    results: trace.results,
    recalled: (trace.recalledIds?.size ?? 0) > 0,
  }, trace.budget, { conserve: options.conserve !== false })

  if (packet.route === 'skip') {
    ctx.logger.info('pem: skip=' + packet.reason)
    return
  }

  const existing = summarizeExisting(existingItems, trace)
  const existingIds = new Set(existing.map(e => e.id))
  const input = JSON.stringify({ task: scrub(trace.query), ...packet, existing })
  const { provider, model } = trace.selection
  const llm = ctx.get('llm')
  if (!llm) return

  ctx.logger.info('pem: trigger=' + packet.route)
  const call = await llm.prepareCall({ provider, model, maxTokens: 2048 }, signal)
  const messages = [createUserMessage({
    content: [{ type: 'text', text: input }],
    source: { kind: 'pem-extraction' },
  })]
  const assembler = new BlockAssembler()
  const start = Date.now()
  for await (const chunk of call.stream({
    ...call.config,
    system: extractionInstruction,
    messages,
    sessionId: trace.sessionId,
    purpose: 'pem-extraction',
    signal,
  })) {
    signal.throwIfAborted()
    assembler.push(chunk)
  }
  ctx.logger.info(
    `pem: extraction elapsedMs=${Date.now() - start} tokens=${assembler.usage?.totalTokens ?? 'unknown'}`,
  )
  if (assembler.finish.kind !== 'stop') return

  const raw = textOf(assembler.blocks()).trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1')
  const parsed = JSON.parse(raw)
  const mutation = validateExtraction(packet, parsed, existingIds)
  if (!mutation) return
  if (sensitive.test(JSON.stringify(mutation.record))) return

  const evidenceCalls = mutation.evidenceIds.map(id => trace.refs.get(id)).filter(Boolean)
  return {
    ...mutation,
    ...(evidenceCalls.length && { evidenceCalls }),
    ...(mutation.evidenceIds.includes('p1') && trace.previous && { previousTurn: trace.previous.turn }),
  }
}

/** Persist an `add`, `merge`, or `supersede` extraction mutation cleanly. */
export async function applyMutation(store, trace, mutation, nowIso = new Date().toISOString()) {
  const { action, targetId, record, ...provenance } = mutation
  const all = Array.from(store.items.entries(), ([, item]) => item)

  if (action === 'merge' && targetId) {
    const existing = store.items.get(targetId)
    if (existing && existing.workspaceId === trace.workspaceId) {
      await store.items.update(targetId, current => {
        const upgrading = provenance.trustLevel === 'active'
          && effectiveTrustLevel(current) !== 'active'
        const nextTrust = current.trustLevel === 'active' || provenance.trustLevel === 'active'
          ? 'active'
          : provenance.trustLevel
        const mergedCalls = [...new Set([
          ...(current.evidenceCalls ?? []),
          ...(provenance.evidenceCalls ?? []),
        ])]
        const mergedUnless = [...new Set([...(current.unless ?? []), ...(record.unless ?? [])])]
        const stats = statsOf(current)
        return {
          ...current,
          version: current.version + 1,
          kind: record.kind,
          title: record.title,
          when: record.when,
          unless: mergedUnless,
          content: record.content,
          checks: record.checks,
          expectedEffect: record.expectedEffect,
          trustLevel: nextTrust,
          origin: upgrading ? provenance.origin : originOf(current),
          policy: provenance.policy,
          triggerReason: provenance.triggerReason,
          evidenceIds: provenance.evidenceIds,
          ...(mergedCalls.length && { evidenceCalls: mergedCalls }),
          stats: upgrading ? { ...stats, conflicts: 0, lastValidatedAt: nowIso } : { ...stats, lastValidatedAt: nowIso },
          updatedAt: nowIso,
        }
      })
      return
    }
  }

  // Exact duplicate guard for `add` / fallback.
  const duplicate = all.some(
    item =>
      item.workspaceId === trace.workspaceId
      && effectiveTrustLevel(item) !== 'disabled'
      && item.when === record.when
      && JSON.stringify(item.content) === JSON.stringify(record.content),
  )
  if (duplicate) return

  const supersedes = action === 'supersede' && targetId ? [targetId] : undefined
  const item = {
    ...buildExperienceItem(record, trace.workspaceId, nowIso),
    createdBy: 'automatic',
    sourceSession: trace.sessionId,
    sourceTurn: trace.turn,
    ...provenance,
    ...(supersedes ? { supersedes } : {}),
  }
  await store.items.put(item.itemId, item)

  if (action === 'supersede' && targetId) {
    const old = store.items.get(targetId)
    if (old && old.workspaceId === trace.workspaceId) {
      await store.items.update(targetId, current => recordConflict(current, nowIso, { forceDisable: true }))
    }
  }
}
