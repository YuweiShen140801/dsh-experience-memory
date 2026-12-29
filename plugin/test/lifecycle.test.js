/**
 * PEM v0.7 — unit tests for lifecycle, review-free trust governance, decay,
 * conflict circuit-breaking, and post-hoc review transitions.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  ACTIVE_DECAY_DAYS,
  CONFLICT_DISABLE_THRESHOLD,
  OBSERVE_TTL_DAYS,
  applyTransition,
  assertSameWorkspace,
  authorize,
  canDelete,
  effectiveTrustLevel,
  isEligibleForUse,
  listExperiences,
  originOf,
  recordConflict,
  recordHit,
  reviewHistoryOf,
  transitionState,
} from '../lifecycle.js'

const DAY = 86_400_000
const NOW = Date.parse('2026-06-01T00:00:00.000Z')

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
    trustLevel: 'active',
    origin: 'manual',
    stats: { hits: 0, conflicts: 0 },
    createdAt: '2026-05-25T00:00:00.000Z',
    updatedAt: '2026-05-25T00:00:00.000Z',
    createdBy: 'manual',
    workspaceId: 'ws-1',
    ...overrides,
  }
}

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

const T1 = '2026-05-26T00:00:00.000Z'
const T2 = '2026-05-27T00:00:00.000Z'

test('旧 candidate 与 probation 记录兼容性（无 trustLevel/stats/reviewHistory）', () => {
  const oldProbation = makeItem({ state: 'probation', trustLevel: undefined, origin: undefined, stats: undefined })
  assert.equal(effectiveTrustLevel(oldProbation, NOW), 'active')
  assert.equal(originOf(oldProbation), 'reviewed')
  assert.equal(isEligibleForUse(oldProbation, 'ws-1', NOW), true)

  const oldManualCand = makeItem({ state: 'candidate', trustLevel: undefined, origin: undefined, stats: undefined })
  assert.equal(effectiveTrustLevel(oldManualCand, NOW), 'observe')
  assert.equal(isEligibleForUse(oldManualCand, 'ws-1', NOW), false)

  const oldAutoCand = makeItem({
    state: 'candidate',
    trustLevel: undefined,
    origin: undefined,
    createdBy: 'automatic',
    sourceSession: 's1',
    sourceTurn: 1,
    triggerReason: 'verified_method',
    evidenceCalls: ['c1'],
  })
  assert.equal(effectiveTrustLevel(oldAutoCand, NOW), 'active')
  assert.equal(originOf(oldAutoCand), 'tool_method')

  assert.deepEqual(reviewHistoryOf(oldManualCand), [])
  const result = applyTransition(oldManualCand, 'accept', 'looks good', 'user', T1)
  assert.equal(result.item.state, 'probation')
  assert.equal(result.item.trustLevel, 'active')
  assert.equal(result.item.origin, 'reviewed')
})

test('事后状态转换：active candidate 可直接 suspend / retire，无需先 accept', () => {
  assert.deepEqual(transitionState('candidate', 'accept'), { toState: 'probation' })
  assert.deepEqual(transitionState('candidate', 'reject'), { toState: 'retired' })
  assert.deepEqual(transitionState('candidate', 'suspend'), { toState: 'suspended' })
  assert.deepEqual(transitionState('candidate', 'retire'), { toState: 'retired' })
  assert.deepEqual(transitionState('probation', 'suspend'), { toState: 'suspended' })
  assert.deepEqual(transitionState('suspended', 'restore'), { toState: 'probation' })
  assert.ok(transitionState('retired', 'restore').error)
  assert.ok(transitionState('probation', 'accept').error)
  assert.ok(transitionState('probation', 'restore').error)
  assert.ok(transitionState('candidate', 'unknown').error)
})

test('冲突熔断与命中统计：达到阈值自动 disabled，restore 可清零冲突恢复', () => {
  let item = makeItem()
  item = recordHit(item, T1)
  assert.equal(item.stats.hits, 1)
  assert.equal(item.stats.lastHitAt, T1)
  assert.equal(effectiveTrustLevel(item, NOW), 'active')

  item = recordConflict(item, T1)
  assert.equal(item.stats.conflicts, 1)
  assert.equal(effectiveTrustLevel(item, NOW), 'active')

  item = recordConflict(item, T2)
  assert.equal(item.stats.conflicts, CONFLICT_DISABLE_THRESHOLD)
  assert.equal(item.trustLevel, 'disabled')
  assert.equal(effectiveTrustLevel(item, NOW), 'disabled')
  assert.equal(isEligibleForUse(item, 'ws-1', NOW), false)

  // forceDisable (e.g. supersede) disables immediately on first conflict
  const superseded = recordConflict(makeItem(), T1, { forceDisable: true })
  assert.equal(superseded.trustLevel, 'disabled')

  // suspend -> restore clears conflicts and reactivates
  const suspended = applyTransition(makeItem({ stats: { hits: 2, conflicts: 2 } }), 'suspend', 'pause', 'user', T1).item
  assert.equal(suspended.trustLevel, 'disabled')
  const restored = applyTransition(suspended, 'restore', 'fixed', 'user', T2).item
  assert.equal(restored.trustLevel, 'active')
  assert.equal(restored.stats.conflicts, 0)
  assert.equal(restored.stats.hits, 2)
})

test('自动过期衰减：observe 超 14 天、active 超 60 天无活动自动 disabled，命中可刷新活跃期', () => {
  const obs = makeItem({ trustLevel: 'observe', updatedAt: '2026-05-01T00:00:00.000Z', createdAt: '2026-05-01T00:00:00.000Z' })
  assert.equal(effectiveTrustLevel(obs, Date.parse('2026-05-10T00:00:00.000Z')), 'observe')
  assert.equal(effectiveTrustLevel(obs, Date.parse('2026-05-01T00:00:00.000Z') + (OBSERVE_TTL_DAYS + 1) * DAY), 'disabled')

  const staleActive = makeItem({ updatedAt: '2026-01-01T00:00:00.000Z', createdAt: '2026-01-01T00:00:00.000Z' })
  const afterDecay = Date.parse('2026-01-01T00:00:00.000Z') + (ACTIVE_DECAY_DAYS + 1) * DAY
  assert.equal(effectiveTrustLevel(staleActive, afterDecay), 'disabled')

  const recentlyHit = recordHit(staleActive, new Date(afterDecay - 5 * DAY).toISOString())
  assert.equal(effectiveTrustLevel(recentlyHit, afterDecay), 'active')
})

test('审核历史正确追加，跨 workspace 与授权校验保持严格', () => {
  const table = makeMockTable({ a: makeItem({ itemId: 'a', state: 'candidate', version: 1 }) })
  const first = table.update('a', current => applyTransition(current, 'accept', 'approved', 'user', T1).item)
  assert.equal(first.state, 'probation')
  assert.equal(first.reviewHistory.length, 1)

  assert.ok(assertSameWorkspace(makeItem({ workspaceId: 'ws-2' }), 'ws-1').error)
  assert.deepEqual(assertSameWorkspace(makeItem({ workspaceId: 'ws-1' }), 'ws-1'), {})
  assert.equal(canDelete(makeItem({ state: 'candidate' })), false)
  assert.equal(canDelete(makeItem({ state: 'retired' })), true)

  assert.ok(authorize('rejected', 'review').error)
  assert.ok(authorize('unavailable', 'delete').error)
  assert.deepEqual(authorize('allowed-once', 'review'), {})
})

test('分页及状态筛选正确，非法 workspaceId 拒绝', () => {
  const items = [
    makeItem({ itemId: 'a', state: 'candidate', updatedAt: '2026-01-01T00:00:00.000Z' }),
    makeItem({ itemId: 'b', state: 'probation', updatedAt: '2026-01-04T00:00:00.000Z' }),
    makeItem({ itemId: 'c', state: 'probation', updatedAt: '2026-01-03T00:00:00.000Z' }),
    makeItem({ itemId: 'd', state: 'retired', updatedAt: '2026-01-02T00:00:00.000Z' }),
  ]
  assert.deepEqual(listExperiences(items, { workspaceId: 'ws-1' }).results.map(r => r.itemId), ['b', 'c', 'd', 'a'])
  assert.deepEqual(
    listExperiences(items, { workspaceId: 'ws-1', state: 'probation', offset: 1, limit: 1 }).results.map(r => r.itemId),
    ['c'],
  )
  for (const workspaceId of [undefined, null, 0, {}, '', '  ', ' ws-1']) {
    assert.throws(() => listExperiences([makeItem()], { workspaceId }), /workspaceId/)
    assert.throws(() => isEligibleForUse(makeItem(), workspaceId), /workspaceId/)
  }
})
