import { createUserMessage } from '@deepseek-ai/dsh-llm'
import { buildExperienceItem, resolveWorkspaceId } from '../storage.js'
import { learn, observe, textOf } from './learn.js'
import { recall } from './recall.js'

export function installAutonomy(ctx, store, config) {
  const turns = new WeakMap()
  const pending = new Set()
  const shutdown = new AbortController()
  const warn = stage => ctx.logger.warn('pem: skipped ' + stage)
  const items = () => Array.from(store.items.entries(), ([, item]) => item)


  ctx.on('agent/pre-step', async ({ agent, turn, messages, modelSelection, signal }, next) => {
    const decision = await next()
    if (decision.kind !== 'enter' || signal.aborted) return decision
    try {
      const users = messages.filter(m => m.source?.kind === 'user')
      if (!users.length) return decision
      const session = agent.session
      // A user interruption must not mix two tasks' evidence.
      if (turns.get(session)?.turn === turn) {
        turns.delete(session)
        return decision
      }
      turns.delete(session)
      const query = users.map(m => textOf(m.content)).join('\n').trim()
      if (!query || query.length > 8000) return decision
      const { workspaceId } = await resolveWorkspaceId(ctx, agent)
      if (!workspaceId || signal.aborted) return decision
      if (config.autoExtract !== false) {
        turns.set(session, { turn, agent, workspaceId, query, sessionId: session.id,
          selection: modelSelection, calls: new Map(), seen: new Set(), results: [], refs: new Map() })
      }
      if (config.autoRecall === false) return decision
      if (pending.size) await Promise.allSettled([...pending])
      if (signal.aborted) return decision
      const match = recall(items(), query, workspaceId, config.allowUnreviewed !== false)
      if (match) {
        const message = createUserMessage({
          content: [{ type: 'text', text: match.text }],
          source: { kind: 'pem-recall', itemId: match.id },
        })
        return { ...decision, messages: [...decision.messages, message] }
      }
    } catch { warn('recall') }
    return decision
  })

  async function publish(trace) {
    const { workspaceId } = await resolveWorkspaceId(ctx, trace.agent)
    if (workspaceId !== trace.workspaceId) return
    const { record, evidenceCalls } = trace.candidate
    const duplicate = items().some(item => item.workspaceId === workspaceId &&
      item.when === record.when && JSON.stringify(item.content) === JSON.stringify(record.content))
    if (duplicate) return
    const item = { ...buildExperienceItem(record, workspaceId), createdBy: 'automatic',
      sourceSession: trace.sessionId, sourceTurn: trace.turn, evidenceCalls }
    await store.items.put(item.itemId, item)
  }

  ctx.on('session/event', (session, { type, data }) => {
    const trace = turns.get(session)
    if (!trace || trace.turn !== data?.turn) return
    try {
      if (type === 'turn/end') {
        turns.delete(session)
        if (data.reason.kind === 'completed' && trace.candidate) {
          const write = publish(trace).catch(() => warn('save'))
          pending.add(write)
          void write.finally(() => pending.delete(write))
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
    const trace = turns.get(agent.session)
    if (!trace || trace.turn !== turn || trace.started || signal.aborted) return
    trace.started = true
    try {
      if ((await resolveWorkspaceId(ctx, agent)).workspaceId !== trace.workspaceId) return
      const deadline = AbortSignal.any([signal, shutdown.signal, AbortSignal.timeout(30000)])
      const candidate = await learn(ctx, trace, deadline)
      if (!deadline.aborted) trace.candidate = candidate
    } catch { warn('extraction') }
  })

  return async () => {
    shutdown.abort()
    await Promise.allSettled(pending)
  }
}
