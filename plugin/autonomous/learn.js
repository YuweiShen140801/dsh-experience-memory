// Observe bounded evidence per tool result, with turn-wide provenance.
import { createHash } from 'node:crypto'
import { BlockAssembler, createUserMessage } from '@deepseek-ai/dsh-llm'
import { effectiveTrustLevel, originOf, recordConflict, statsOf } from '../lifecycle.js'
import { searchItems } from '../retrieval.js'
import { buildExperienceItem } from '../storage.js'
import { classifyError } from './diagnostics.js'
import {
  buildMacroPayload,
  diagnoseMacroExtraction,
  MACRO_EXTRACTION_INSTRUCTION,
  observeMacroEvent,
} from './macro.js'
import { diagnoseExtraction, extractionInstruction, parseModelJson, planExtraction } from './policy.js'

const sensitive = /(?:\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]|(?:密码|密钥|令牌)\s*[:：=是]|\bBearer\s+|\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|-----BEGIN .*PRIVATE KEY|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dX](?!\d))/i
const transient = /取消操作|拒绝授权|用户拒绝|\b(cancelled|canceled|user denied|user rejected|aborted)\b/i
const failureTrailer = /(?:\n|^)\[(?:exit code:\s*[1-9]\d*|killed by signal:\s*[A-Z0-9_+-]+|timed out[^\]]*|status:\s*(?:failed|error|timed_out|killed)[^\]]*)\]\s*$/i
const scrub = s => s.replace(/\/(Users|home)\/[^/\s]+/g, '/$1/<user>')

const MAX_INFLIGHT_CALLS = 128

export function detectToolFailure(isError, rawOutput) {
  if (isError) return { failed: true, reason: 'is_error_flag' }
  if (typeof rawOutput !== 'string' || !rawOutput) return { failed: false, reason: undefined }
  const match = rawOutput.slice(-300).match(failureTrailer)
  if (match) return { failed: true, reason: match[0].trim() }
  return { failed: false, reason: undefined }
}

function clipPreservingTail(text, maxLen, keepTail) {
  if (text.length <= maxLen) return text
  if (!keepTail || maxLen < 400) return text.slice(0, maxLen)
  const tailLen = Math.min(290, Math.floor(maxLen / 3))
  const headLen = maxLen - tailLen - 5
  return `${text.slice(0, headLen)}\n...\n${text.slice(-tailLen)}`
}

export function textOf(content) {
  return content?.filter(b => b.type === 'text').map(b => b.text).join('\n').trim() ?? ''
}

export function isPrivate(query) {
  return sensitive.test(query) || /不要(?:记录|记住|保存|提取)|别记住|do not (?:remember|store|save)/i.test(query)
}

// Keep the gap explicit: success after a withheld operation cannot prove recovery.
// Later assistant prose may restate private material, including in the next turn.
function isolate(trace) {
  trace.epoch++
  trace.answer = ''
  trace.pendingError = undefined
}

export function observe(trace, type, data) {
  if (trace.private) return
  if (type === 'assistant/message') {
    const answer = textOf(data.message.content)
    if (sensitive.test(answer)) return isolate(trace)
    trace.answer = !trace.epoch && answer.length <= 4000 ? scrub(answer) : ''
    return
  }
  if (type === 'tool/call') {
    if (trace.calls.has(data.callId) || trace.calls.size >= MAX_INFLIGHT_CALLS) {
      throw new Error('invalid call sequence')
    }
    const args = typeof data.arguments === 'string' ? data.arguments : JSON.stringify(data.arguments)
    if (sensitive.test(args) || sensitive.test(data.name)) {
      isolate(trace)
      trace.calls.set(data.callId, { step: data.step, withheld: true })
    } else {
      trace.calls.set(data.callId, { step: data.step, name: data.name, args })
    }
    return
  }
  if (type !== 'tool/result') return
  const msg = data.message
  const call = trace.calls.get(msg.toolCallId)
  if (!call || call.step !== data.step || trace.seen.has(msg.toolCallId)) return
  trace.calls.delete(msg.toolCallId)
  trace.seen.add(msg.toolCallId)
  if (call.withheld) return
  const output = textOf(msg.content)
  if (sensitive.test(output)) return isolate(trace)
  const { args } = call
  if (!output || !args || call.name.startsWith('experience_') || typeof msg.isError !== 'boolean') return
  const failure = detectToolFailure(msg.isError, output)
  const ok = !failure.failed
  const cancelled = !ok && transient.test(output)
  const cleanArgs = scrub(args)
  const cleanOutput = scrub(output)

  if (cancelled) return
  const preserveTail = !ok && failure.reason !== 'is_error_flag'
  const id = 'r' + (++trace.resultCount)
  trace.results.push({
    id, tool: call.name, step: call.step, ok, epoch: trace.epoch,
    args: cleanArgs.slice(0, 1200),
    output: clipPreservingTail(cleanOutput, 1200, preserveTail),
    truncated: cleanArgs.length > 1200 || cleanOutput.length > 1200,
  })
  trace.refs.set(id, msg.toolCallId)

  if (trace.macro) {
    observeMacroEvent(trace.macro, {
      callId: msg.toolCallId,
      turn: trace.turn,
      step: call.step,
      tool: call.name,
      args: cleanArgs,
      rawOutput: cleanOutput,
      ok,
      failReason: failure.reason,
    })
  }

  if (!ok) {
    const errRecord = {
      tool: call.name,
      step: data.step,
      args: cleanArgs.slice(0, 600),
      error: clipPreservingTail(cleanOutput, 800, true),
    }
    trace.pendingError = errRecord
    trace.errors?.push(errRecord)
  }
}

function summarizeExisting(items, trace) {
  const byId = new Map()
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
  const diag = options.diag
  const timing = options.timing ?? 'mid_turn'
  const segmentTools = trace.results.length
  const truncatedCount = trace.results.filter(r => r.truncated).length
  const isolatedCount = trace.isolatedCount ?? 0
  const baseFields = {
    sessionId: trace.sessionId,
    turn: trace.turn,
    step: trace.lastStep ?? 0,
    workspaceId: trace.workspaceId,
    timing,
  }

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
  }, trace.fingerprints, { conserve: options.conserve !== false })

  if (packet.route === 'skip') {
    ctx.logger.info('pem: skip=' + packet.reason)
    diag?.record('extract_skip', {
      ...baseFields,
      reason: packet.reason,
      segmentTools,
      truncatedCount,
      isolatedCount,
    })
    return
  }

  const existing = summarizeExisting(existingItems, trace).filter(item => !sensitive.test(JSON.stringify(item)))
  const existingIds = new Set(existing.map(e => e.id))
  const staged = [...trace.recentTitles]
  diag?.record('extract_trigger', {
    ...baseFields,
    route: packet.route,
    segmentTools,
    evidenceCount: packet.evidence.length,
    truncatedCount,
    isolatedCount,
    omittedCount: packet.omitted,
    existingCount: existing.length,
  })
  let page = 0
  for (;;) {
    signal.throwIfAborted()
    page += 1
    const parsed = await requestPage(
      ctx,
      trace,
      { task: scrub(trace.query), ...packet, existing, staged },
      signal,
      diag,
      { ...baseFields, page },
    )
    signal.throwIfAborted()
    if (!parsed) return
    const decisions = Array.isArray(parsed) ? parsed : parsed.decisions ?? [parsed]
    if (!Array.isArray(decisions)) {
      diag?.record('extract_decision', {
        ...baseFields,
        page,
        action: 'invalid',
        outcome: 'rejected',
        reason: 'decisions_not_array',
      })
      return
    }
    const before = staged.length
    for (const decision of decisions) {
      if (decision && typeof decision === 'object' && decision.action === 'skip') {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: 'skip',
          outcome: 'skipped',
          reason: 'model_skip',
        })
        continue
      }
      const checked = diagnoseExtraction(packet, decision, existingIds)
      if (!checked.ok) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: checked.action ?? 'invalid',
          kind: checked.kind,
          outcome: 'rejected',
          reason: checked.reason,
        })
        continue
      }
      const mutation = checked.mutation
      if (sensitive.test(JSON.stringify(mutation.record))) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: mutation.record.kind,
          outcome: 'rejected',
          reason: 'sensitive_record',
        })
        continue
      }
      const { when, content } = mutation.record
      const key = JSON.stringify([when, content])
      if (trace.keys.has(key)) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: mutation.record.kind,
          outcome: 'rejected',
          reason: 'duplicate_in_turn',
        })
        continue
      }
      if (mutation.targetId && trace.targets.has(mutation.targetId)) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: mutation.record.kind,
          targetId: mutation.targetId,
          outcome: 'rejected',
          reason: 'target_already_updated',
        })
        continue
      }
      if (existingItems.some(item => item.workspaceId === trace.workspaceId &&
        effectiveTrustLevel(item) !== 'disabled' && item.when === when &&
        JSON.stringify(item.content) === JSON.stringify(content) && item.itemId !== mutation.targetId)) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: mutation.record.kind,
          outcome: 'rejected',
          reason: 'duplicate_in_store',
        })
        continue
      }
      const evidenceCalls = mutation.evidenceIds.map(id => trace.refs.get(id)).filter(Boolean)
      const saved = await options.save({
        ...mutation,
        ...(evidenceCalls.length && { evidenceCalls }),
        ...(mutation.evidenceIds.includes('p1') && trace.previous && { previousTurn: trace.previous.turn }),
      })
      if (!saved) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: mutation.record.kind,
          trustLevel: mutation.trustLevel,
          origin: mutation.origin,
          targetId: mutation.targetId,
          outcome: 'save_failed',
        })
        continue
      }
      diag?.record('extract_decision', {
        ...baseFields,
        page,
        action: mutation.action,
        kind: mutation.record.kind,
        trustLevel: mutation.trustLevel,
        origin: mutation.origin,
        targetId: mutation.targetId,
        ...(typeof saved === 'string' ? { itemId: saved } : {}),
        outcome: 'saved',
      })
      trace.keys.add(key)
      if (mutation.targetId) trace.targets.add(mutation.targetId)
      staged.push(mutation.record.title)
      trace.recentTitles.push(mutation.record.title)
      if (trace.recentTitles.length > 12) trace.recentTitles.shift()
    }
    const added = staged.length - before
    ctx.logger.info('pem: saved=' + added)
    if (!added || parsed.more !== true) return
  }
}

async function requestPage(ctx, trace, payload, signal, diag, meta = {}, {
  system = extractionInstruction,
  purpose = 'pem-extraction',
  maxTokens = 4096,
} = {}) {
  const input = JSON.stringify(payload)
  const { provider, model } = trace.selection ?? {}
  const llm = ctx.get('llm')
  if (!llm || !provider || !model) {
    diag?.record('llm_call', {
      ...meta,
      purpose,
      provider,
      model,
      ok: false,
      errorClass: !llm ? 'llm_unavailable' : 'missing_model_selection',
    })
    return
  }

  ctx.logger.info(`pem: trigger=${purpose === 'pem-macro-extraction' ? 'macro_workflow' : payload.route}`)
  const start = Date.now()
  const assembler = new BlockAssembler()
  try {
    const call = await llm.prepareCall({ provider, model, maxTokens }, signal)
    const messages = [createUserMessage({
      content: [{ type: 'text', text: input }],
      source: { kind: purpose },
    })]
    for await (const chunk of call.stream({
      ...call.config,
      system,
      messages,
      sessionId: trace.sessionId,
      purpose,
      signal,
    })) {
      signal.throwIfAborted()
      assembler.push(chunk)
    }
  } catch (error) {
    const elapsedMs = Date.now() - start
    diag?.record('llm_call', {
      ...meta,
      purpose,
      provider,
      model,
      ok: false,
      elapsedMs,
      ...classifyError(error),
    })
    throw error
  }

  const elapsedMs = Date.now() - start
  const usage = assembler.usage
  const finishKind = assembler.finish?.kind ?? 'unknown'
  ctx.logger.info(
    `pem: ${purpose} elapsedMs=${elapsedMs} tokens=${usage?.totalTokens ?? 'unknown'} finish=${finishKind}`,
  )
  if (finishKind !== 'stop') {
    const failure = assembler.finish?.failure
    ctx.logger.warn(`pem: incomplete ${purpose} page finish=${finishKind}`)
    diag?.record('llm_call', {
      ...meta,
      purpose,
      provider,
      model,
      ok: false,
      elapsedMs,
      inputTokens: usage?.inputTokens,
      outputTokens: usage?.outputTokens,
      totalTokens: usage?.totalTokens,
      finishKind,
      ...(failure ? classifyError(failure) : { errorClass: finishKind === 'max-tokens' ? 'max_tokens' : 'incomplete_finish' }),
    })
    return
  }

  const raw = textOf(assembler.blocks())
  try {
    const parsed = parseModelJson(raw)
    diag?.record('llm_call', {
      ...meta,
      purpose,
      provider,
      model,
      ok: true,
      elapsedMs,
      inputTokens: usage?.inputTokens,
      outputTokens: usage?.outputTokens,
      totalTokens: usage?.totalTokens,
      finishKind,
    })
    return parsed
  } catch (error) {
    diag?.record('llm_call', {
      ...meta,
      purpose,
      provider,
      model,
      ok: false,
      elapsedMs,
      inputTokens: usage?.inputTokens,
      outputTokens: usage?.outputTokens,
      totalTokens: usage?.totalTokens,
      finishKind,
      ...classifyError(error),
    })
    throw error
  }
}

function selectExistingWorkflows(existingItems, workspaceId, maxChars = 4000) {
  const candidates = existingItems
    .filter(item =>
      item.workspaceId === workspaceId
      && item.kind === 'workflow'
      && effectiveTrustLevel(item) !== 'disabled',
    )
    .sort((a, b) => String(b.updatedAt ?? '').localeCompare(String(a.updatedAt ?? '')))
  const selected = []
  let used = 0
  for (const item of candidates) {
    const summary = {
      id: item.itemId,
      title: item.title,
      when: item.when,
      unless: item.unless ?? [],
      steps: item.content,
      checks: item.checks ?? [],
    }
    const serialized = JSON.stringify(summary)
    if (sensitive.test(serialized)) continue
    if (selected.length && used + serialized.length > maxChars) break
    selected.push(summary)
    used += serialized.length
  }
  return selected
}

export async function learnMacro(ctx, trace, existingItems, signal, options = {}) {
  const macro = trace.macro
  const diag = options.diag
  const timing = options.timing ?? 'turn_end'
  const maxTokens = Number.isInteger(options.maxTokens) ? options.maxTokens : 8192
  const baseFields = {
    sessionId: trace.sessionId,
    turn: trace.turn,
    step: trace.lastStep ?? 0,
    workspaceId: trace.workspaceId,
    timing,
  }
  if (!macro || trace.private) return

  const existingWorkflows = selectExistingWorkflows(existingItems, trace.workspaceId)
  const staged = [...trace.recentTitles]
  const { payload: initialPayload, milestoneMap } = buildMacroPayload(macro, existingWorkflows, staged)
  const skeletonKey = createHash('sha256').update(JSON.stringify({
    ...initialPayload,
    staged: undefined,
  })).digest('hex')
  if (macro.lastDigest === skeletonKey) {
    diag?.record('macro_extract_skip', { ...baseFields, reason: 'duplicate_skeleton' })
    return
  }
  if (sensitive.test(JSON.stringify(initialPayload))) {
    diag?.record('macro_extract_skip', { ...baseFields, reason: 'sensitive_payload' })
    return
  }

  diag?.record('macro_extract_trigger', {
    ...baseFields,
    totalSafeTools: initialPayload.totalSafeTools,
    isolatedCount: initialPayload.isolatedToolCount,
    outlineCount: initialPayload.referenceOutlines.length,
    phaseCount: initialPayload.phases.length,
    existingCount: existingWorkflows.length,
  })

  const existingIds = new Set(existingWorkflows.map(e => e.id))
  let page = 0
  for (;;) {
    signal.throwIfAborted()
    page += 1
    const pagePayload = page === 1 ? initialPayload : { ...initialPayload, staged: [...staged] }
    const parsed = await requestPage(
      ctx,
      trace,
      pagePayload,
      signal,
      diag,
      { ...baseFields, page },
      { system: MACRO_EXTRACTION_INSTRUCTION, purpose: 'pem-macro-extraction', maxTokens },
    )
    signal.throwIfAborted()
    if (!parsed) return

    macro.lastDigest = skeletonKey
    const decisions = Array.isArray(parsed) ? parsed : parsed.decisions ?? [parsed]
    if (!Array.isArray(decisions)) {
      diag?.record('extract_decision', {
        ...baseFields,
        page,
        action: 'invalid',
        outcome: 'rejected',
        reason: 'decisions_not_array',
      })
      return
    }

    const before = staged.length
    for (const decision of decisions) {
      if (decision && typeof decision === 'object' && decision.action === 'skip') {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: 'skip',
          kind: 'workflow',
          outcome: 'skipped',
          reason: 'model_skip',
        })
        continue
      }
      const checked = diagnoseMacroExtraction(milestoneMap, decision, existingIds)
      if (!checked.ok) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: checked.action ?? 'invalid',
          kind: checked.kind ?? 'workflow',
          outcome: 'rejected',
          reason: checked.reason,
        })
        continue
      }
      const mutation = checked.mutation
      if (sensitive.test(JSON.stringify(mutation.record))) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: 'workflow',
          outcome: 'rejected',
          reason: 'sensitive_record',
        })
        continue
      }
      const key = JSON.stringify([mutation.record.when, mutation.record.content])
      if (trace.keys.has(key)) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: 'workflow',
          outcome: 'rejected',
          reason: 'duplicate_in_turn',
        })
        continue
      }
      if (mutation.targetId && trace.targets.has(mutation.targetId)) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: 'workflow',
          targetId: mutation.targetId,
          outcome: 'rejected',
          reason: 'target_already_updated',
        })
        continue
      }
      const saved = await options.save(mutation)
      if (!saved) {
        diag?.record('extract_decision', {
          ...baseFields,
          page,
          action: mutation.action,
          kind: 'workflow',
          trustLevel: mutation.trustLevel,
          origin: mutation.origin,
          targetId: mutation.targetId,
          outcome: 'save_failed',
        })
        continue
      }
      diag?.record('extract_decision', {
        ...baseFields,
        page,
        action: mutation.action,
        kind: 'workflow',
        trustLevel: mutation.trustLevel,
        origin: mutation.origin,
        targetId: mutation.targetId,
        ...(typeof saved === 'string' ? { itemId: saved } : {}),
        outcome: 'saved',
      })
      trace.keys.add(key)
      if (mutation.targetId) trace.targets.add(mutation.targetId)
      staged.push(mutation.record.title)
      trace.recentTitles.push(mutation.record.title)
      if (trace.recentTitles.length > 24) trace.recentTitles.shift()
    }
    const added = staged.length - before
    ctx.logger.info('pem: macro saved=' + added)
    if (!added || parsed.more !== true) return
  }
}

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
          retrieval: record.retrieval,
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
      return targetId
    }
  }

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
  return item.itemId
}
