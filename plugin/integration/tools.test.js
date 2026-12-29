// Use the real DSH defineTool, output validator, PEM entrypoint and zod schema.
// Only the host services are simulated. No Desktop sessions or stores are opened.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { validateJsonSchemaValue } from '@deepseek-ai/dsh-tools'
import { apply } from '../index.js'
import { experienceItemSchema } from '../schema.js'

const input = {
  title: '测试分页', kind: 'workflow', when: '翻页时',
  content: ['核对记录'], expectedEffect: '结果完整',
}

async function fixture(config) {
  const hooks = {}
  const map = new Map()
  const tools = new Map()
  const items = {
    get: key => map.get(key),
    entries: () => map.entries(),
    async put(key, item) { map.set(key, experienceItemSchema.parse(item)) },
    async update(key, transform) {
      const next = experienceItemSchema.parse(transform(map.get(key)))
      map.set(key, next)
      return next
    },
    async delete(key) { return map.delete(key) },
  }
  const services = {
    storageDomain: { open: async () => ({ table: () => items, close() {} }) },
    workspaceRegistry: { resolveByPath: async cwd => ({ id: cwd }) },
    approval: { request: async () => 'allowed-once' },
  }
  await apply({
    get: key => services[key], logger: { warn() {}, info() {} },
    on: (event, hook) => { hooks[event] = hook },
    tools: { register: tool => tools.set(tool.name, tool) },
    effect: setup => setup(),
  }, config)
  assert.equal(tools.size, 7)
  async function call(name, args, cwd = 'A') {
    const tool = tools.get('experience_' + name)
    const value = await tool.execute(args, {
      agent: { session: { header: { cwd } } },
      callId: 'fixture', signal: new AbortController().signal,
    })
    assert.deepEqual(validateJsonSchemaValue(tool.output.schema, value, ''), [])
    tool.output.render(args, value)
    return value
  }
  const record = async (cwd = 'A') => (await call('record', input, cwd)).itemId
  const review = (itemId, action, cwd) => call('review', { itemId, action, reason: 'test' }, cwd)
  const search = async () => (await call('search', { query: '分页' })).count
  return { map, items, services, call, record, review, search, hooks }
}

// Hold exactly one approval open, with no timer-dependent ordering.
function pauseNext(services) {
  const entered = Promise.withResolvers()
  const pending = Promise.withResolvers()
  const original = services.approval.request
  services.approval.request = () => {
    services.approval.request = original
    entered.resolve()
    return pending.promise
  }
  return { entered: entered.promise, grant: () => pending.resolve('allowed-once') }
}

test('record → accept → search → suspend → restore preserves the approval log', async () => {
  const { call, record, review, search } = await fixture()
  assert.equal((await call('ping', {})).version, '0.5.0')
  const itemId = await record()
  assert.equal(await search(), 0)
  await review(itemId, 'accept')
  assert.equal(await search(), 1)
  await review(itemId, 'suspend')
  assert.equal(await search(), 0)
  await review(itemId, 'restore')
  assert.equal(await search(), 1)
  const { item } = await call('get', { itemId })
  assert.equal(item.version, 1)
  assert.deepEqual(item.reviewHistory.map(e => e.action), ['accept', 'suspend', 'restore'])
  assert.ok(item.reviewHistory.every(e => e.reviewedBy === 'dsh_approval'))
})

test('legacy records open without history, including previously accepted whitespace', async () => {
  const { record, map, call, review } = await fixture()
  const itemId = await record()
  const old = { ...map.get(itemId), title: '   ' }
  delete old.reviewHistory
  map.set(itemId, experienceItemSchema.parse(old))
  assert.deepEqual((await call('get', { itemId })).item.reviewHistory, [])
  await review(itemId, 'accept')
  assert.equal(map.get(itemId).reviewHistory.length, 1)
})

test('invalid workspace resolution fails closed for every data tool', async () => {
  const { services, call, record, review, search, map } = await fixture()
  const itemId = await record()
  await record('B')
  const original = structuredClone(map)
  for (const result of [undefined, null, {}, { id: '' }, { id: '   ' }, { id: 4 }]) {
    services.workspaceRegistry.resolveByPath = async () => result
    await assert.rejects(call('list', {}), /workspace/)
    await assert.rejects(search(), /workspace/)
    await assert.rejects(record(), /workspace/)
    await assert.rejects(review(itemId, 'accept'), /workspace/)
    await assert.rejects(call('delete', { itemId }), /workspace/)
    assert.deepEqual(await call('get', { itemId }), { found: false })
  }
  assert.deepEqual(map, original)
})

test('foreign and unknown IDs look identical, without asking for approval', async () => {
  const { record, review, call, services } = await fixture()
  const other = await record('B')
  let prompts = 0
  services.approval.request = async () => { prompts++; return 'allowed-once' }
  for (const itemId of [other, 'missing']) {
    await assert.rejects(review(itemId, 'accept'), { message: 'not_found' })
    await assert.rejects(call('delete', { itemId }), { message: 'not_found' })
    assert.deepEqual(await call('get', { itemId }), { found: false })
  }
  assert.equal((await call('list', {})).total, 0)
  assert.equal(prompts, 0)
})

test('whitespace-only input is rejected on write and on ID lookup', async () => {
  const { map, call, review } = await fixture()
  for (const key of ['title', 'when', 'expectedEffect', 'content']) {
    await assert.rejects(call('record', { ...input, [key]: key === 'content' ? ['valid', '  '] : '  ' }))
  }
  await assert.rejects(call('get', { itemId: '  ' }))
  await assert.rejects(call('delete', { itemId: '  ' }))
  await assert.rejects(review('  ', 'accept'))
  assert.equal(map.size, 0)
})

test('denied, cancelled, unavailable and missing approvals leave data intact', async () => {
  const { record, review, call, map, services } = await fixture()
  const id = await record()
  const retired = await record()
  await review(retired, 'reject')
  const initial = structuredClone(map)
  for (const outcome of ['rejected', 'cancelled', 'unavailable', undefined]) {
    services.approval = outcome ? { request: async () => outcome } : undefined
    await assert.rejects(review(id, 'accept'), /approval/)
    await assert.rejects(call('delete', { itemId: retired }), /approval/)
  }
  assert.deepEqual(map, initial)
})

test('stale retire after concurrent suspension is rejected, preserving newer history', async () => {
  const { record, review, map, services } = await fixture()
  const id = await record()
  await review(id, 'accept')
  const hold = pauseNext(services)
  const pending = review(id, 'retire')
  await hold.entered
  await review(id, 'suspend')
  hold.grant()
  await assert.rejects(pending, /stale_review/)
  assert.deepEqual(map.get(id).reviewHistory.map(e => e.action), ['accept', 'suspend'])
})

test('stale approval is rejected even if state, version and timestamp match again', async () => {
  const { record, review, map, services } = await fixture()
  const id = await record()
  await review(id, 'accept')
  const originalTime = map.get(id).updatedAt
  const hold = pauseNext(services)
  const pending = review(id, 'retire')
  await hold.entered
  await review(id, 'suspend')
  await review(id, 'restore')
  map.set(id, { ...map.get(id), updatedAt: originalTime })
  hold.grant()
  await assert.rejects(pending, /stale_review/)
  assert.equal(map.get(id).state, 'probation')
})

test('the workspace is checked again after waiting for approval', async () => {
  const { record, review, map, services, call } = await fixture()
  const itemId = await record()
  await review(itemId, 'reject')
  const hold = pauseNext(services)
  const pending = call('delete', { itemId })
  await hold.entered
  services.workspaceRegistry.resolveByPath = async () => ({ id: 'B' })
  hold.grant()
  await assert.rejects(pending, /not_found/)
  assert.ok(map.has(itemId))
})

test('a changed retired record is not deleted under the old approval', async () => {
  const { record, review, map, services, call } = await fixture()
  const itemId = await record()
  await review(itemId, 'reject')
  const hold = pauseNext(services)
  const pending = call('delete', { itemId })
  await hold.entered
  map.set(itemId, { ...map.get(itemId), version: 2 })
  hold.grant()
  await assert.rejects(pending, /stale_review/)
  assert.ok(map.has(itemId))
})

test('only one concurrent deletion can succeed, including queued storage writes', async () => {
  const { record, review, items, call, search } = await fixture()
  const itemId = await record()
  await assert.rejects(call('delete', { itemId }), /retired/)
  await review(itemId, 'reject')
  const remove = items.delete
  items.delete = async key => {
    await new Promise(resolve => setImmediate(resolve))
    return remove(key)
  }
  const results = await Promise.allSettled([call('delete', { itemId }), call('delete', { itemId })])
  assert.equal(results.filter(r => r.status === 'fulfilled').length, 1)
  assert.equal(results.find(r => r.status === 'rejected').reason.message, 'not_found')
  assert.deepEqual(await call('get', { itemId }), { found: false })
  assert.equal((await call('list', {})).total, 0)
  assert.equal(await search(), 0)
})

async function autonomous(config) {
  const f = await fixture(config)
  const agent = { session: { header: { cwd: 'A' }, id: 'session-a' } }
  const signal = new AbortController().signal
  const payload = { agent, turn: 1, signal, modelSelection: { provider: 'p', model: 'm' } }
  const messages = [{ source: { kind: 'user' }, content: [{ type: 'text', text: '核对库存' }] }]
  const reply = { candidates: [{ record: { ...input, title: '核对库存', when: '核对库存时',
    checks: ['核对件数'] }, evidence_ids: ['r1'] }] }
  let calls = 0
  f.services.llm = { async prepareCall() {
    calls++
    return { config: {}, async *stream() {
      yield { type: 'block-start', blockType: 'text', index: 0 }
      yield { type: 'block-end', index: 0, block: { type: 'text', text: JSON.stringify(reply) } }
      yield { type: 'finish', reason: { kind: 'stop' } }
    } }
  } }
  const enter = async turn => (await f.hooks['agent/pre-step'](
    { ...payload, messages, turn }, async () => ({ kind: 'enter', messages }))).messages
  const emit = (type, data) => f.hooks['session/event'](agent.session, { type, data: { ...data, turn: 1 } })
  const result = (text = '库存记录', isError = false, name = 'read') => {
    emit('tool/call', { name, callId: 'a', step: 1, arguments: '{}' })
    emit('tool/result', { step: 1, message: { toolCallId: 'a', isError, content: [{ type: 'text', text }] } })
  }
  const end = async (kind = 'completed') => {
    await f.hooks['agent/turn-stopping'](payload)
    await f.hooks['agent/turn-stopping'](payload)
    emit('turn/end', { reason: { kind } })
    await new Promise(resolve => setImmediate(resolve))
  }
  await enter(1)
  return { ...f, agent, result, enter, end, reply, calls: () => calls }
}

test('automatic evidence survives get and review, with separate candidate recall policy', async () => {
  const f = await autonomous()
  f.result()
  await f.end()
  assert.equal(f.calls(), 1)
  const [id] = f.map.keys()
  const { item } = await f.call('get', { itemId: id })
  assert.equal(item.createdBy, 'automatic')
  assert.deepEqual(item.evidenceCalls, ['a'])
  assert.equal((await f.call('search', { query: '库存' })).count, 0)
  assert.match((await f.enter(2))[1].content[0].text, /未审核/)
  await f.review(id, 'accept')
  assert.equal((await f.call('search', { query: '库存' })).count, 1)
  assert.match((await f.enter(3))[1].content[0].text, /已审核/)
  await f.review(id, 'suspend')
  assert.equal((await f.enter(4)).length, 1)
})

test('no learning on failures, credentials, PEM activity, or disabled extraction', async () => {
  for (const args of [['failure', true], ['api_key=private'], ['text', false, 'experience_get'], []]) {
    const f = await autonomous(args.length ? {} : { autoExtract: false })
    f.result(...args)
    await f.end()
    assert.equal(f.calls(), 0)
    assert.equal(f.map.size, 0)
  }
})

test('no publishing on invalid evidence, interrupted turn, workspace drift or provider failure', async () => {
  for (const scenario of ['citation', 'abort', 'workspace', 'provider']) {
    const f = await autonomous()
    f.result()
    if (scenario === 'citation') f.reply.candidates[0].evidence_ids = ['r9']
    if (scenario === 'workspace') f.agent.session.header.cwd = 'B'
    if (scenario === 'provider') f.services.llm.prepareCall = async () => { throw Error('offline') }
    await f.end(scenario === 'abort' ? 'aborted' : 'completed')
    assert.equal(f.map.size, 0)
  }
})

test('candidate opt-out and recall opt-out are independent of learning', async () => {
  for (const config of [{ allowUnreviewed: false }, { autoRecall: false }]) {
    const f = await autonomous(config)
    f.result()
    await f.end()
    assert.equal(f.map.size, 1)
    assert.equal((await f.enter(2)).length, 1)
    await f.review([...f.map.keys()][0], 'accept')
    assert.equal((await f.enter(3)).length, config.autoRecall === false ? 1 : 2)
  }
})
