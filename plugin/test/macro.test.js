/**
 * PEM v0.9.0 — unit tests for domain-agnostic Macro Workflow Skeleton,
 * outline extraction, and macro workflow validation.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  buildMacroPayload,
  createMacroState,
  diagnoseMacroExtraction,
  extractDocumentOutline,
  observeMacroEvent,
  recordMacroQuery,
} from '../autonomous/macro.js'

test('extractDocumentOutline 去除 DSH 行号与 XML 包装，保留结构并脱敏目录', () => {
  const doc = [
    '<path>/Users/alice/work/GUIDE.md</path>',
    '<type>file</type>',
    '<content>',
    '1: # Release Workflow',
    '2: ' + 'body '.repeat(400),
    '3: ## Stage 1: Verify',
    '4: 1. **Check artifacts**: inspect /Users/alice/work/dist',
    '5: - [ ] Confirm checksums',
    '6: | Stage | Dir |',
    '7: |---|---|',
    '8: | Output | dist/ |',
    '</content>',
  ].join('\n')
  const out = extractDocumentOutline(doc, 700)
  assert.match(out, /# Release Workflow/)
  assert.match(out, /## Stage 1: Verify/)
  assert.match(out, /- \[ \] Confirm checksums/)
  assert.match(out, /\/Users\/<user>\/work\/dist/)
  assert.ok(!out.includes('/Users/alice'))
  assert.ok(!out.includes('<path>'))
})

test('createMacroState 跨轮累积大纲、抽象项目根并校验 workflow 证据', () => {
  const macro = createMacroState()
  recordMacroQuery(macro, '准备发布包并执行验收')
  observeMacroEvent(macro, {
    callId: 'c1', turn: 1, step: 1, tool: 'skill', args: '{"name":"release-guide"}',
    rawOutput: '# Release Guide\n## Stage 1\n- [ ] Check build\n' + 'x'.repeat(400), ok: true,
  })
  observeMacroEvent(macro, {
    callId: 'c2', turn: 2, step: 1, tool: 'bash',
    args: JSON.stringify({ description: 'Create dirs', command: 'mkdir -p "BigProjectFolder/{inputs,work,output}"' }),
    rawOutput: 'ok', ok: true,
  })
  observeMacroEvent(macro, {
    callId: 'c3', turn: 2, step: 2, tool: 'write',
    args: JSON.stringify({ file_path: 'BigProjectFolder/work/build.py', content: 'print(1)' }),
    rawOutput: 'Created', ok: true,
  })

  const { payload, milestoneMap } = buildMacroPayload(macro)
  assert.equal(payload.referenceOutlines.length, 1)
  assert.deepEqual(payload.artifactTopology.createdDirectories, [
    '<project_root>/inputs',
    '<project_root>/output',
    '<project_root>/work',
  ])
  assert.deepEqual(payload.artifactTopology.writtenArtifactsByDir['<project_root>/work'], ['build.py'])

  const refId = payload.referenceOutlines[0].id
  const phaseId = payload.phases.find(p => p.okCount > 0 && p.turn === 2).id
  const base = {
    action: 'add',
    kind: 'workflow',
    title: '标准分目录构建与发布流程',
    when: ['执行多阶段项目发布', '需要隔离输入、过程与成品目录'],
    unless: ['单文件临时脚本'],
    steps: ['建立 inputs/work/output 分层目录', '在 work/ 编写构建脚本并核验产出'],
    checks: ['确认原件未被覆盖', '核对 output/ 成品完整性'],
    basis: '已加载规范并执行建目录与脚本创建，最终发布阶段尚未执行',
    retrieval: { zh: ['分目录构建发布流程'], en: ['staged build release workflow'] },
  }

  // Reference-only without executed phase must be rejected
  assert.equal(diagnoseMacroExtraction(milestoneMap, { ...base, refs: [refId] }).ok, false)

  // Reference + executed phase accepted, array `when` normalized to string
  const res = diagnoseMacroExtraction(milestoneMap, { ...base, refs: [refId, phaseId] })
  assert.equal(res.ok, true)
  assert.equal(res.mutation.record.kind, 'workflow')
  assert.equal(res.mutation.record.when, '执行多阶段项目发布；需要隔离输入、过程与成品目录')
  assert.equal(res.mutation.trustLevel, 'active')
  assert.equal(res.mutation.triggerReason, 'macro_workflow')
})
