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

async function fixture() {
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
    get: key => services[key], logger: { warn() {} },
    tools: { register: tool => tools.set(tool.name, tool) },
    effect: setup => setup(),
  })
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
  return { map, items, services, call, record, review, search }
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
  assert.equal((await call('ping', {})).version, '0.4.2')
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
