// Isolated experiment adapter: wires layered policy.mjs into a private copy of PEM.
// Never modifies the production plugin/ directory.
import { BlockAssembler, createUserMessage } from '@deepseek-ai/dsh-llm'
import { assess, instruction, plan, toPemRecord } from './policy.mjs'

const sensitive = /(?:\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]|(?:密码|密钥|令牌)\s*[:：=是]|\bBearer\s+|\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|-----BEGIN .*PRIVATE KEY|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b1[3-9]\d{9}\b)/i
const transient = /取消操作|拒绝授权|用户拒绝|\b(cancelled|canceled|user denied|user rejected|aborted)\b/i
const scrub = s => s.replace(/\/(Users|home)\/[^/\s]+/g, '/$1/<user>')

export function textOf(content) {
  return content?.filter(b => b.type === 'text').map(b => b.text).join('\n').trim() ?? ''
}

export function observe(trace, type, data) {
  if (type === 'assistant/message') {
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
  const id = 'r' + (trace.results.length + 1)
  const ok = !msg.isError
  trace.results.push({
    id, tool: call.name, step: call.step,
    args: scrub(args), output: scrub(output),
    ok, cancelled: !ok && transient.test(output),
  })
  trace.refs.set(id, msg.toolCallId)
}

function checked(text, trace, packet) {
  const raw = text.trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1')
  const parsed = JSON.parse(raw)
  const level = assess(packet, parsed)
  if (level === 'none') return
  const record = toPemRecord(parsed)
  if (sensitive.test(Object.values(record).flat().join('\n')) || JSON.stringify(record).length > 2400) return
  const evidenceCalls = parsed.refs.map(id => trace.refs.get(id)).filter(Boolean)
  return {
    record,
    policy: 'layered-v1',
    level,
    triggerReason: packet.route,
    evidenceIds: parsed.refs,
    ...(evidenceCalls.length && { evidenceCalls }),
    ...(parsed.refs.includes('p1') && trace.previous && { previousTurn: trace.previous.turn }),
  }
}

export async function learn(ctx, trace, signal) {
  const previous = trace.previous
    ? { ...trace.previous, scope: trace.workspaceId, private: false, recalled: false }
    : undefined
  const packet = plan({
    turn: trace.turn,
    scope: trace.workspaceId,
    private: !!trace.private,
    query: scrub(trace.query),
    answer: trace.answer || '',
    previous,
    results: trace.results,
    recalled: !!trace.recalled,
  }, trace.budget, { conserve: true })
  if (packet.route === 'skip') {
    ctx.logger.info('pem: skip=' + packet.reason)
    return
  }
  const input = JSON.stringify({ task: scrub(trace.query), ...packet })
  const { provider, model } = trace.selection
  const llm = ctx.get('llm')
  ctx.logger.info('pem: trigger=' + packet.route)
  const call = await llm.prepareCall({ provider, model, maxTokens: 2048 }, signal)
  const messages = [createUserMessage({
    content: [{ type: 'text', text: input }], source: { kind: 'pem-extraction' },
  })]
  const assembler = new BlockAssembler()
  const start = Date.now()
  for await (const chunk of call.stream({
    ...call.config, system: instruction, messages,
    sessionId: trace.sessionId, purpose: 'pem-extraction', signal,
  })) {
    signal.throwIfAborted()
    assembler.push(chunk)
  }
  ctx.logger.info(`pem: extraction elapsedMs=${Date.now() - start} tokens=${assembler.usage?.totalTokens ?? 'unknown'}`)
  if (assembler.finish.kind !== 'stop') return
  return checked(textOf(assembler.blocks()), trace, packet)
}

export function isPrivate(query) {
  return sensitive.test(query) || /不要(?:记录|记住|保存|提取)|别记住|do not (?:remember|store|save)/i.test(query)
}
