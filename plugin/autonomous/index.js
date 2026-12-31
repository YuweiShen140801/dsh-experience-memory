// Await validated stage writes before allowing the next main-model request.
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import { recordConflict, recordHit } from '../lifecycle.js'
import { tokenizeQuery } from '../retrieval.js'
import { resolveWorkspaceId } from '../storage.js'
import { classifyError, createDiagnostics, sanitizeDiagnosticText } from './diagnostics.js'
import { applyMutation, isPrivate, learn, learnMacro, observe, textOf } from './learn.js'
import { createMacroState, recordMacroQuery } from './macro.js'
import { actionSignature } from './policy.js'
import { recall } from './recall.js'

const SEGMENT_SIZE = 12

function sameErrorClass(a, b) {
  if (!a || !b) return false
  if (a.slice(0, 80) === b.slice(0, 80)) return true
  const ta = new Set(tokenizeQuery(a))
  const tb = tokenizeQuery(b)
  if (!tb.length || !ta.size) return false
  const overlap = tb.filter(t => ta.has(t)).length / tb.length
  return overlap >= 0.6
}

export function installAutonomy(ctx, store, config = {}, diag = createDiagnostics(config)) {
  const turns = new WeakMap()
  const sessions = new WeakMap()
  const pending = new Set()
  const shutdown = new AbortController()
  const warn = (stage, error) => {
    if (!error) return ctx.logger.warn('pem: skipped ' + stage)
    const classified = classifyError(error)
    ctx.logger.warn(`pem: skipped ${stage} (${classified.errorClass})`)
    return classified
  }
  const items = () => Array.from(store.items.entries(), ([, item]) => item)

  const autoExtract = config.autoExtract !== false
  const macroExtract = config.macroExtract !== false
  const autoRecall = config.autoRecall !== false
  const errorRecall = config.errorRecall !== false
  const rerankMode = config.rerank === 'off' ? 'off' : 'auto'
  const conserve = config.conserve !== false
  const maxErrorReranks = Number.isInteger(config.maxErrorReranks) ? config.maxErrorReranks : Infinity
  const extractTimeoutMs = Number.isInteger(config.extractTimeoutMs) ? config.extractTimeoutMs : 60000
  const macroTimeoutMs = Number.isInteger(config.macroTimeoutMs) ? config.macroTimeoutMs : 90000
  const macroMaxTokens = Number.isInteger(config.macroMaxTokens) ? config.macroMaxTokens : 8192
  const macroInterval = Number.isInteger(config.macroInterval) && config.macroInterval > 0 ? config.macroInterval : 24
  const macroMinTools = Number.isInteger(config.macroMinTools) && config.macroMinTools > 0 ? config.macroMinTools : 6
  const preTaskMaxRecallChars = Number.isInteger(config.preTaskMaxRecallChars) ? config.preTaskMaxRecallChars : 6000
  const onErrorMaxRecallChars = Number.isInteger(config.onErrorMaxRecallChars) ? config.onErrorMaxRecallChars : 3000
  const maxTurnRecallChars = Number.isInteger(config.maxTurnRecallChars) ? config.maxTurnRecallChars : 12000

  // Avoid feeding a turn its own newly written methods as independent evidence.
  const priorItems = trace => items().filter(item => !trace.savedIds.has(item.itemId))

  async function saveDecision(trace, mutation, signal) {
    const base = {
      sessionId: trace.sessionId,
      turn: trace.turn,
      step: trace.lastStep ?? 0,
      workspaceId: trace.workspaceId,
      action: mutation.action,
      targetId: mutation.targetId,
      trustLevel: mutation.trustLevel,
      origin: mutation.origin,
    }
    const { workspaceId } = await resolveWorkspaceId(ctx, trace.agent)
    if (workspaceId !== trace.workspaceId) {
      trace.private = true
      diag?.record('persist', { ...base, ok: false, reason: 'workspace_drift' })
      return false
    }
    if (trace.private || signal.aborted || turns.get(trace.agent.session) !== trace) {
      const reason = trace.private
        ? 'private_turn'
        : signal.aborted
          ? 'aborted'
          : 'stale_turn'
      diag?.record('persist', { ...base, ok: false, reason })
      return false
    }
    const write = applyMutation(store, trace, mutation)
    pending.add(write)
    try {
      const id = await write
      if (!id) {
        diag?.record('persist', { ...base, ok: false, reason: 'duplicate_in_store' })
        return false
      }
      trace.savedIds.add(id)
      diag?.record('persist', { ...base, ok: true, itemId: id })
      return id
    } catch (error) {
      const classified = warn('save', error)
      diag?.record('persist', { ...base, ok: false, ...classified })
      return false
    } finally {
      pending.delete(write)
    }
  }

  async function flushMacro(trace, signal, final = false) {
    if (!autoExtract || !macroExtract || trace.private || signal.aborted || shutdown.signal.aborted) return
    const macro = trace.macro
    if (!macro) return
    const delta = macro.totalSafeTools - macro.lastFlushedTools
    const hasRichStructure = macro.referenceOutlines.length > 0 || macro.writePaths.length > 0
    const due = final
      ? (delta >= macroMinTools || (delta >= 4 && hasRichStructure))
      : (delta >= macroInterval)
    if (!due) return

    const deadline = AbortSignal.any([signal, shutdown.signal, AbortSignal.timeout(macroTimeoutMs)])
    try {
      if ((await resolveWorkspaceId(ctx, trace.agent)).workspaceId !== trace.workspaceId) {
        trace.private = true
        diag?.record('macro_extract_skip', {
          sessionId: trace.sessionId,
          turn: trace.turn,
          step: trace.lastStep ?? 0,
          workspaceId: trace.workspaceId,
          timing: final ? 'turn_end' : 'mid_turn',
          reason: 'workspace_drift',
        })
        return
      }
      await learnMacro(ctx, trace, priorItems(trace), deadline, {
        diag,
        timing: final ? 'turn_end' : 'mid_turn',
        maxTokens: macroMaxTokens,
        save: mutation => saveDecision(trace, mutation, deadline),
      })
      macro.lastFlushedTools = macro.totalSafeTools
    } catch (error) {
      const classified = warn('macro-extraction', error)
      diag?.record('error', {
        sessionId: trace.sessionId,
        turn: trace.turn,
        step: trace.lastStep ?? 0,
        workspaceId: trace.workspaceId,
        stage: 'macro_extraction',
        timing: final ? 'turn_end' : 'mid_turn',
        ...classified,
      })
    }
  }

  // A segment is a context window, never a quota on learned items.
  async function flush(trace, signal, final = false) {
    if (!autoExtract || trace.private || signal.aborted) return
    const rows = trace.results
    do {
      if (!rows.length && trace.epoch) break
      let count = 0
      while (count < SEGMENT_SIZE && count < rows.length && rows[count].epoch === rows[0].epoch) count++
      const closed = count > 0 && rows[0].epoch !== trace.epoch
      if (!closed && !final && rows.length < SEGMENT_SIZE) {
        const last = rows.at(-1)
        const recovered = last?.ok && rows.some(r => !r.ok && r.tool === last.tool && r.step < last.step)
        if (!recovered) {
          // Keep the first result of a new operation for the next segment.
          if (count < 5 || !rows[count - 2].ok ||
              actionSignature(rows[count - 2]) === actionSignature(last)) break
          count--
        }
      }
      // Keep a failure and the next attempt together at window boundaries.
      if (count === SEGMENT_SIZE && !rows[count - 1].ok &&
          (rows[count]?.epoch === rows[0].epoch || (!closed && !final))) count--
      const results = rows.splice(0, count)
      const isolatedCount = trace.isolatedCount ?? 0
      trace.isolatedCount = 0
      const deadline = AbortSignal.any([signal, shutdown.signal, AbortSignal.timeout(extractTimeoutMs)])
      try {
        if ((await resolveWorkspaceId(ctx, trace.agent)).workspaceId !== trace.workspaceId) {
          trace.private = true
          diag?.record('extract_skip', {
            sessionId: trace.sessionId,
            turn: trace.turn,
            step: trace.lastStep ?? 0,
            workspaceId: trace.workspaceId,
            timing: final ? 'turn_end' : 'mid_turn',
            reason: 'workspace_drift',
            segmentTools: results.length,
            isolatedCount,
          })
          return
        }
        const answer = final && !rows.length ? trace.answer : ''
        const previous = results[0]?.epoch ? undefined : trace.previous
        await learn(ctx, { ...trace, previous, results, answer, isolatedCount }, priorItems(trace), deadline, {
          conserve,
          diag,
          timing: final ? 'turn_end' : 'mid_turn',
          save: mutation => saveDecision(trace, mutation, deadline),
        })
      } catch (error) {
        const classified = warn('extraction', error)
        diag?.record('error', {
          sessionId: trace.sessionId,
          turn: trace.turn,
          step: trace.lastStep ?? 0,
          workspaceId: trace.workspaceId,
          stage: 'extraction',
          timing: final ? 'turn_end' : 'mid_turn',
          ...classified,
        })
      } finally {
        for (const row of results) trace.refs.delete(row.id)
      }
    } while (rows.length && !trace.private && !signal.aborted && !shutdown.signal.aborted)

    await flushMacro(trace, signal, final)
  }

  function trackWrite(promise, stage, meta = {}) {
    const task = promise.catch(error => {
      const classified = warn(stage, error)
      diag?.record('error', { ...meta, stage, ...classified })
    })
    pending.add(task)
    void task.finally(() => pending.delete(task))
  }

  function markHit(itemId, workspaceId, meta = {}) {
    const current = store.items.get(itemId)
    if (!current || current.workspaceId !== workspaceId) return
    trackWrite(
      store.items.update(itemId, item => recordHit(item, new Date().toISOString())),
      'hit',
      { ...meta, workspaceId, itemId },
    )
  }

  ctx.on('agent/pre-step', async ({ agent, turn, step, messages, modelSelection, signal }, next) => {
    const decision = await next()
    if (decision.kind !== 'enter' || signal.aborted) return decision
    try {
      const session = agent.session
      const users = messages.filter(m => m.source?.kind === 'user')

      // Mid-turn step: flush due micro/macro segments and run context-budgeted on_error recall.
      if (!users.length) {
        const trace = turns.get(session)
        if (trace && Number.isInteger(step)) trace.lastStep = step
        if (trace?.turn === turn && (trace.results.length || (trace.macro && trace.macro.totalSafeTools - trace.macro.lastFlushedTools >= macroInterval)) && !trace.started) {
          await flush(trace, signal)
        }
        if (signal.aborted || trace?.private) return decision
        if (
          !trace
          || trace.turn !== turn
          || !trace.pendingError
          || !autoRecall
          || !errorRecall
        ) {
          return decision
        }
        if (trace.errorRecallAttempts >= maxErrorReranks) {
          trace.pendingError = undefined
          diag?.record('recall', {
            sessionId: session.id,
            turn,
            step: step ?? trace.lastStep ?? 0,
            workspaceId: trace.workspaceId,
            timing: 'on_error',
            outcome: 'skipped_limit',
          })
          return decision
        }
        const remainingBudget = Math.max(0, maxTurnRecallChars - trace.turnRecallChars)
        if (remainingBudget < 200) {
          trace.pendingError = undefined
          diag?.record('recall', {
            sessionId: session.id,
            turn,
            step: step ?? trace.lastStep ?? 0,
            workspaceId: trace.workspaceId,
            timing: 'on_error',
            outcome: 'skipped_context_budget',
          })
          return decision
        }
        const err = trace.pendingError
        trace.pendingError = undefined
        if (trace.checkedErrors.some(prev => prev.tool === err.tool && sameErrorClass(prev.error, err.error))) {
          diag?.record('recall', {
            sessionId: session.id,
            turn,
            step: step ?? trace.lastStep ?? 0,
            workspaceId: trace.workspaceId,
            timing: 'on_error',
            outcome: 'skipped_dedup',
          })
          return decision
        }
        trace.checkedErrors.push({ tool: err.tool, error: err.error })
        trace.errorRecallAttempts += 1

        const errQuery = [err.tool, err.error, trace.query.slice(0, 300)].filter(Boolean).join('\n')
        const match = await recall(priorItems(trace), errQuery, {
          workspaceId: trace.workspaceId,
          timing: 'on_error',
          excludeIds: trace.recalledIds,
          rerank: rerankMode,
          ctx,
          selection: modelSelection ?? trace.selection,
          sessionId: session.id,
          turn,
          step: step ?? trace.lastStep ?? 0,
          diag,
          signal,
          maxChars: Math.min(onErrorMaxRecallChars, remainingBudget),
          rerankTimeoutMs: config.rerankTimeoutMs,
          rerankMaxTokens: config.rerankMaxTokens,
        })
        if (match && !signal.aborted) {
          trace.turnRecallChars += match.totalChars
          for (const id of match.ids) {
            trace.recalledIds.add(id)
            trace.errorHints.push({ itemId: id, step: err.step, tool: err.tool, error: err.error })
            markHit(id, trace.workspaceId, { sessionId: session.id, turn, step: step ?? trace.lastStep ?? 0 })
          }
          const message = createUserMessage({
            content: [{ type: 'text', text: match.text }],
            source: { kind: 'pem-recall', itemId: match.id, itemIds: match.ids, timing: 'on_error' },
          })
          return { ...decision, messages: [...decision.messages, message] }
        }
        return decision
      }

      if (turns.get(session)?.turn === turn) {
        const existingTrace = turns.get(session)
        diag?.record('turn_skip', {
          sessionId: session.id,
          turn,
          step: step ?? existingTrace?.lastStep ?? 0,
          workspaceId: existingTrace?.workspaceId,
          reason: 'mid_turn_user_message',
        })
        turns.delete(session)
        return decision
      }
      turns.delete(session)
      const query = users.map(m => textOf(m.content)).join('\n').trim()
      if (!query || query.length > 8000) {
        diag?.record('turn_skip', {
          sessionId: session.id,
          turn,
          step: step ?? 1,
          reason: !query ? 'empty_query' : 'query_too_long',
        })
        return decision
      }
      const resolved = await resolveWorkspaceId(ctx, agent)
      const workspaceId = resolved.workspaceId
      if (!workspaceId || signal.aborted) {
        if (!signal.aborted) {
          diag?.record('turn_skip', {
            sessionId: session.id,
            turn,
            step: step ?? 1,
            reason: 'workspace_unresolved',
            errorDetail: sanitizeDiagnosticText(resolved.error),
          })
        }
        return decision
      }

      let state = sessions.get(session)
      if (state?.workspaceId !== workspaceId) {
        state = { workspaceId, fingerprints: [], macro: createMacroState() }
        sessions.set(session, state)
      }
      const previous = state.last?.turn === turn - 1 ? state.last : undefined
      state.last = undefined

      const privateQuery = isPrivate(query)
      if (!privateQuery && state.macro) {
        recordMacroQuery(state.macro, query)
      }
      let trace
      if (autoExtract || (autoRecall && errorRecall)) {
        trace = {
          turn,
          lastStep: step ?? 1,
          agent,
          workspaceId,
          query,
          sessionId: session.id,
          previous,
          fingerprints: [...state.fingerprints],
          macro: state.macro,
          savedIds: new Set(),
          recentTitles: [],
          targets: new Set(),
          keys: new Set(),
          resultCount: 0,
          isolatedCount: 0,
          private: privateQuery,
          epoch: 0,
          selection: modelSelection,
          calls: new Map(),
          seen: new Set(),
          results: [],
          refs: new Map(),
          errors: [],
          pendingError: undefined,
          recalledIds: new Set(),
          turnRecallChars: 0,
          errorRecallAttempts: 0,
          checkedErrors: [],
          errorHints: [],
        }
        turns.set(session, trace)
      }

      if (privateQuery) {
        diag?.record('turn_skip', {
          sessionId: session.id,
          turn,
          step: step ?? 1,
          workspaceId,
          reason: 'private_query',
        })
        return decision
      }
      if (!autoRecall) {
        diag?.record('recall', {
          sessionId: session.id,
          turn,
          step: step ?? 1,
          workspaceId,
          timing: 'pre_task',
          outcome: 'skipped_disabled',
        })
        return decision
      }
      if (pending.size) await Promise.allSettled([...pending])
      if (signal.aborted) return decision

      const match = await recall(items(), query, {
        workspaceId,
        timing: 'pre_task',
        rerank: rerankMode,
        ctx,
        selection: modelSelection,
        sessionId: session.id,
        turn,
        step: step ?? 1,
        diag,
        signal,
        maxChars: Math.min(preTaskMaxRecallChars, maxTurnRecallChars),
        rerankTimeoutMs: config.rerankTimeoutMs,
        rerankMaxTokens: config.rerankMaxTokens,
      })
      if (match && !signal.aborted) {
        if (trace) {
          trace.turnRecallChars += match.totalChars
          for (const id of match.ids) trace.recalledIds.add(id)
        }
        for (const id of match.ids) {
          markHit(id, workspaceId, { sessionId: session.id, turn, step: step ?? 1 })
        }
        const message = createUserMessage({
          content: [{ type: 'text', text: match.text }],
          source: { kind: 'pem-recall', itemId: match.id, itemIds: match.ids, timing: 'pre_task' },
        })
        return { ...decision, messages: [...decision.messages, message] }
      }
    } catch (error) {
      const classified = warn('recall', error)
      diag?.record('error', {
        sessionId: agent?.session?.id,
        turn,
        step: step ?? 0,
        stage: 'pre_step',
        ...classified,
      })
    }
    return decision
  })

  async function publishConflict(trace) {
    const { workspaceId } = await resolveWorkspaceId(ctx, trace.agent)
    if (workspaceId !== trace.workspaceId) return
    const nowIso = new Date().toISOString()
    const conflictedIds = new Set()

    for (const hint of trace.errorHints) {
      if (conflictedIds.has(hint.itemId)) continue
      const repeated = trace.errors.some(
        e =>
          e.step > hint.step
          && e.tool === hint.tool
          && sameErrorClass(e.error, hint.error),
      )
      if (repeated) {
        conflictedIds.add(hint.itemId)
        const target = store.items.get(hint.itemId)
        if (target && target.workspaceId === workspaceId) {
          await store.items.update(hint.itemId, item => recordConflict(item, nowIso))
        }
      }
    }
  }

  ctx.on('session/event', (session, { type, data }) => {
    const trace = turns.get(session)
    if (!trace || trace.turn !== data?.turn) return
    if (Number.isInteger(data?.step)) trace.lastStep = data.step
    try {
      if (type === 'turn/end') {
        turns.delete(session)
        if (data.reason.kind !== 'completed') return
        if (trace.private || trace.cancelled) return
        if (trace.answer) {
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
        const state = sessions.get(session)
        if (state?.workspaceId === trace.workspaceId) state.fingerprints = trace.fingerprints
        if (trace.errorHints.length) {
          trackWrite(publishConflict(trace), 'conflict', {
            sessionId: trace.sessionId,
            turn: trace.turn,
            workspaceId: trace.workspaceId,
          })
        }
      } else {
        const before = trace.epoch
        observe(trace, type, data)
        if (trace.epoch !== before) {
          trace.isolatedCount = (trace.isolatedCount ?? 0) + 1
          if (trace.macro) trace.macro.isolatedCount += 1
          ctx.logger.info('pem: isolated=' + type)
          diag?.record('isolate', {
            sessionId: trace.sessionId,
            turn: trace.turn,
            step: data?.step ?? trace.lastStep ?? 0,
            workspaceId: trace.workspaceId,
            eventType: type,
            epoch: trace.epoch,
          })
        }
      }
    } catch (error) {
      turns.delete(session)
      const classified = warn('trace', error)
      diag?.record('error', {
        sessionId: trace.sessionId,
        turn: trace.turn,
        step: data?.step ?? trace.lastStep ?? 0,
        workspaceId: trace.workspaceId,
        stage: 'trace',
        eventType: type,
        ...classified,
      })
    }
  })

  ctx.on('agent/turn-stopping', async ({ agent, turn, signal }) => {
    if (!autoExtract) return
    const trace = turns.get(agent.session)
    if (!trace || trace.turn !== turn || trace.started) return
    trace.started = true
    await flush(trace, signal, true)
    trace.cancelled = signal.aborted || shutdown.signal.aborted
  })

  return async () => {
    shutdown.abort()
    await Promise.allSettled(pending)
    await diag?.flush()
  }
}
