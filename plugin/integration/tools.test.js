// Use the real DSH defineTool, output validator, PEM v0.7 entrypoint and zod schema.
// Only the host services are simulated. No Desktop sessions or stores are opened.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { validateJsonSchemaValue } from '@deepseek-ai/dsh-tools'
import { apply } from '../index.js'
import { experienceItemSchema } from '../schema.js'

const input = {
  title: '测试分页', kind: 'workflow', when: '调用分页接口翻页时',
  content: ['从第 1 页起逐页核对 total 字段'], expectedEffect: '结果完整无漏页',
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
  const search = async (q = '分页') => (await call('search', { query: q })).count
  return { map, items, services, call, record, review, search, hooks }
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
  assert.equal((await call('ping', {})).version, '0.7.0')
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
  const rerankInputs = []
  let extractCalls = 0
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
  let nextRerankReply = payloadObj => ({ selected: payloadObj.candidates[0]?.id ?? null })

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
    await f.hooks['agent/turn-stopping']({ ...payload, turn: current })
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
    rerankInputs,
    enter,
    midStep,
    end,
    setExtract: fn => { nextExtractReply = fn },
    setRerank: fn => { nextRerankReply = fn },
    extractCalls: () => extractCalls,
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
  assert.equal(item.policy, 'v0.7')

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
