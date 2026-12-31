// Use the real DSH defineTool, output validator, PEM v0.8 entrypoint and zod schema.
// Only the host services are simulated. No Desktop sessions or stores are opened.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { validateJsonSchemaValue } from '@deepseek-ai/dsh-tools'
import { apply } from '../index.js'
import { experienceItemSchema } from '../schema.js'

const input = {
  title: '测试分页', kind: 'workflow', when: '调用分页接口翻页时',
  content: ['从第 1 页起逐页核对 total 字段'], expectedEffect: '结果完整无漏页',
}

async function fixture(config = {}) {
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
  let disposer
  await apply({
    get: key => services[key], logger: { warn() {}, info() {} },
    on: (event, hook) => { hooks[event] = hook },
    tools: { register: tool => tools.set(tool.name, tool) },
    effect: setup => { disposer = setup() },
  }, { diagnosticsLogPath: false, ...config })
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
  const search = async (q = '分页') => (await call('search', { query: q })).count
  return { map, items, services, call, record, review, search, hooks, dispose: () => disposer?.() }
}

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

test('v0.7 免审手动录入立即可检索，并支持直接 suspend / restore / retire 与审批记录', async () => {
  const { call, record, review, search } = await fixture()
  const ping = await call('ping', {})
  assert.equal(ping.version, '0.9.1')
  assert.equal(ping.status, 'ok')
  assert.equal(ping.storageReady, true)
  assert.equal(ping.autonomyInstalled, true)
  const itemId = await record()
  assert.equal(await search(), 1)
  await review(itemId, 'suspend')
  assert.equal(await search(), 0)
  await review(itemId, 'restore')
  assert.equal(await search(), 1)
  const { item } = await call('get', { itemId })
  assert.equal(item.trustLevel, 'active')
  assert.deepEqual(item.reviewHistory.map(e => e.action), ['suspend', 'restore'])
  assert.ok(item.reviewHistory.every(e => e.reviewedBy === 'dsh_approval'))

  const second = await record()
  await review(second, 'retire')
  assert.equal(await search(), 1)
  await call('delete', { itemId: second })
  assert.deepEqual(await call('get', { itemId: second }), { found: false })
})

test('legacy records open cleanly without v0.7 fields or reviewHistory', async () => {
  const { record, map, call, review } = await fixture()
  const itemId = await record()
  const old = { ...map.get(itemId), title: '   ' }
  delete old.reviewHistory
  delete old.trustLevel
  delete old.origin
  delete old.stats
  map.set(itemId, experienceItemSchema.parse(old))
  assert.deepEqual((await call('get', { itemId })).item.reviewHistory, [])
  await review(itemId, 'accept')
  assert.equal(map.get(itemId).trustLevel, 'active')
  assert.equal(map.get(itemId).origin, 'reviewed')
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

test('denied, cancelled, unavailable and missing approvals leave data intact', async () => {
  const { record, review, call, map, services } = await fixture()
  const id = await record()
  const retired = await record()
  await review(retired, 'reject')
  const initial = structuredClone(map)
  for (const outcome of ['rejected', 'cancelled', 'unavailable', undefined]) {
    services.approval = outcome ? { request: async () => outcome } : undefined
    await assert.rejects(review(id, 'suspend'), /approval/)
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
  assert.equal(map.get(id).state, 'suspended')
})

async function autonomous(config = {}, query = '排查构建失败问题') {
  const f = await fixture(config)
  const agent = { session: { header: { cwd: 'A' }, id: 'session-a' } }
  const signal = new AbortController().signal
  const payload = { agent, turn: 1, signal, modelSelection: { provider: 'p', model: 'm' } }
  let current = 1
  const extractionInputs = []
  const macroInputs = []
  const rerankInputs = []
  let extractCalls = 0
  let macroCalls = 0
  let rerankCalls = 0
  let nextExtractReply = () => ({
    action: 'add',
    kind: 'method',
    title: '构建清理缓存',
    refs: ['r1', 'r2'],
    when: '排查项目构建失败时',
    unless: ['首次全新环境'],
    steps: ['先清理旧构建缓存再重新执行构建命令'],
    checks: ['确认构建退出码为 0'],
    basis: '重试后工具返回成功',
  })
  let nextMacroReply = () => ({ decisions: [], more: false })
  let nextRerankReply = payloadObj => ({ selected: payloadObj.candidates[0] ? [payloadObj.candidates[0].id] : [] })

  f.services.llm = {
    async prepareCall() {
      return {
        config: {},
        async *stream(options) {
          const raw = options.messages[0].content[0].text
          let out
          if (options.purpose === 'pem-rerank') {
            rerankCalls++
            const parsed = JSON.parse(raw)
            rerankInputs.push(parsed)
            out = nextRerankReply(parsed)
          } else if (options.purpose === 'pem-macro-extraction') {
            macroCalls++
            const parsed = JSON.parse(raw)
            macroInputs.push(parsed)
            out = nextMacroReply(parsed)
          } else {
            extractCalls++
            const parsed = JSON.parse(raw)
            extractionInputs.push(parsed)
            out = nextExtractReply(parsed)
          }
          yield { type: 'block-start', blockType: 'text', index: 0 }
          yield { type: 'block-end', index: 0, block: { type: 'text', text: JSON.stringify(out) } }
          yield { type: 'finish', reason: { kind: 'stop' } }
        },
      }
    },
  }

  const enter = async (turn, text = query) => {
    current = turn
    const messages = [{ source: { kind: 'user' }, content: [{ type: 'text', text }] }]
    return (await f.hooks['agent/pre-step']({ ...payload, messages, turn },
      async () => ({ kind: 'enter', messages }))).messages
  }
  const midStep = async () => {
    return (await f.hooks['agent/pre-step']({ ...payload, messages: [], turn: current },
      async () => ({ kind: 'enter', messages: [] }))).messages
  }
  const emit = (type, data) => f.hooks['session/event'](agent.session, { type, data: { ...data, turn: current } })
  const answer = text => emit('assistant/message', {
    message: { content: [{ type: 'reasoning', text: 'HIDDEN' }, { type: 'text', text }] },
  })
  const result = (text = 'build ok', isError = false, name = 'bash', step = 1, argsObj = { cmd: 'build', step }) => {
    const callId = `call_${current}_${step}`
    emit('tool/call', { name, callId, step, arguments: JSON.stringify(argsObj) })
    emit('tool/result', { step, message: { toolCallId: callId, isError, content: [{ type: 'text', text }] } })
  }
  const recover = () => {
    result('cache lock error', true, 'bash', 1, { cmd: 'npm run build' })
    result('build succeeded', false, 'bash', 2, { cmd: 'npm run clean && npm run build' })
  }
  const end = async (kind = 'completed') => {
    if (kind === 'completed') await f.hooks['agent/turn-stopping']({ ...payload, turn: current })
    emit('turn/end', { reason: { kind } })
    await new Promise(resolve => setImmediate(resolve))
    await new Promise(resolve => setImmediate(resolve))
  }
  await enter(1)
  return {
    ...f,
    agent,
    result,
    recover,
    answer,
    extractionInputs,
    macroInputs,
    rerankInputs,
    enter,
    midStep,
    end,
    setExtract: fn => { nextExtractReply = fn },
    setMacro: fn => { nextMacroReply = fn },
    setRerank: fn => { nextRerankReply = fn },
    extractCalls: () => extractCalls,
    macroCalls: () => macroCalls,
    rerankCalls: () => rerankCalls,
  }
}

test('免审提取 -> 自动检索(auto rerank) -> 紧凑注入 -> 命中计数，且 rerank=null 时不误注入', async () => {
  const f = await autonomous()
  f.recover()
  await f.end()
  assert.equal(f.extractCalls(), 1)
  assert.equal(f.map.size, 1)
  const [id] = f.map.keys()
  const item = f.map.get(id)
  assert.equal(item.trustLevel, 'active')
  assert.equal(item.origin, 'tool_method')
  assert.equal(item.policy, 'v0.9.1')

  // Immediately searchable via experience_search without manual approval
  assert.equal((await f.call('search', { query: '构建失败' })).count, 1)

  // Turn 2: auto rerank selects the item -> compact hint injected & hit counter incremented
  const msgs = await f.enter(2, '排查构建失败问题')
  assert.equal(f.rerankCalls(), 1)
  assert.equal(msgs.length, 2)
  assert.match(msgs[1].content[0].text, /PEM参考｜来源:工具验证方法/)
  assert.match(msgs[1].content[0].text, /清理旧构建缓存/)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.map.get(id).stats.hits, 1)

  // Turn 3: when reranker returns null (not applicable), nothing is injected
  f.setRerank(() => ({ selected: null }))
  const skipped = await f.enter(3, '构建失败但仅做日志归档')
  assert.equal(skipped.length, 1)
})

test('双时机利用：工具报错后 mid-step 定向注入 pitfall，重复同类报错累计冲突并在阈值自动熔断', async () => {
  const f = await autonomous({ rerank: 'off' }, '执行依赖安装')
  // Turn 1: learn an active tool_pitfall directly (no manual approval needed!)
  f.setExtract(() => ({
    action: 'add',
    kind: 'pitfall',
    title: 'EACCES 权限冲突避坑',
    refs: ['r1'],
    when: '执行 bash 命令遇到 EACCES 权限报错时',
    unless: ['使用容器 root 用户'],
    steps: ['不要重复全局安装，改用本地目录前缀'],
    checks: ['确认无 EACCES 报错'],
    basis: '工具直接返回 EACCES 报错',
  }))
  f.result('EACCES permission denied global prefix', true, 'bash', 1, { cmd: 'npm i -g foo' })
  await f.end()
  const [pitfallId] = f.map.keys()
  assert.equal(f.map.get(pitfallId).trustLevel, 'active')
  assert.equal(f.map.get(pitfallId).origin, 'tool_pitfall')

  // Turn 2: pre-task does NOT inject tool_pitfall; after bash fails with EACCES, mid-step injects it!
  const step1 = await f.enter(2, '安装命令行工具')
  assert.equal(step1.length, 1)
  f.result('EACCES permission denied global prefix', true, 'bash', 1, { cmd: 'npm i -g bar' })
  const step2 = await f.midStep()
  assert.equal(step2.length, 1)
  assert.equal(step2[0].source.timing, 'on_error')
  assert.match(step2[0].content[0].text, /PEM报错避坑参考/)

  // Same error recurs on step 2 after hint -> conflict #1 recorded
  f.result('EACCES permission denied global prefix', true, 'bash', 2, { cmd: 'npm i -g bar --force' })
  f.setExtract(() => ({ action: 'skip', reason: 'already tracked' }))
  await f.end()
  assert.equal(f.map.get(pitfallId).stats.conflicts, 1)
  assert.equal(f.map.get(pitfallId).trustLevel, 'active')

  // Turn 3: same error recurs again after hint -> conflict #2 -> auto-disabled!
  await f.enter(3, '再次安装命令行工具')
  f.result('EACCES permission denied global prefix', true, 'bash', 1, { cmd: 'npm i -g baz' })
  assert.equal((await f.midStep()).length, 1)
  f.result('EACCES permission denied global prefix', true, 'bash', 2, { cmd: 'npm i -g baz --force' })
  await f.end()
  assert.equal(f.map.get(pitfallId).stats.conflicts, 2)
  assert.equal(f.map.get(pitfallId).trustLevel, 'disabled')

  // Turn 4: disabled pitfall is no longer recalled on error
  await f.enter(4, '第三次安装命令行工具')
  f.result('EACCES permission denied global prefix', true, 'bash', 1, { cmd: 'npm i -g qux' })
  assert.equal((await f.midStep()).length, 0)
})

test('合并与覆盖：observe 假设经独立工具证据 merge 升级为 active；用户纠错 supersede 停用旧条', async () => {
  const f = await autonomous({ rerank: 'off' }, '设计数据库迁移方案')
  // Turn 1: text-only hypothesis stored as observe (not searchable/recalled)
  f.answer('数据库迁移应当先备份再执行增量脚本，并核对表结构差异。'.repeat(5))
  f.setExtract(() => ({
    action: 'add',
    kind: 'hypothesis',
    title: '数据库迁移先备份',
    refs: ['a1'],
    when: '执行数据库迁移脚本时',
    unless: ['只读查询'],
    steps: ['先导出快照再执行迁移'],
    checks: ['核对表行数'],
    basis: '纯文本建议待验证',
  }))
  await f.end()
  const [hypId] = f.map.keys()
  assert.equal(f.map.get(hypId).trustLevel, 'observe')
  assert.equal((await f.call('search', { query: '数据库迁移' })).count, 0)

  // Turn 2: real tool execution sees `hypId` in `existing` and merges -> upgrades to active, version 2!
  await f.enter(2, '执行数据库迁移并验证')
  f.result('migration backup ok', false, 'bash', 1, { cmd: 'pg_dump && migrate' })
  f.setExtract(payloadObj => {
    assert.ok(payloadObj.existing.some(e => e.id === hypId))
    return {
      action: 'merge',
      targetId: hypId,
      kind: 'method',
      title: '数据库迁移先备份后校验',
      refs: ['r1'],
      when: '执行数据库迁移脚本时',
      unless: ['内存测试库'],
      steps: ['先导出快照再执行迁移并校验约束'],
      checks: ['校验迁移日志无报错'],
      basis: '迁移命令成功执行',
    }
  })
  await f.end()
  assert.equal(f.map.size, 1)
  assert.equal(f.map.get(hypId).version, 2)
  assert.equal(f.map.get(hypId).trustLevel, 'active')
  assert.equal(f.map.get(hypId).origin, 'tool_method')
  assert.equal((await f.call('search', { query: '数据库迁移' })).count, 1)

  // Turn 3: recalled hypId, then Turn 4 user corrects -> supersede disables hypId and activates replacement!
  const recalled = await f.enter(3, '执行数据库迁移脚本')
  assert.equal(recalled.length, 2)
  f.answer('已按快照方案执行迁移')
  f.setExtract(() => ({ action: 'skip', reason: 'no new info' }))
  await f.end()

  await f.enter(4, '不对，数据库迁移不能手工跑 pg_dump，必须走 CI 迁移流水线')
  f.answer('明白，改为走 CI 迁移流水线')
  f.setExtract(payloadObj => {
    assert.ok(payloadObj.existing.some(e => e.id === hypId))
    return {
      action: 'supersede',
      targetId: hypId,
      kind: 'feedback',
      title: '数据库迁移改走 CI 流水线',
      refs: ['u1', 'p1'],
      when: '执行数据库迁移脚本时',
      unless: ['本地开发库'],
      steps: ['通过 CI 迁移流水线触发而非手工备份执行'],
      checks: ['确认 CI 迁移任务状态成功'],
      basis: '用户在后续轮次明确纠正了手工迁移流程',
    }
  })
  await f.end()
  assert.equal(f.map.get(hypId).trustLevel, 'disabled')
  const newest = [...f.map.values()].find(i => i.itemId !== hypId)
  assert.equal(newest.trustLevel, 'active')
  assert.equal(newest.origin, 'user_feedback')
  assert.deepEqual(newest.supersedes, [hypId])
})

test('隐私内容、中断、工作区漂移、节费单次读取与模型故障保护', async () => {
  for (const scenario of ['private', 'single_read', 'abort', 'workspace', 'provider']) {
    const f = await autonomous({ rerank: 'off' }, scenario === 'private' ? '不要记住这个构建流程' : '检查配置')
    if (scenario === 'single_read') {
      f.result('ordinary config', false, 'read', 1, { file_path: 'a.txt' })
    } else {
      f.recover()
    }
    if (scenario === 'workspace') f.agent.session.header.cwd = 'B'
    if (scenario === 'provider') f.services.llm.prepareCall = async () => { throw new Error('offline') }
    await f.end(scenario === 'abort' ? 'aborted' : 'completed')
    assert.equal(f.map.size, 0, scenario)
  }
})

const indexedReply = {
  action: 'add', kind: 'method', title: '构建缓存清理', when: '构建失败时',
  steps: ['清理缓存后重新构建'], refs: ['r2'], unless: [], checks: ['确认成功'],
  basis: '工具返回成功', retrieval: { zh: ['构建失败'], en: ['build failure'] },
}

test('同一提取调用写入双语索引，英文查询命中中文经验，索引不进入提示', async () => {
  const f = await autonomous()
  f.setExtract(() => indexedReply)
  f.recover()
  await f.end()
  assert.equal(f.extractCalls(), 1)
  const [item] = f.map.values()
  assert.deepEqual(item.retrieval, indexedReply.retrieval)
  await f.call('get', { itemId: item.itemId })
  assert.equal(await f.search('build failure'), 1)
  const messages = await f.enter(2, 'build failure')
  assert.equal(f.rerankCalls(), 1)
  assert.equal(f.rerankInputs[0].candidates[0].retrieval, undefined)
  assert.match(messages[1].content[0].text, /清理缓存/)
  assert.doesNotMatch(messages[1].content[0].text, /build failure/)
  f.setExtract(() => ({ ...indexedReply, action: 'merge', targetId: item.itemId,
    retrieval: { zh: ['缓存锁'], en: ['cache lock'] } }))
  f.recover()
  await f.end()
  assert.equal(await f.search('build failure'), 0)
  assert.equal(await f.search('cache lock'), 1)
})

test('索引字段也受提取隐私检查保护', async () => {
  const f = await autonomous()
  f.setExtract(() => ({ ...indexedReply, retrieval: { zh: ['构建'], en: ['user@example.org'] } }))
  f.recover()
  await f.end()
  assert.equal(f.extractCalls(), 1)
  assert.equal(f.map.size, 0)
})

test('超过 256 次工具调用分段覆盖到最后一条，保留全轮证据编号', async () => {
  const f = await autonomous()
  f.setExtract(packet => {
    const id = packet.timeline.at(-1).id
    return { ...indexedReply, refs: [id], when: '操作 ' + id }
  })
  for (let step = 1; step <= 265; step++) f.result('success', false, 'bash', step)
  await f.end()
  assert.deepEqual(f.extractionInputs.flatMap(p => p.timeline.map(t => t.id)),
    Array.from({ length: 265 }, (_, i) => 'r' + (i + 1)))
  assert.equal(f.map.size, 23)
  assert.deepEqual([...f.map.values()].at(-1).evidenceCalls, ['call_1_265'])
})

test('同一轮分批多条，逐条校验，重复页无进展即停', async () => {
  const f = await autonomous()
  const extra = { ...indexedReply, when: '另一种条件' }
  f.setExtract(packet => ({
    decisions: packet.staged.length ? [extra] : [
      indexedReply, indexedReply, { ...extra, refs: ['r99'] },
      { ...extra, title: 'user@example.org' }, null, { action: 'skip' },
    ],
    more: true,
  }))
  f.recover()
  await f.midStep()
  assert.equal(f.extractCalls(), 3)
  assert.equal(f.map.size, 2)
  await f.end()
  assert.equal(f.map.size, 2)
  assert.deepEqual([...f.map.values()].map(m => m.when), [indexedReply.when, extra.when])
})

test('阶段切换后继续提取，旧分段引用不能用于新证据', async () => {
  const f = await autonomous()
  f.setExtract(() => [indexedReply, { ...indexedReply, refs: ['r5'], when: '校验' }])
  for (let i = 1; i <= 4; i++) f.result('ok', false, 'bash', i)
  f.result('ok', false, 'verify', 5)
  await f.midStep()
  assert.equal(f.extractCalls(), 1)
  assert.equal(f.map.size, 1)
  await f.end()
  assert.equal(f.map.size, 2)
  assert.deepEqual([...f.map.values()].at(-1).evidenceCalls, ['call_1_5'])
})

test('分段保存后主请求失败、中断、敏感数据或工作区漂移均保留已写入经验', async () => {
  for (const kind of ['private', 'aborted', 'error', 'workspace']) {
    const f = await autonomous()
    f.recover()
    await f.midStep()
    assert.equal(f.extractCalls(), 1)
    assert.equal(f.map.size, 1)
    const before = structuredClone(f.map)
    if (kind === 'private') f.result('user@example.org', false, 'read', 3)
    else f.result('later', false, 'bash', 4)
    if (kind === 'workspace') f.agent.session.header.cwd = 'B'
    await f.end(['aborted', 'error'].includes(kind) ? kind : 'completed')
    assert.deepEqual(f.map, before)
    assert.equal(f.map.size, 1)
    assert.equal(f.extractCalls(), 1)
  }
})

test('同类报错去重，且显式配置 maxErrorReranks 时仍生效', async () => {
  const f = await autonomous({ maxErrorReranks: 2 })
  f.setExtract(() => ({ ...indexedReply, kind: 'pitfall', refs: ['r1'], when: 'bash' }))
  f.result('denied', true)
  await f.end()
  await f.enter(2)
  f.setRerank(() => ({ selected: [] }))
  for (const [i, error] of ['denied', 'denied', 'timeout', 'offline'].entries()) {
    f.result(error, true, 'bash', i + 1)
    assert.equal((await f.midStep()).length, 0)
    assert.equal(f.rerankCalls(), [1, 1, 2, 2][i])
  }
})

test('单次决策数组不设条数上限，前段失败不阻塞后段', async () => {
  const f = await autonomous()
  f.setExtract(packet => {
    if (packet.timeline[0].id === 'r1') throw new Error('unavailable')
    return { decisions: Array.from({ length: 15 }, (_, i) => ({
      ...indexedReply, refs: ['r13'], when: '独立条件' + i,
    })) }
  })
  for (let step = 1; step <= 13; step++) f.result('ok', false, 'bash', step)
  await f.end()
  assert.equal(f.extractCalls(), 2)
  assert.equal(f.map.size, 15)
})

test('下一页模型失败，已验证的上一页在请求下一页前就已入库', async () => {
  const f = await autonomous()
  let committedBeforeNextPage = false
  f.setExtract(packet => {
    if (!packet.staged.length) return { decisions: [indexedReply], more: true }
    committedBeforeNextPage = f.map.size === 1
    throw new Error('next page unavailable')
  })
  f.recover()
  await f.midStep()
  assert.equal(committedBeforeNextPage, true)
  await f.end('error')
  assert.equal(f.map.size, 1)
  assert.deepEqual([...f.map.values()][0].evidenceCalls, ['call_1_2'])
})

test('提取期间工作区发生变化，写入前再次检查且不跨区保存', async () => {
  const f = await autonomous()
  f.setExtract(() => {
    f.agent.session.header.cwd = 'B'
    return indexedReply
  })
  f.recover()
  await f.midStep()
  await f.end()
  assert.equal(f.extractCalls(), 1)
  assert.equal(f.map.size, 0)
})

test('已保存的阶段合并在后续报错时不回滚，轮末不重复写入', async () => {
  const f = await autonomous()
  f.recover()
  await f.end()
  const [targetId] = f.map.keys()
  await f.enter(2, '构建失败后验证新的缓存清理方法')
  f.setExtract(() => ({ ...indexedReply, action: 'merge', targetId }))
  f.recover()
  await f.midStep()
  assert.equal(f.map.get(targetId).version, 2)
  await f.end('error')
  assert.equal(f.map.get(targetId).version, 2)
  assert.equal(f.map.size, 1)
})

test('隔离敏感参数与结果，前后安全工具分别入库，回答不跨轮复述', async () => {
  const f = await autonomous()
  f.setExtract(p => {
    const id = p.timeline.at(-1).id
    return { ...indexedReply, refs: [id], when: '条件' + id }
  })
  f.result('before', false, 'bash', 1)
  f.result('private-result', true, 'bash', 2, { cmd: 'user@example.org' })
  f.result('x'.repeat(1300) + '11010119900101001X', false, 'bash', 3, { cmd: 'private-args' })
  f.result('after', false, 'bash', 4)
  f.answer('private-echo')
  await f.end()
  assert.deepEqual(f.extractionInputs.map(p => p.timeline.map(r => r.step)), [[1], [4]])
  assert.deepEqual([...f.map.values()].map(i => i.evidenceCalls), [['call_1_1'], ['call_1_4']])
  await f.enter(2, '其他任务')
  f.result('ok', false, 'bash', 1)
  await f.end()
  assert.doesNotMatch(JSON.stringify([f.extractionInputs, f.rerankInputs, [...f.map.values()]]),
    /private-|example\.org|11010119900101001X/)
})

test('敏感报错不精排，敏感回答不提取，随后安全操作继续学习', async () => {
  const f = await autonomous()
  f.result('失败 13800000000', true)
  await f.midStep()
  f.answer('user@example.org')
  f.result('OK', false, 'bash', 2)
  f.setExtract(() => ({ ...indexedReply, refs: ['r1'] }))
  await f.end()
  assert.equal(f.rerankCalls(), 0)
  assert.equal(f.extractCalls(), 1)
  assert.deepEqual([...f.map.values()][0].evidenceCalls, ['call_1_2'])
  assert.doesNotMatch(JSON.stringify(f.extractionInputs), /13800000000|example\.org/)
})

test('用户拒绝记录或输入敏感信息时整轮阻断自动提取和精排', async () => {
  const f = await autonomous()
  f.recover()
  await f.end()
  for (const [i, text] of ['不要记录构建失败', '构建失败 user@example.org'].entries()) {
    await f.enter(i + 2, text)
    f.recover()
    await f.midStep()
    await f.end()
  }
  assert.equal(f.extractCalls(), 1)
  assert.equal(f.rerankCalls(), 0)
})

test('存储打开失败（如 0 字节损坏库）时 experience_ping 报 degraded 且落盘 startup 诊断', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pem-diag-fail-'))
  const logPath = join(dir, 'pem-diagnostics.jsonl')
  try {
    const tools = new Map()
    const hooks = {}
    const err = Object.assign(new Error("unit 'pem': file is not valid JSON"), {
      name: 'StorageError',
      code: 'malformed-medium',
    })
    await apply({
      get: key => (key === 'storageDomain' ? { open: async () => { throw err } } : undefined),
      logger: { warn() {}, info() {} },
      on: (event, hook) => { hooks[event] = hook },
      tools: { register: tool => tools.set(tool.name, tool) },
      effect() {},
    }, { diagnosticsLogPath: logPath })

    assert.equal(Object.keys(hooks).length, 0)
    const pingTool = tools.get('experience_ping')
    const ping = await pingTool.execute({}, {})
    assert.deepEqual(validateJsonSchemaValue(pingTool.output.schema, ping, ''), [])
    assert.equal(ping.status, 'degraded')
    assert.equal(ping.storageReady, false)
    assert.equal(ping.autonomyInstalled, false)
    assert.match(ping.issue, /storage_malformed/)

    const entries = (await readFile(logPath, 'utf8')).trim().split('\n').map(l => JSON.parse(l))
    assert.equal(entries.length, 1)
    assert.equal(entries[0].event, 'startup')
    assert.equal(entries[0].storageReady, false)
    assert.equal(entries[0].autonomyInstalled, false)
    assert.equal(entries[0].errorClass, 'storage_malformed')
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('持久化诊断日志完整记录提取、决策、落盘、召回、隔离与脱敏保护', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pem-diag-full-'))
  const logPath = join(dir, 'pem-diagnostics.jsonl')
  try {
    const f = await autonomous({ diagnosticsLogPath: logPath })
    f.result('sensitive user@example.org 13812345678', false, 'read', 0, { path: 'secret.txt' })
    f.recover()
    f.setExtract(() => ({
      decisions: [
        { action: 'skip', reason: 'routine' },
        { ...indexedReply, refs: ['r99'] },
        { ...indexedReply, refs: ['r2'] },
      ],
      more: false,
    }))
    await f.end()
    await f.enter(2, '构建失败时如何处理')
    await f.dispose()

    const rawLog = await readFile(logPath, 'utf8')
    assert.ok(!rawLog.includes('user@example.org'))
    assert.ok(!rawLog.includes('13812345678'))
    const entries = rawLog.trim().split('\n').map(l => JSON.parse(l))
    const events = new Set(entries.map(e => e.event))
    for (const expected of ['startup', 'isolate', 'extract_trigger', 'llm_call', 'extract_decision', 'persist', 'recall']) {
      assert.ok(events.has(expected), `missing diagnostic event: ${expected}`)
    }
    assert.ok(entries.some(e => e.event === 'extract_decision' && e.outcome === 'skipped' && e.reason === 'model_skip'))
    assert.ok(entries.some(e => e.event === 'extract_decision' && e.outcome === 'rejected' && e.reason === 'unknown_ref_id'))
    assert.ok(entries.some(e => e.event === 'extract_decision' && e.outcome === 'saved' && e.itemId))
    assert.ok(entries.some(e => e.event === 'persist' && e.ok === true && e.itemId))
    assert.ok(entries.some(e => e.event === 'recall' && e.timing === 'pre_task' && e.outcome === 'injected'))
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('DSH bash 非零退出尾标（isError=false）正确识别为失败，支持 pitfall 提取与 on_error 召回', async () => {
  const f = await autonomous({ rerank: 'off' }, '运行 python 文档依赖检查')
  f.setExtract(() => ({
    action: 'add',
    kind: 'pitfall',
    title: '缺少 fitz 库避坑',
    refs: ['r1'],
    when: 'bash 执行 python 导入 fitz 报错 ModuleNotFoundError 时',
    unless: ['已安装 PyMuPDF'],
    steps: ['改用 pypdf 解析 PDF 而非重复导入 fitz'],
    checks: ['确认 pypdf 导入退出码为 0'],
    basis: '工具输出以 [exit code: 1] 结束',
  }))
  // Simulate DSH bash: isError is false, output > 1200 chars, failure trailer at end
  f.result('info '.repeat(260) + '\nModuleNotFoundError: No module named fitz\n[exit code: 1]', false, 'bash', 1, { command: 'python3 -c "import fitz"' })
  // Plus an untruncated failure so pitfall qualifies for active trustLevel
  f.result('ModuleNotFoundError: No module named fitz\n[exit code: 1]', false, 'bash', 2, { command: 'python3 -c "import fitz" # retry' })
  f.setExtract(() => ({
    action: 'add',
    kind: 'pitfall',
    title: '缺少 fitz 库避坑',
    refs: ['r1', 'r2'],
    when: 'bash 执行 python 导入 fitz 报错 ModuleNotFoundError 时',
    unless: ['已安装 PyMuPDF'],
    steps: ['改用 pypdf 解析 PDF 而非重复导入 fitz'],
    checks: ['确认 pypdf 导入退出码为 0'],
    basis: '工具输出以 [exit code: 1] 结束',
  }))
  await f.end()
  assert.equal(f.map.size, 1)
  const [pit] = f.map.values()
  assert.equal(pit.origin, 'tool_pitfall')
  assert.equal(pit.trustLevel, 'active')
  // Verify the preserved failure tail made it into extraction evidence even for >1200 char output
  assert.match(f.extractionInputs[0].evidence[0].output, /\[exit code: 1\]/)

  // Next turn: bash again fails with isError=false + [exit code: 1] -> triggers on_error recall!
  await f.enter(2, '解析 PDF 文件')
  f.result('ModuleNotFoundError: No module named fitz\n[exit code: 1]', false, 'bash', 1, { command: 'python3 -c "import fitz"' })
  const mid = await f.midStep()
  assert.equal(mid.length, 1)
  assert.equal(mid[0].source.timing, 'on_error')
  assert.match(mid[0].content[0].text, /改用 pypdf/)
})

test('双层提取：跨轮保留 T1 规范大纲与 T2 产物骨架，轮末自动沉淀 active workflow', async () => {
  const f = await autonomous({ macroMinTools: 4 }, '按规范完成项目发布')
  f.setExtract(() => ({ action: 'skip', reason: 'tactical skip' }))
  // Turn 1 loads skill & fails before completing
  f.result('# 项目发布规范\n## 阶段0 目录\n- [ ] 创建 inputs/work/output\n' + 'x'.repeat(400), false, 'skill', 1, { name: 'release' })
  await f.end('error')
  assert.equal(f.map.size, 0)

  // Turn 2 continues with mkdir + writes -> macro workflow sees Turn 1 outline + Turn 2 phases
  await f.enter(2, '继续完成项目发布')
  f.result('ok', false, 'bash', 1, { description: '建目录', command: 'mkdir -p "BigReleaseProj/{inputs,work,output}"' })
  f.result('Created', false, 'write', 2, { file_path: 'BigReleaseProj/work/build.py', content: 'print(1)' })
  f.result('built', false, 'bash', 3, { description: '执行构建', command: 'python3 BigReleaseProj/work/build.py' })
  f.setMacro(payloadObj => {
    assert.equal(payloadObj.referenceOutlines.length, 1)
    assert.deepEqual(payloadObj.artifactTopology.createdDirectories, [
      '<project_root>/inputs',
      '<project_root>/output',
      '<project_root>/work',
    ])
    const refId = payloadObj.referenceOutlines[0].id
    const execPhase = payloadObj.phases.find(p => p.turn === 2 && p.okCount > 0).id
    return {
      decisions: [{
        action: 'add',
        kind: 'workflow',
        title: '项目发布分目录与核验工作流',
        refs: [refId, execPhase],
        when: ['执行多阶段项目发布', '需要区分输入与输出目录'],
        unless: ['单文件测试'],
        steps: ['先建 inputs/work/output 三目录', '在 work 编写脚本并校验 output'],
        checks: ['原件未改', '成品校验通过'],
        basis: '已加载规范并执行建目录与脚本构建',
        retrieval: { zh: ['项目发布工作流'], en: ['project release workflow'] },
      }],
      more: false,
    }
  })
  await f.end()
  assert.equal(f.macroCalls(), 1)
  assert.equal(f.map.size, 1)
  const [wf] = f.map.values()
  assert.equal(wf.kind, 'workflow')
  assert.equal(wf.trustLevel, 'active')
  assert.equal(wf.triggerReason, 'macro_workflow')
})

test('取消召回条数上限：pre_task 多条适用经验按 workflow 优先装入预算，且单轮支持多次不同 on_error 注入并受总预算保护', async () => {
  const f = await autonomous({ preTaskMaxRecallChars: 6000, onErrorMaxRecallChars: 3000, maxTurnRecallChars: 12000 }, '执行项目发布')
  const now = new Date().toISOString()
  const seed = (id, kind, origin, title, when, stepText) => f.items.put(id, {
    itemId: id, version: 1, kind, title, when, preconditions: [], unless: [],
    content: [stepText], expectedEffect: 'verified', checks: ['核对结果'],
    state: 'candidate', trustLevel: 'active', origin, stats: { hits: 0, conflicts: 0 },
    createdAt: now, updatedAt: now, createdBy: 'automatic', workspaceId: 'A', reviewHistory: [],
  })
  await seed('s1', 'strategy', 'tool_method', '打包脚本策略', '执行项目发布打包时', '用独立脚本执行打包')
  await seed('wf1', 'workflow', 'tool_method', '项目发布全流程', '执行项目发布任务时', '阶段1盘点；阶段2构建；阶段3验收')
  await seed('s2', 'strategy', 'tool_method', '依赖预检策略', '执行项目发布前检查依赖', '先核对 Python 依赖再构建')
  await seed('p1', 'pitfall', 'tool_pitfall', '权限报错避坑', 'bash 遇到 EACCES 权限错误', '不要用全局前缀')
  await seed('p2', 'pitfall', 'tool_pitfall', '缺库报错避坑', 'bash 遇到 ModuleNotFoundError', '改用内置备用库')
  await seed('p3', 'pitfall', 'tool_pitfall', '签名报错避坑', 'bash 遇到 TeamID 签名冲突', '切换系统原生工具')

  // pre_task: rerank returns 3 items with strategy first -> all 3 injected, workflow promoted first!
  f.setRerank(() => ({ selected: ['s1', 'wf1', 's2'] }))
  const step1 = await f.enter(2, '执行项目发布打包与依赖检查')
  assert.equal(step1.length, 2)
  const injectedText = step1[1].content[0].text
  assert.deepEqual(step1[1].source.itemIds, ['wf1', 's1', 's2'])
  assert.ok(injectedText.indexOf('项目发布全流程') < injectedText.indexOf('打包脚本策略'))
  assert.match(injectedText, /依赖预检策略/)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.map.get('wf1').stats.hits, 1)
  assert.equal(f.map.get('s1').stats.hits, 1)
  assert.equal(f.map.get('s2').stats.hits, 1)

  // on_error: 3 distinct errors in the same turn all get their pitfalls injected (no 1-item lock!)
  for (const [stepNum, errText, expectedId] of [
    [1, 'EACCES permission denied\n[exit code: 1]', 'p1'],
    [2, 'ModuleNotFoundError: no fitz\n[exit code: 1]', 'p2'],
    [3, 'different TeamID signature error\n[exit code: 1]', 'p3'],
  ]) {
    f.setRerank(() => ({ selected: [expectedId] }))
    f.result(errText, false, 'bash', stepNum, { command: `cmd_${stepNum}` })
    const mid = await f.midStep()
    assert.equal(mid.length, 1, `missing injection for ${expectedId}`)
    assert.deepEqual(mid[0].source.itemIds, [expectedId])
  }

  // Tight budget test: preTaskMaxRecallChars trims extra items cleanly while keeping workflow first
  const fTight = await autonomous({ preTaskMaxRecallChars: 150 }, '执行项目发布')
  await fTight.items.put('wf1', f.map.get('wf1'))
  await fTight.items.put('s1', f.map.get('s1'))
  fTight.setRerank(() => ({ selected: ['s1', 'wf1'] }))
  const tightStep = await fTight.enter(2, '执行项目发布')
  assert.deepEqual(tightStep[1].source.itemIds, ['wf1'])
})

test('宏观 workflow 提取不限制条数，支持 more=true 受控翻页并在重复页停止', async () => {
  const f = await autonomous({ macroMinTools: 4 }, '执行多阶段项目发布与交付')
  f.setExtract(() => ({ action: 'skip', reason: 'tactical skip' }))
  f.result('# 规范\n## 阶段\n- [ ] 盘点\n' + 'x'.repeat(400), false, 'skill', 1, { name: 'guide' })
  f.result('ok', false, 'bash', 2, { description: '建目录', command: 'mkdir -p "BigProj/{in,work,out}"' })
  f.result('Created', false, 'write', 3, { file_path: 'BigProj/work/a.py', content: 'print(1)' })
  f.result('done', false, 'bash', 4, { description: '校验', command: 'python3 BigProj/work/a.py' })

  const mkWf = (n, refs) => ({
    action: 'add',
    kind: 'workflow',
    title: `独立工作流${n}`,
    refs,
    when: `执行阶段${n}工作流任务时`,
    unless: ['临时调试'],
    steps: [`执行阶段${n}核心步骤`],
    checks: [`核对阶段${n}产出`],
    basis: '规范与执行阶段支持',
    retrieval: { zh: [`阶段${n}工作流`], en: [`stage ${n} workflow`] },
  })

  f.setMacro(payloadObj => {
    const refs = [payloadObj.referenceOutlines[0].id, payloadObj.phases.find(p => p.okCount > 0 && p.family !== 'load_skill').id]
    if (!payloadObj.staged.length) {
      return { decisions: [mkWf(1, refs), mkWf(2, refs), mkWf(3, refs)], more: true }
    }
    if (payloadObj.staged.length === 3) {
      return { decisions: [mkWf(4, refs)], more: true }
    }
    // Page 3 repeats an already-saved workflow -> zero progress -> pagination stops cleanly
    return { decisions: [mkWf(4, refs)], more: true }
  })

  await f.end()
  assert.equal(f.macroCalls(), 3)
  assert.equal(f.map.size, 4)
  assert.deepEqual([...f.map.values()].map(i => i.title).sort(), ['独立工作流1', '独立工作流2', '独立工作流3', '独立工作流4'])
})
