/**
 * PEM v0.7 — unit tests for layered admission, merge/supersede validation,
 * and objective provenance trust-level tiering.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { planExtraction, validateExtraction } from '../autonomous/policy.js'

const scope = 'ws-1'
const row = { id: 'r1', tool: 'bash', step: 1, args: 'pytest', output: 'passed', ok: true }
const trace = { turn: 1, scope, private: false, query: '跑测试', answer: '已完成', results: [row] }
const take = (changes = {}, opts) => planExtraction({ ...trace, ...changes }, [], opts)

const baseParsed = {
  action: 'add',
  kind: 'method',
  title: '运行测试前指定配置',
  refs: ['r1'],
  when: '执行项目测试时',
  unless: ['单文件独立脚本'],
  steps: ['先设置环境变量再运行测试命令'],
  checks: ['确认退出码为 0 且用例全部通过'],
  basis: '工具执行返回通过',
}

test('分层准入不依赖回答措辞，跳过孤立单次只读查询与短纯文本', () => {
  for (const answer of ['23', '复核结果：核算正确', 'done', '']) {
    assert.equal(take({ answer }).route, 'tools')
  }
  assert.equal(take({ results: [], answer: '谢谢' }).reason, 'short_text')
  assert.equal(take({ results: [], answer: 'a'.repeat(130) }).route, 'text')

  const read = { ...row, tool: 'read' }
  const grep = { ...row, tool: 'grep' }
  const ls = { ...row, id: 'r0', tool: 'ls' }
  assert.equal(take({ results: [ls, read] }).reason, 'single_lookup')
  assert.equal(take({ results: [grep] }).reason, 'single_lookup')
  assert.equal(take({ results: [{ ...row, tool: 'custom_fetch', readOnly: true }] }).reason, 'single_lookup')
  assert.equal(take({ results: [{ ...read, readOnly: false }] }).route, 'tools')
  assert.equal(take({ results: [read] }, { conserve: false }).route, 'tools')
  assert.equal(take({ results: [{ ...read, ok: false }] }).route, 'tools')
  assert.equal(take({ results: [ls, read, { ...read, id: 'r2', args: 'other' }] }).route, 'tools')
})

test('边界保护、哈希去重与会话预算控制', () => {
  for (const bad of [{ private: true }, { scope: '' }, { interrupted: true }, { private: undefined }]) {
    assert.equal(take(bad).reason, 'boundary')
  }
  const budget = []
  assert.equal(planExtraction(trace, budget).route, 'tools')
  assert.equal(planExtraction({ ...trace, turn: 2 }, budget).reason, 'duplicate')
  assert.equal(planExtraction({ ...trace, turn: 3, query: 'q3' }, budget).route, 'tools')
  assert.equal(planExtraction({ ...trace, turn: 4, query: 'q4' }, budget).route, 'tools')
  assert.equal(planExtraction({ ...trace, turn: 5, query: 'q5' }, budget).reason, 'budget')
})

test('客观证据定级：未截断工具证据 -> active，截断或复述 -> observe，无效引用拒绝', () => {
  assert.equal(validateExtraction(take(), { action: 'skip', reason: 'routine' }), null)
  for (const refs of [[], ['r9'], ['r1', 'r1'], ['a1']]) {
    assert.equal(validateExtraction(take(), { ...baseParsed, refs }), null)
  }

  const activeMethod = validateExtraction(take(), baseParsed)
  assert.equal(activeMethod.trustLevel, 'active')
  assert.equal(activeMethod.origin, 'tool_method')
  assert.equal(activeMethod.record.kind, 'strategy')

  // Echoed recalled method downgrades to observe
  assert.equal(validateExtraction(take({ recalled: true }), baseParsed).trustLevel, 'observe')

  // Truncated-only tool proof downgrades to observe (2400 char threshold)
  assert.equal(validateExtraction(take({ results: [{ ...row, output: 'x'.repeat(1800) }] }), baseParsed).trustLevel, 'active')
  assert.equal(validateExtraction(take({ results: [{ ...row, output: 'x'.repeat(2500) }] }), baseParsed).trustLevel, 'observe')

  // Pitfall requires actual failure evidence
  const failPacket = take({ results: [{ ...row, ok: false }] })
  assert.equal(validateExtraction(failPacket, baseParsed), null)
  const pitfall = validateExtraction(failPacket, { ...baseParsed, kind: 'pitfall' })
  assert.equal(pitfall.trustLevel, 'active')
  assert.equal(pitfall.origin, 'tool_pitfall')
  assert.equal(pitfall.record.kind, 'pitfall')

  // Truncated failure downgrades to observe
  const truncFail = take({ results: [{ ...row, ok: false, output: 'e'.repeat(2600) }] })
  assert.equal(validateExtraction(truncFail, { ...baseParsed, kind: 'pitfall' }).trustLevel, 'observe')

  // Hypothesis is always observe
  const hyp = validateExtraction(take({ results: [], answer: 'a'.repeat(130) }), { ...baseParsed, kind: 'hypothesis', refs: ['a1'] })
  assert.equal(hyp.trustLevel, 'observe')
  assert.equal(hyp.origin, 'hypothesis')
})

test('merge 与 supersede 必须引用白名单 existingIds，不能篡改任意 ID', () => {
  const packet = take()
  const existing = new Set(['item-1'])
  assert.equal(validateExtraction(packet, { ...baseParsed, action: 'merge' }, existing), null)
  assert.equal(validateExtraction(packet, { ...baseParsed, action: 'merge', targetId: 'other' }, existing), null)

  const merged = validateExtraction(packet, { ...baseParsed, action: 'merge', targetId: 'item-1' }, existing)
  assert.equal(merged.action, 'merge')
  assert.equal(merged.targetId, 'item-1')

  const superseded = validateExtraction(packet, { ...baseParsed, action: 'supersede', targetId: 'item-1' }, existing)
  assert.equal(superseded.action, 'supersede')
  assert.equal(superseded.targetId, 'item-1')

  // Replacing a recalled item via supersede with fresh untruncated tool proof stays active,
  // while a redundant add of a recalled item still downgrades to observe.
  const recalledPacket = take({ recalled: true })
  assert.equal(validateExtraction(recalledPacket, baseParsed, existing).trustLevel, 'observe')
  assert.equal(
    validateExtraction(recalledPacket, { ...baseParsed, action: 'supersede', targetId: 'item-1' }, existing).trustLevel,
    'active',
  )
})

test('feedback 需要同会话跟进上下文，允许在上一轮曾召回的情况下进行用户纠错', () => {
  const prev = { turn: 1, scope, private: false, text: '先按旧步骤执行', recalled: true }
  const packet = take({ turn: 2, results: [], query: '不对，应该先过滤再聚合', answer: '好的', previous: prev })
  assert.equal(packet.route, 'followup')
  const fb = validateExtraction(packet, { ...baseParsed, kind: 'feedback', refs: ['u1', 'p1'] })
  assert.equal(fb.trustLevel, 'active')
  assert.equal(fb.origin, 'user_feedback')

  // Feedback without followup context is rejected
  const standalone = take({ turn: 1, results: [], answer: 'a'.repeat(130) })
  assert.equal(validateExtraction(standalone, { ...baseParsed, kind: 'feedback', refs: ['u1'] }), null)
})
