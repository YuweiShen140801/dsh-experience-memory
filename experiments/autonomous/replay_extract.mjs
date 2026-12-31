// Bridge to run exact pure PEM JS modules (policy.js, retrieval.js, lifecycle.js) during replay.
import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const bundleDir = path.resolve(input.bundleDir)
const load = rel => import(pathToFileURL(path.join(bundleDir, rel)).href)

const policy = await load('autonomous/policy.js')
const retrieval = await load('retrieval.js')

const PRE_TASK_ORIGINS = ['tool_method', 'user_feedback', 'reviewed', 'manual']
const ON_ERROR_ORIGINS = ['tool_pitfall', 'tool_method', 'reviewed']

const sensitive = /(?:\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]|(?:密码|密钥|令牌)\s*[:：=是]|\bBearer\s+|\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|-----BEGIN .*PRIVATE KEY|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b1[3-9]\d{9}\b)/i
const transient = /取消操作|拒绝授权|用户拒绝|\b(cancelled|canceled|user denied|user rejected|aborted)\b/i
const scrub = s => s.replace(/\/(Users|home)\/[^/\s]+/g, '/$1/<user>')
const isPrivate = q => sensitive.test(q) || /不要(?:记录|记住|保存|提取)|别记住|do not (?:remember|store|save)/i.test(q)

function replayObserve(events, query, answer, scope, isV070) {
  const trace = {
    turn: 1,
    workspaceId: scope,
    query,
    answer: '',
    private: isPrivate(query),
    calls: new Map(),
    seen: new Set(),
    results: [],
    overflowResults: 0,
  }
  let step = 0
  let traceError = null
  for (const ev of events) {
    try {
      if (ev.type === 'thinking') {
        step += 1
      } else if (ev.type === 'tool_call') {
        const cap = isV070 ? 64 : 128
        if (trace.calls.has(ev.callId) || trace.calls.size >= cap) {
          throw new Error('invalid call sequence')
        }
        trace.calls.set(ev.callId, { callId: ev.callId, name: ev.tool, arguments: ev.input, step })
      } else if (ev.type === 'tool_result') {
        const call = trace.calls.get(ev.callId)
        if (!call || call.step !== step || trace.seen.has(ev.callId)) continue
        if (!isV070) trace.calls.delete(ev.callId)
        trace.seen.add(ev.callId)
        if (call.name.startsWith('experience_')) continue
        const output = typeof ev.result === 'string' ? ev.result : JSON.stringify(ev.result ?? '')
        const args = typeof call.arguments === 'string' ? call.arguments : JSON.stringify(call.arguments)
        if (!output || !args) continue
        if (sensitive.test(args) || sensitive.test(output)) {
          trace.private = true
          continue
        }
        const ok = ev.status !== 'error'
        const cancelled = !ok && transient.test(output)
        if (isV070 || trace.results.length < 256) {
          trace.results.push({
            id: 'r' + (trace.results.length + 1),
            tool: call.name,
            step: call.step,
            args: scrub(args),
            output: scrub(output),
            ok,
            cancelled,
          })
        } else {
          trace.overflowResults += 1
        }
      }
    } catch (err) {
      traceError = String(err?.message || err)
      break
    }
  }
  if (!traceError && answer) {
    if (sensitive.test(answer)) trace.private = true
    trace.answer = !trace.private && answer.length <= 4000 ? scrub(answer) : ''
  }
  return { trace, traceError }
}

function actionOf(ev) {
  try {
    const obj = JSON.parse(ev.args)
    if (obj && typeof obj.action === 'string') return obj.action
  } catch {}
  return ev.tool
}

if (input.cmd === 'plan') {
  const isV070 = policy.POLICY_VERSION === 'v0.7'
  const { trace, traceError } = replayObserve(
    input.events,
    input.query,
    input.answer || '',
    input.scope || 'ws-replay',
    isV070,
  )
  let packet = null
  if (!traceError) {
    packet = policy.planExtraction({
      turn: trace.turn,
      scope: trace.workspaceId,
      private: !!trace.private,
      query: trace.query,
      answer: trace.answer || '',
      results: trace.results,
      recalled: false,
    }, [], { conserve: true })
  }
  const allNonDocOk = new Set(
    trace.results
      .filter(r => r.ok && !actionOf(r).startsWith('api_docs.'))
      .map(actionOf),
  )
  const evNonDocOk = new Set(
    (packet?.evidence ?? [])
      .filter(e => e.ok === true && !actionOf(e).startsWith('api_docs.'))
      .map(actionOf),
  )
  const tlNonDocOk = new Set(
    (packet?.timeline ?? [])
      .filter(t => t.ok === true && !String(t.sig).includes(':api_docs.'))
      .map(t => String(t.sig).replace(/^[^:]+:/, '')),
  )
  const payloadText = packet && packet.route !== 'skip'
    ? JSON.stringify({ task: trace.query, ...packet, existing: [] })
    : ''
  console.log(JSON.stringify({
    policyVersion: policy.POLICY_VERSION,
    systemInstruction: policy.extractionInstruction,
    traceError,
    privateFlag: !!trace.private,
    totalToolCallsSeen: trace.seen.size,
    resultsStored: trace.results.length,
    overflowResults: trace.overflowResults ?? 0,
    route: packet?.route ?? 'trace_error',
    skipReason: packet?.route === 'skip' ? packet.reason : null,
    evidenceCount: packet?.evidence?.filter(e => e.id.startsWith('r')).length ?? 0,
    timelineCount: packet?.timeline?.length ?? 0,
    omitted: packet?.omitted ?? null,
    inputChars: payloadText.length,
    allNonDocOkActions: [...allNonDocOk],
    evidenceNonDocOkActions: [...evNonDocOk],
    timelineNonDocOkActions: [...tlNonDocOk],
    evidenceCoverage: allNonDocOk.size ? +(evNonDocOk.size / allNonDocOk.size).toFixed(4) : 1.0,
    timelineCoverage: allNonDocOk.size ? +(tlNonDocOk.size / allNonDocOk.size).toFixed(4) : 1.0,
    evidenceIds: (packet?.evidence ?? []).map(e => ({ id: e.id, ok: e.ok, action: e.args ? actionOf(e) : e.id })),
    packet,
    payloadText,
  }))
} else if (input.cmd === 'validate_and_recall') {
  const scope = input.scope || 'ws-replay'
  const raw = String(input.rawText || '').trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1')
  let parsed = null
  let parseError = null
  try {
    parsed = JSON.parse(raw)
  } catch (err) {
    parseError = String(err?.message || err)
  }
  const mutation = parsed ? policy.validateExtraction(input.packet, parsed, new Set()) : null
  let item = null
  let preTask = []
  let onError = []
  if (mutation) {
    const nowIso = new Date().toISOString()
    item = {
      itemId: randomUUID(),
      version: 1,
      kind: mutation.record.kind,
      title: mutation.record.title,
      when: mutation.record.when,
      preconditions: mutation.record.preconditions ?? [],
      unless: mutation.record.unless ?? [],
      content: mutation.record.content,
      expectedEffect: mutation.record.expectedEffect,
      checks: mutation.record.checks ?? [],
      state: 'candidate',
      trustLevel: mutation.trustLevel,
      origin: mutation.origin,
      policy: mutation.policy,
      triggerReason: mutation.triggerReason,
      evidenceIds: mutation.evidenceIds,
      stats: { hits: 0, conflicts: 0 },
      createdAt: nowIso,
      updatedAt: nowIso,
      createdBy: 'automatic',
      workspaceId: scope,
      reviewHistory: [],
    }
    if (input.bQuery) {
      const res = retrieval.searchItems([item], input.bQuery, {
        workspaceId: scope,
        origins: PRE_TASK_ORIGINS,
        limit: 4,
      })
      preTask = res.results.map(r => ({
        itemId: r.item.itemId,
        score: +r.score.toFixed(4),
        matchedFields: r.matchedFields,
        matchedTokens: r.matchedTokens,
      }))
    }
    for (const errText of input.bErrors || []) {
      const res = retrieval.searchItems([item], `${errText}\n${(input.bQuery || '').slice(0, 300)}`, {
        workspaceId: scope,
        origins: ON_ERROR_ORIGINS,
        limit: 4,
      })
      onError.push({
        matched: res.results.length > 0,
        score: res.results[0] ? +res.results[0].score.toFixed(4) : 0,
        matchedTokens: res.results[0]?.matchedTokens ?? [],
      })
    }
  }
  console.log(JSON.stringify({
    parseError,
    parsedAction: parsed?.action ?? null,
    parsedKind: parsed?.kind ?? null,
    skipReason: parsed?.action === 'skip' ? (parsed.reason ?? null) : null,
    validated: !!mutation,
    trustLevel: mutation?.trustLevel ?? null,
    origin: mutation?.origin ?? null,
    item,
    preTask,
    onErrorHits: onError.filter(x => x.matched).length,
    onErrorTotal: onError.length,
    onError,
  }))
} else {
  throw new Error('Unknown cmd: ' + input.cmd)
}
