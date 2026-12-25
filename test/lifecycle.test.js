/**
 * PEM — unit tests for the experience lifecycle (states, review transitions,
 * review history, delete/access/authorization rules, listing). Pure functions
 * only; no storage or persistence touched.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  applyTransition,
  assertSameWorkspace,
  authorize,
  canDelete,
  listExperiences,
  reviewHistoryOf,
  transitionState,
} from '../lifecycle.js'

function makeItem(overrides = {}) {
  return {
    itemId: 'item-1',
    version: 1,
    kind: 'workflow',
    title: 'Example',
    when: 'when it applies',
    preconditions: [],
    unless: [],
    content: ['step'],
    expectedEffect: 'the effect',
    checks: [],
    state: 'candidate',
    createdAt: '2026-01-01T00:00:00.000Z',
    updatedAt: '2026-01-01T00:00:00.000Z',
    createdBy: 'manual',
    workspaceId: 'ws-1',
    ...overrides,
  }
}

/** Minimal in-memory stand-in for the domain's `KvTable` (get/put/delete/entries/update). */
function makeMockTable(records = {}) {
  const map = new Map(Object.entries(records))
  return {
    get(key) { return map.get(key) },
    put(key, value) { map.set(key, value) },
    delete(key) { return map.delete(key) },
    entries() { return map.entries() },
    update(key, fn) {
      const current = map.get(key)
      if (current === undefined) throw new Error(`missing-key: ${key}`)
      const next = fn(current)
      map.set(key, next)
      return next
    },
  }
}

const T1 = '2026-02-01T00:00:00.000Z'
const T2 = '2026-02-02T00:00:00.000Z'

test('旧 candidate 记录兼容性（无 reviewHistory 视为空数组）', () => {
  const old = makeItem({ state: 'candidate' })
  assert.equal(old.reviewHistory, undefined)
  assert.deepEqual(reviewHistoryOf(old), [])

  const result = applyTransition(old, 'accept', 'looks good', 'user', T1)
  assert.ok(result.item)
  assert.equal(result.item.state, 'probation')
  assert.equal(result.item.version, 1)
  assert.equal(result.item.reviewHistory.length, 1)
  assert.equal(result.item.reviewHistory[0].fromState, 'candidate')
})

test('candidate 审核通过：accept → probation', () => {
  assert.deepEqual(transitionState('candidate', 'accept'), { toState: 'probation' })
})

test('candidate 被拒绝：reject → retired', () => {
  assert.deepEqual(transitionState('candidate', 'reject'), { toState: 'retired' })
})

test('probation 暂停：suspend → suspended', () => {
  assert.deepEqual(transitionState('probation', 'suspend'), { toState: 'suspended' })
})

test('suspended 恢复：restore → probation', () => {
  assert.deepEqual(transitionState('suspended', 'restore'), { toState: 'probation' })
})

test('retired 不允许恢复', () => {
  const result = transitionState('retired', 'restore')
  assert.ok(result.error)
})

test('非法状态转换被拒绝', () => {
  assert.ok(transitionState('probation', 'accept').error)     // accept only from candidate
  assert.ok(transitionState('candidate', 'retire').error)     // retire only from probation/suspended
  assert.ok(transitionState('candidate', 'suspend').error)    // suspend only from probation
  assert.ok(transitionState('suspended', 'accept').error)     // accept only from candidate
  assert.ok(transitionState('probation', 'restore').error)    // restore only from suspended
  assert.ok(transitionState('candidate', 'unknown').error)    // unknown action
})

test('审核历史正确追加，version 不变，updatedAt 更新', () => {
  const table = makeMockTable({ a: makeItem({ itemId: 'a', state: 'candidate', version: 1 }) })

  const first = table.update('a', current => applyTransition(current, 'accept', 'approved', 'user', T1).item)
  assert.equal(first.state, 'probation')
  assert.equal(first.version, 1)
  assert.equal(first.updatedAt, T1)
  assert.deepEqual(first.reviewHistory, [{
    action: 'accept', fromState: 'candidate', toState: 'probation',
    reason: 'approved', reviewedAt: T1, reviewedBy: 'user',
  }])

  const second = table.update('a', current => applyTransition(current, 'suspend', 'paused', 'user', T2).item)
  assert.equal(second.state, 'suspended')
  assert.equal(second.version, 1)
  assert.equal(second.updatedAt, T2)
  assert.equal(second.reviewHistory.length, 2)
  assert.deepEqual(second.reviewHistory[1], {
    action: 'suspend', fromState: 'probation', toState: 'suspended',
    reason: 'paused', reviewedAt: T2, reviewedBy: 'user',
  })
})

test('跨 workspace 审核被拒绝', () => {
  const item = makeItem({ itemId: 'a', workspaceId: 'ws-2' })
  const result = assertSameWorkspace(item, 'ws-1')
  assert.ok(result.error)
  assert.deepEqual(assertSameWorkspace(makeItem({ workspaceId: 'ws-1' }), 'ws-1'), {})
})

test('跨 workspace 删除被拒绝', () => {
  const item = makeItem({ itemId: 'a', state: 'retired', workspaceId: 'ws-2' })
  assert.ok(assertSameWorkspace(item, 'ws-1').error)
})

test('未退休的经验不允许删除', () => {
  assert.equal(canDelete(makeItem({ state: 'candidate' })), false)
  assert.equal(canDelete(makeItem({ state: 'probation' })), false)
  assert.equal(canDelete(makeItem({ state: 'suspended' })), false)
  assert.equal(canDelete(makeItem({ state: 'retired' })), true)
})

test('删除后不可读取', () => {
  const table = makeMockTable({ a: makeItem({ itemId: 'a', state: 'retired' }) })
  assert.ok(table.get('a') !== undefined)
  assert.equal(table.delete('a'), true)
  assert.equal(table.get('a'), undefined)
  assert.equal([...table.entries()].length, 0)
})

test('缺少用户授权时拒绝审核和删除', () => {
  assert.ok(authorize('rejected', 'review').error)
  assert.ok(authorize('cancelled', 'review').error)
  assert.ok(authorize('unavailable', 'review').error)
  assert.ok(authorize('rejected', 'delete').error)
  assert.ok(authorize('cancelled', 'delete').error)
  assert.ok(authorize('unavailable', 'delete').error)
  assert.deepEqual(authorize('allowed-once', 'review'), {})
  assert.deepEqual(authorize('allowed-once', 'delete'), {})
})

test('分页及状态筛选正确', () => {
  const items = [
    makeItem({ itemId: 'a', state: 'candidate', updatedAt: '2026-01-01T00:00:00.000Z' }),
    makeItem({ itemId: 'b', state: 'probation', updatedAt: '2026-01-04T00:00:00.000Z' }),
    makeItem({ itemId: 'c', state: 'probation', updatedAt: '2026-01-03T00:00:00.000Z' }),
    makeItem({ itemId: 'd', state: 'retired', updatedAt: '2026-01-02T00:00:00.000Z' }),
  ]

  const all = listExperiences(items, { workspaceId: 'ws-1' })
  assert.equal(all.total, 4)
  assert.deepEqual(all.results.map(r => r.itemId), ['b', 'c', 'd', 'a'])

  const probation = listExperiences(items, { workspaceId: 'ws-1', state: 'probation' })
  assert.equal(probation.total, 2)
  assert.deepEqual(probation.results.map(r => r.itemId), ['b', 'c'])

  const page = listExperiences(items, { workspaceId: 'ws-1', state: 'probation', offset: 1, limit: 1 })
  assert.equal(page.total, 2)
  assert.deepEqual(page.results.map(r => r.itemId), ['c'])

  const otherWs = listExperiences(items, { workspaceId: 'ws-2' })
  assert.equal(otherWs.total, 0)
})

test('list and access helpers refuse missing or malformed workspace IDs', () => {
  for (const workspaceId of [undefined, null, 0, {}, '', '  ', ' ws-1']) {
    assert.throws(() => listExperiences([makeItem()], { workspaceId }), /workspaceId/)
    assert.throws(() => assertSameWorkspace(makeItem(), workspaceId), /workspaceId/)
  }
  assert.deepEqual(assertSameWorkspace(undefined, 'ws-1'), assertSameWorkspace(makeItem(), 'ws-2'))
})
