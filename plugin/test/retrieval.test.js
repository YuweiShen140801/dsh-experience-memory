/**
 * PEM v0.7 — unit tests for BM25 coarse retrieval (zero domain stopwords,
 * dynamic IDF weighting, review-free unified active eligibility, workspace isolation).
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  FIELD_WEIGHTS,
  scoreItem,
  searchItems,
  tokenizeQuery,
} from '../retrieval.js'

const NOW = Date.parse('2026-06-01T00:00:00.000Z')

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
    state: 'candidate',
    trustLevel: 'active',
    origin: 'tool_method',
    stats: { hits: 0, conflicts: 0 },
    createdAt: '2026-05-25T00:00:00.000Z',
    updatedAt: '2026-05-25T00:00:00.000Z',
    createdBy: 'automatic',
    workspaceId: 'ws-1',
    ...overrides,
  }
}

test('中文查询：助词切分不产生跨助词噪音 bigram，并按相关度排序', () => {
  const tokens = tokenizeQuery('禅道的分页接口')
  assert.ok(!tokens.includes('道的'))
  assert.ok(!tokens.includes('的分'))
  assert.deepEqual(tokens, ['禅道', '分页', '页接', '接口'])

  const items = [
    makeItem({ itemId: 'a', title: '禅道接口分页查询', when: '调用禅道接口做分页查询时' }),
    makeItem({ itemId: 'b', title: 'Git 提交规范', when: '提交代码前' }),
  ]
  const { total, results } = searchItems(items, '禅道分页', { workspaceId: 'ws-1', nowMs: NOW })
  assert.equal(total, 1)
  assert.equal(results[0].item.itemId, 'a')
  assert.deepEqual(results[0].matchedFields, ['when', 'title'])
})

test('英文查询：跳过纯语法虚词但保留实质词，纯虚词查询不退化为空', () => {
  assert.deepEqual(tokenizeQuery('How to fix the API pagination'), ['how', 'fix', 'api', 'pagination'])
  assert.deepEqual(tokenizeQuery('to be'), ['to', 'be'])

  const items = [
    makeItem({ itemId: 'a', title: 'API pagination guide', when: 'Calling REST API' }),
    makeItem({ itemId: 'b', title: 'Deploy checklist', when: 'Before release' }),
  ]
  const { total, results } = searchItems(items, 'the API pagination', { workspaceId: 'ws-1', nowMs: NOW })
  assert.equal(total, 1)
  assert.equal(results[0].item.itemId, 'a')
})

test('BM25 IDF 自动降权工作区高频通用词，区分性主题词排在前面', () => {
  // "service" appears in every record; "redis" is distinctive to item b.
  const items = [
    makeItem({ itemId: 'a', title: 'service startup', when: 'debugging service error' }),
    makeItem({ itemId: 'b', title: 'redis timeout', when: 'service redis connection pool' }),
    makeItem({ itemId: 'c', title: 'service logging', when: 'service log rotation' }),
    makeItem({ itemId: 'd', title: 'service metrics', when: 'service dashboard setup' }),
  ]
  const { results } = searchItems(items, 'service redis', { workspaceId: 'ws-1', nowMs: NOW })
  assert.equal(results[0].item.itemId, 'b')
  assert.ok(results[0].score > results[1].score * 1.5)
})

test('统一免审资格：默认检索 active（含 legacy probation），排除 observe / disabled / 过期', () => {
  const items = [
    makeItem({ itemId: 'active-cand', state: 'candidate', trustLevel: 'active', title: 'docker build' }),
    makeItem({ itemId: 'legacy-prob', state: 'probation', trustLevel: undefined, title: 'docker build' }),
    makeItem({ itemId: 'obs', state: 'candidate', trustLevel: 'observe', title: 'docker build' }),
    makeItem({ itemId: 'dis', state: 'candidate', trustLevel: 'disabled', title: 'docker build' }),
    makeItem({ itemId: 'susp', state: 'suspended', trustLevel: 'active', title: 'docker build' }),
    makeItem({ itemId: 'expired', state: 'candidate', trustLevel: 'active', title: 'docker build',
      updatedAt: '2026-01-01T00:00:00.000Z', createdAt: '2026-01-01T00:00:00.000Z' }),
  ]
  const activeOnly = searchItems(items, 'docker build', { workspaceId: 'ws-1', nowMs: NOW })
  assert.deepEqual(activeOnly.results.map(r => r.item.itemId).sort(), ['active-cand', 'legacy-prob'])

  // includeObserve allows extraction merge/supersede to find observe entries too
  const withObserve = searchItems(items, 'docker build', { workspaceId: 'ws-1', includeObserve: true, nowMs: NOW })
  assert.deepEqual(withObserve.results.map(r => r.item.itemId).sort(), ['active-cand', 'legacy-prob', 'obs'])
})

test('origins 与 excludeIds 过滤支持双时机召回', () => {
  const items = [
    makeItem({ itemId: 'm1', origin: 'tool_method', title: 'pytest flag', when: 'running pytest' }),
    makeItem({ itemId: 'p1', kind: 'pitfall', origin: 'tool_pitfall', title: 'pytest cache error', when: 'pytest permission error' }),
  ]
  const onError = searchItems(items, 'pytest error', {
    workspaceId: 'ws-1',
    origins: ['tool_pitfall'],
    nowMs: NOW,
  })
  assert.deepEqual(onError.results.map(r => r.item.itemId), ['p1'])

  const excluded = searchItems(items, 'pytest', {
    workspaceId: 'ws-1',
    excludeIds: new Set(['m1']),
    nowMs: NOW,
  })
  assert.deepEqual(excluded.results.map(r => r.item.itemId), ['p1'])
})

test('冲突降权：已有 1 次冲突的 active 经验排序低于无冲突经验', () => {
  const items = [
    makeItem({ itemId: 'clean', title: 'eslint config', when: 'running eslint', stats: { hits: 0, conflicts: 0 } }),
    makeItem({ itemId: 'conflicted', title: 'eslint config', when: 'running eslint', stats: { hits: 0, conflicts: 1 } }),
  ]
  const { results } = searchItems(items, 'eslint config', { workspaceId: 'ws-1', nowMs: NOW })
  assert.equal(results[0].item.itemId, 'clean')
  assert.ok(results[0].score > results[1].score)
})

test('unless 永不参与正向匹配，字段权重顺序保持 when > title > content', () => {
  assert.deepEqual(FIELD_WEIGHTS, {
    when: 0.35, title: 0.25, content: 0.20, retrieval: 0.15, preconditions: 0.10, expectedEffect: 0.10,
  })
  const onlyUnless = makeItem({ itemId: 'a', title: 'other', when: 'other', unless: ['k8s'] })
  assert.equal(searchItems([onlyUnless], 'k8s', { workspaceId: 'ws-1', nowMs: NOW }).total, 0)

  const byWhen = scoreItem(makeItem({ when: 'k8s' }), ['k8s'])
  const byTitle = scoreItem(makeItem({ title: 'k8s' }), ['k8s'])
  const byContent = scoreItem(makeItem({ content: ['k8s'] }), ['k8s'])
  assert.ok(byWhen.score > byTitle.score && byTitle.score > byContent.score)
})

test('workspace 隔离与缺失 workspaceId 拒绝检索', () => {
  const items = [
    makeItem({ itemId: 'a', title: 'foo', workspaceId: 'ws-1' }),
    makeItem({ itemId: 'b', title: 'foo', workspaceId: 'ws-2' }),
  ]
  assert.deepEqual(searchItems(items, 'foo', { workspaceId: 'ws-1', nowMs: NOW }).results.map(r => r.item.itemId), ['a'])
  for (const workspaceId of [undefined, null, '', '   ', ' ws-1']) {
    assert.throws(() => searchItems(items, 'foo', { workspaceId }), /workspaceId/)
  }
})

test('中英文双向检索只命中索引，旧记录仍能用正文检索', () => {
  const opts = { workspaceId: 'ws-1', nowMs: NOW }
  const retrieval = { zh: ['考勤统计'], en: ['attendance statistics'] }
  for (const [title, query] of [['考勤统计', 'attendance'], ['attendance statistics', '考勤']]) {
    const legacy = makeItem({ title })
    assert.equal(searchItems([legacy], query, opts).total, 0)
    assert.equal(searchItems([legacy], title, opts).total, 1)
    const [hit] = searchItems([{ ...legacy, retrieval }], query, opts).results
    assert.deepEqual(hit.matchedFields, ['retrieval'])
    assert.equal(searchItems([{ ...legacy, retrieval, trustLevel: 'observe' }], query, opts).total, 0)
  }
})
