/**
 * PEM — unit tests for the retrieval algorithm (pure functions only; no storage
 * or persistence touched).
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  FIELD_WEIGHTS,
  scoreItem,
  searchItems,
  tokenizeQuery,
} from '../retrieval.js'

function makeItem(overrides = {}) {
  return {
    itemId: 'item-1',
    version: 1,
    kind: 'workflow',
    title: '',
    when: '',
    preconditions: [],
    unless: [],
    content: [],
    expectedEffect: '',
    checks: [],
    state: 'probation',
    createdAt: '2026-01-01T00:00:00.000Z',
    updatedAt: '2026-01-01T00:00:00.000Z',
    createdBy: 'manual',
    workspaceId: 'ws-1',
    ...overrides,
  }
}

const close = (actual, expected, message) =>
  assert.ok(Math.abs(actual - expected) < 1e-9, `${message}: got ${actual}, want ${expected}`)

test('中文查询：bigram 匹配并正确排序', () => {
  const items = [
    makeItem({
      itemId: 'a',
      title: '禅道接口分页查询',
      when: '调用禅道接口做分页查询时',
      updatedAt: '2026-01-03T00:00:00.000Z',
    }),
    makeItem({ itemId: 'b', title: 'Git 提交规范', when: '提交代码前' }),
  ]
  const { total, results } = searchItems(items, '禅道分页', { workspaceId: 'ws-1' })
  // query bigrams: 禅道 道分 分页 -> 3 unique tokens
  // item a: title matches 禅道,分页 (2/3); when matches 禅道,分页 (2/3)
  // score = 0.25*(2/3) + 0.35*(2/3) = 0.4
  assert.equal(total, 1)
  assert.equal(results.length, 1)
  assert.equal(results[0].item.itemId, 'a')
  assert.deepEqual(results[0].matchedFields, ['when', 'title'])
  close(results[0].score, 0.4, 'chinese score')
})

test('英文查询：保留完整单词并统一小写', () => {
  const items = [
    makeItem({
      itemId: 'a',
      title: 'API pagination guide',
      when: 'Calling the REST API',
      updatedAt: '2026-01-02T00:00:00.000Z',
    }),
    makeItem({ itemId: 'b', title: 'Deploy checklist', when: 'Before release' }),
  ]
  const { total, results } = searchItems(items, 'API pagination', { workspaceId: 'ws-1' })
  // tokens: api, pagination (2). item a: title 2/2, when 1/2
  // score = 0.25*1.0 + 0.35*0.5 = 0.425
  assert.equal(total, 1)
  assert.equal(results[0].item.itemId, 'a')
  assert.deepEqual(results[0].matchedFields, ['when', 'title'])
  close(results[0].score, 0.425, 'english score')
})

test('中英文混合查询：中文 bigram 与英文 token 并存', () => {
  const tokens = tokenizeQuery('禅道 API 分页')
  assert.deepEqual(tokens, ['禅道', 'api', '分页'])

  const item = makeItem({ itemId: 'a', title: '禅道 API 分页', when: '调用 ZenTao API' })
  const { total } = searchItems([item], '禅道 API 分页', { workspaceId: 'ws-1' })
  assert.equal(total, 1)
})

test('完全无关的查询返回空', () => {
  const items = [makeItem({ itemId: 'a', title: 'hello', when: 'world' })]
  const { total, results } = searchItems(items, 'xyzzy unrelated', { workspaceId: 'ws-1' })
  assert.equal(total, 0)
  assert.deepEqual(results, [])
})

test('空白查询返回空', () => {
  const items = [makeItem({ itemId: 'a', title: 'hello' })]
  assert.deepEqual(tokenizeQuery('   '), [])
  const { total, results } = searchItems(items, '   ', { workspaceId: 'ws-1' })
  assert.equal(total, 0)
  assert.deepEqual(results, [])
})

test('多条经验排序：score 降序，再 updatedAt 降序，再 itemId', () => {
  const items = [
    makeItem({ itemId: 'e', title: 'foo', when: 'nothing', updatedAt: '2026-01-04T00:00:00.000Z' }),
    makeItem({ itemId: 'c', title: 'foo bar', when: 'foo', updatedAt: '2026-01-01T00:00:00.000Z' }),
    makeItem({ itemId: 'd', title: 'foo', when: 'nothing', updatedAt: '2026-01-04T00:00:00.000Z' }),
    makeItem({ itemId: 'a', title: 'foo', when: 'nothing', updatedAt: '2026-01-02T00:00:00.000Z' }),
    makeItem({ itemId: 'b', title: 'foo', when: 'nothing', updatedAt: '2026-01-03T00:00:00.000Z' }),
  ]
  const { results } = searchItems(items, 'foo', { workspaceId: 'ws-1' })
  // c scores 0.6 (title+when); the rest score 0.25, ordered by updatedAt desc:
  // 01-04 (e,d) -> 01-03 (b) -> 01-02 (a); e and d tie on updatedAt so itemId asc (d before e).
  assert.deepEqual(results.map(r => r.item.itemId), ['c', 'd', 'e', 'b', 'a'])
})

test('kind 过滤', () => {
  const items = [
    makeItem({ itemId: 'a', kind: 'workflow', title: 'foo', when: 'foo' }),
    makeItem({ itemId: 'b', kind: 'pitfall', title: 'foo', when: 'foo' }),
  ]
  const { total, results } = searchItems(items, 'foo', { workspaceId: 'ws-1', kind: 'pitfall' })
  assert.equal(total, 1)
  assert.deepEqual(results.map(r => r.item.itemId), ['b'])
})

test('limit 限制：total 为命中总数，results 被截断', () => {
  const items = [
    makeItem({ itemId: 'a', title: 'foo', when: 'foo', updatedAt: '2026-01-03T00:00:00.000Z' }),
    makeItem({ itemId: 'b', title: 'foo', when: 'foo', updatedAt: '2026-01-02T00:00:00.000Z' }),
    makeItem({ itemId: 'c', title: 'foo', when: 'foo', updatedAt: '2026-01-01T00:00:00.000Z' }),
  ]
  const { total, results } = searchItems(items, 'foo', { workspaceId: 'ws-1', limit: 2 })
  assert.equal(total, 3)
  assert.equal(results.length, 2)
  assert.deepEqual(results.map(r => r.item.itemId), ['a', 'b'])
})

test('重复关键词去重，不抬高分数', () => {
  assert.deepEqual(tokenizeQuery('api api api'), ['api'])
  const item = makeItem({ itemId: 'a', title: 'api', when: 'nothing' })
  const { results } = searchItems([item], 'api api api', { workspaceId: 'ws-1' })
  assert.equal(results.length, 1)
  close(results[0].score, 0.25, 'dedup score')
})

test('不同 workspace 隔离', () => {
  const items = [
    makeItem({ itemId: 'a', title: 'foo', when: 'foo', workspaceId: 'ws-1' }),
    makeItem({ itemId: 'b', title: 'foo', when: 'foo', workspaceId: 'ws-2' }),
  ]
  const scoped = searchItems(items, 'foo', { workspaceId: 'ws-1' })
  assert.equal(scoped.total, 1)
  assert.deepEqual(scoped.results.map(r => r.item.itemId), ['a'])

  // a missing workspaceId must reject rather than degrade to a global search
  assert.throws(() => searchItems(items, 'foo'), /workspaceId/)
})

test('缺失 workspaceId 拒绝检索', () => {
  assert.throws(() => searchItems([], 'foo'), /workspaceId/)
  assert.throws(() => searchItems([], 'foo', {}), /workspaceId/)
  assert.throws(() => searchItems([], 'foo', { workspaceId: '' }), /workspaceId/)
})

test('状态过滤：probation 之外默认不参与检索', () => {
  const items = [
    makeItem({ itemId: 'cand', state: 'candidate', title: 'foo' }),
    makeItem({ itemId: 'prob', state: 'probation', title: 'foo' }),
    makeItem({ itemId: 'susp', state: 'suspended', title: 'foo' }),
    makeItem({ itemId: 'ret', state: 'retired', title: 'foo' }),
  ]
  const { total, results } = searchItems(items, 'foo', { workspaceId: 'ws-1' })
  assert.equal(total, 1)
  assert.deepEqual(results.map(r => r.item.itemId), ['prob'])
})

test('unless 不参与正向匹配', () => {
  const onlyUnless = makeItem({
    itemId: 'a',
    title: 'something else',
    when: 'other context',
    unless: ['foo'],
  })
  const { total } = searchItems([onlyUnless], 'foo', { workspaceId: 'ws-1' })
  assert.equal(total, 0)

  const withMatch = makeItem({
    itemId: 'b',
    title: 'foo bar',
    when: 'context',
    unless: ['foo baz'],
  })
  const { results } = searchItems([withMatch], 'foo', { workspaceId: 'ws-1' })
  assert.equal(results.length, 1)
  assert.deepEqual(results[0].matchedFields, ['title'])
  close(results[0].score, 0.25, 'unless not scored')
})

test('字段权重：各字段按权重计入总分', () => {
  const weights = {
    when: 0.35,
    title: 0.25,
    content: 0.20,
    preconditions: 0.10,
    expectedEffect: 0.10,
  }
  assert.deepEqual(FIELD_WEIGHTS, weights)

  const cases = [
    ['when', 'foo'],
    ['title', 'foo'],
    ['content', ['foo']],
    ['preconditions', ['foo']],
    ['expectedEffect', 'foo'],
  ]
  for (const [field, value] of cases) {
    const item = makeItem({ itemId: field, [field]: value })
    const { results } = searchItems([item], 'foo', { workspaceId: 'ws-1' })
    assert.equal(results.length, 1, `${field} should match`)
    close(results[0].score, weights[field], `${field} weight`)
    assert.deepEqual(results[0].matchedFields, [field], `${field} matchedFields`)
  }
})

test('scoreItem 直接返回原始 score 与 matchedFields', () => {
  const item = makeItem({ itemId: 'a', title: 'alpha beta', when: 'gamma' })
  const { score, matchedFields } = scoreItem(item, ['alpha'])
  close(score, 0.25, 'scoreItem score')
  assert.deepEqual(matchedFields, ['title'])
})

test('reject malformed workspace IDs before scoring even when there are no matches', () => {
  for (const workspaceId of [null, 0, {}, '   ', ' ws-1']) {
    assert.throws(() => searchItems([], '', { workspaceId }), /workspaceId/)
  }
})
