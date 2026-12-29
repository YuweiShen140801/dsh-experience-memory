/**
 * PEM v0.7 — autonomous lifecycle orchestrator:
 * - Pre-task recall (`agent/pre-step` step 1) for methods, workflows, preferences
 * - Mid-turn on-error recall (`agent/pre-step` post-failure) for pitfalls
 * - Layered extraction with Top-3 merge/supersede (`agent/turn-stopping`)
 * - Post-turn hit tracking and conflict circuit-breaking (`session/event`)
 */

import { createUserMessage } from '@deepseek-ai/dsh-llm'
import { recordConflict, recordHit } from '../lifecycle.js'
import { tokenizeQuery } from '../retrieval.js'
import { resolveWorkspaceId } from '../storage.js'
import { applyMutation, isPrivate, learn, observe, textOf } from './learn.js'
import { recall } from './recall.js'

function sameErrorClass(a, b) {
  if (!a || !b) return false
  if (a.slice(0, 80) === b.slice(0, 80)) return true
  const ta = new Set(tokenizeQuery(a))
  const tb = tokenizeQuery(b)
  if (!tb.length || !ta.size) return false
  const overlap = tb.filter(t => ta.has(t)).length / tb.length
  return overlap >= 0.6
}

export function installAutonomy(ctx, store, config = {}) {
  const turns = new WeakMap()
  const sessions = new WeakMap()
  const pending = new Set()
  const shutdown = new AbortController()
  const warn = stage => ctx.logger.warn('pem: skipped ' + stage)
  const items = () => Array.from(store.items.entries(), ([, item]) => item)

  const autoExtract = config.autoExtract !== false
  const autoRecall = config.autoRecall !== false
  const errorRecall = config.errorRecall !== false
  const rerankMode = config.rerank === 'off' ? 'off' : 'auto'
  const conserve = config.conserve !== false

  function trackWrite(promise, stage) {
    const task = promise.catch(() => warn(stage))
    pending.add(task)
    void task.finally(() => pending.delete(task))
  }

  function markHit(itemId, workspaceId) {
    const current = store.items.get(itemId)
    if (!current || current.workspaceId !== workspaceId) return
    trackWrite(
      store.items.update(itemId, item => recordHit(item, new Date().toISOString())),
      'hit',
    )
  }

  ctx.on('agent/pre-step', async ({ agent, turn, messages, modelSelection, signal }, next) => {
    const decision = await next()
    if (decision.kind !== 'enter' || signal.aborted) return decision
    try {
      const session = agent.session
      const users = messages.filter(m => m.source?.kind === 'user')

      // Mid-turn step (e.g. immediately following a tool error): inject at most one pitfall hint.
      if (!users.length) {
        const trace = turns.get(session)
        if (
          !trace
          || trace.turn !== turn
          || !trace.pendingError
          || trace.errorRecalled
          || !autoRecall
          || !errorRecall
        ) {
          return decision
        }
        const err = trace.pendingError
        trace.pendingError = undefined
        const errQuery = [err.tool, err.error, trace.query.slice(0, 300)].filter(Boolean).join('\n')
        const match = await recall(items(), errQuery, {
          workspaceId: trace.workspaceId,
          timing: 'on_error',
          excludeIds: trace.recalledIds,
          rerank: rerankMode,
          ctx,
          selection: modelSelection ?? trace.selection,
          sessionId: session.id,
          signal,
          rerankTimeoutMs: config.rerankTimeoutMs,
          rerankMaxTokens: config.rerankMaxTokens,
        })
        if (match && !signal.aborted) {
          trace.errorRecalled = true
          trace.recalledIds.add(match.id)
          trace.errorHint = { itemId: match.id, step: err.step, tool: err.tool, error: err.error }
          markHit(match.id, trace.workspaceId)
          const message = createUserMessage({
            content: [{ type: 'text', text: match.text }],
            source: { kind: 'pem-recall', itemId: match.id, timing: 'on_error' },
          })
          return { ...decision, messages: [...decision.messages, message] }
        }
        return decision
      }

      // Turn entry: a user interruption mid-turn must not mix two tasks' evidence.
      if (turns.get(session)?.turn === turn) {
        turns.delete(session)
        return decision
      }
      turns.delete(session)
      const query = users.map(m => textOf(m.content)).join('\n').trim()
      if (!query || query.length > 8000) return decision
      const { workspaceId } = await resolveWorkspaceId(ctx, agent)
      if (!workspaceId || signal.aborted) return decision

      let state = sessions.get(session)
      if (state?.workspaceId !== workspaceId) {
        state = { workspaceId, budget: [] }
        sessions.set(session, state)
      }
      const previous = state.last?.turn === turn - 1 ? state.last : undefined
      state.last = undefined

      let trace
      if (autoExtract || (autoRecall && errorRecall)) {
        trace = {
          turn,
          agent,
          workspaceId,
          query,
          sessionId: session.id,
          previous,
          budget: state.budget,
          private: isPrivate(query),
          selection: modelSelection,
          calls: new Map(),
          seen: new Set(),
          results: [],
          refs: new Map(),
          errors: [],
          pendingError: undefined,
          recalledIds: new Set(),
          errorRecalled: false,
          errorHint: undefined,
        }
        turns.set(session, trace)
      }

      if (!autoRecall) return decision
      if (pending.size) await Promise.allSettled([...pending])
      if (signal.aborted) return decision

      const match = await recall(items(), query, {
        workspaceId,
        timing: 'pre_task',
        rerank: rerankMode,
        ctx,
        selection: modelSelection,
        sessionId: session.id,
        signal,
        rerankTimeoutMs: config.rerankTimeoutMs,
        rerankMaxTokens: config.rerankMaxTokens,
      })
      if (match && !signal.aborted) {
        if (trace) trace.recalledIds.add(match.id)
        markHit(match.id, workspaceId)
        const message = createUserMessage({
          content: [{ type: 'text', text: match.text }],
          source: { kind: 'pem-recall', itemId: match.id, timing: 'pre_task' },
        })
        return { ...decision, messages: [...decision.messages, message] }
      }
    } catch { warn('recall') }
    return decision
  })

  async function publish(trace) {
    const { workspaceId } = await resolveWorkspaceId(ctx, trace.agent)
    if (workspaceId !== trace.workspaceId) return
    const nowIso = new Date().toISOString()

    // Negative feedback loop: if a mid-turn pitfall hint was followed by the exact
    // same tool error again later in the same turn, increment its conflict counter.
    if (trace.errorHint) {
      const repeated = trace.errors.some(
        e =>
          e.step > trace.errorHint.step
          && e.tool === trace.errorHint.tool
          && sameErrorClass(e.error, trace.errorHint.error),
      )
      if (repeated) {
        const target = store.items.get(trace.errorHint.itemId)
        if (target && target.workspaceId === workspaceId) {
          await store.items.update(trace.errorHint.itemId, item => recordConflict(item, nowIso))
        }
      }
    }

    if (trace.mutation) {
      await applyMutation(store, trace, trace.mutation, nowIso)
    }
  }

  ctx.on('session/event', (session, { type, data }) => {
    const trace = turns.get(session)
    if (!trace || trace.turn !== data?.turn) return
    try {
      if (type === 'turn/end') {
        turns.delete(session)
        if (data.reason.kind !== 'completed') return
        if (trace.answer && !trace.private) {
          const state = sessions.get(session)
          if (state) {
            state.last = {
              text: trace.answer,
              turn: trace.turn,
              recalled: trace.recalledIds.size > 0,
              recalledIds: [...trace.recalledIds],
            }
          }
        }
        if (trace.mutation || trace.errorHint) {
          trackWrite(publish(trace), 'save')
        }
      } else {
        observe(trace, type, data)
      }
    } catch {
      turns.delete(session)
      warn('trace')
    }
  })

  ctx.on('agent/turn-stopping', async ({ agent, turn, signal }) => {
    if (!autoExtract) return
    const trace = turns.get(agent.session)
    if (!trace || trace.turn !== turn || trace.started || signal.aborted) return
    trace.started = true
    try {
      if ((await resolveWorkspaceId(ctx, agent)).workspaceId !== trace.workspaceId) return
      const deadline = AbortSignal.any([signal, shutdown.signal, AbortSignal.timeout(30000)])
      const mutation = await learn(ctx, trace, items(), deadline, { conserve })
      if (!deadline.aborted) trace.mutation = mutation
    } catch { warn('extraction') }
  })

  return async () => {
    shutdown.abort()
    await Promise.allSettled(pending)
  }
}
