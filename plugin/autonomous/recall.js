/**
 * PEM v0.9.0 — two-stage recall (BM25 coarse retrieval + multi-select semantic
 * rerank) with context-budget packing and no fixed item-count cap.
 */

import { BlockAssembler, createUserMessage } from '@deepseek-ai/dsh-llm'
import { originOf } from '../lifecycle.js'
import { searchItems } from '../retrieval.js'
import { classifyError } from './diagnostics.js'
import { textOf } from './learn.js'
import { parseModelJson } from './policy.js'

const PRE_TASK_ORIGINS = ['tool_method', 'user_feedback', 'reviewed', 'manual']
const ON_ERROR_ORIGINS = ['tool_pitfall', 'tool_method', 'reviewed']

const ORIGIN_LABELS = {
  tool_method: '工具验证方法',
  tool_pitfall: '工具报错教训',
  user_feedback: '用户纠错偏好',
  reviewed: '已复核经验',
  manual: '手动记录',
  hypothesis: '待验证假设',
}

const rerankInstruction = `你是经验适用性筛选器。根据当前任务（或工具报错）判断候选经验中哪些明确适用、能改善操作且未命中例外条件（unless）。
跨语言比较任务意图、操作方向和前提条件，语言差异本身不影响适用性。
不限制入选条数，把所有明确适用且不冗余的经验按重要性从高到低选出（项目工作流 workflow 优先于局部技巧）；不适用或不确定的一律排除。
只输出严格 JSON：{"selected":["<id1>","<id2>"]}；若均不适用返回 {"selected":[]}。不要解释。`

/** Render a compact, low-token reference hint with explicit non-authority framing. */
export function formatRecallHint(item, timing = 'pre_task') {
  const origin = item.kind === 'workflow' ? '项目工作流' : (ORIGIN_LABELS[originOf(item)] ?? '历史经验')
  const header = timing === 'on_error'
    ? `[PEM报错避坑参考｜来源:${origin}｜非权威，冲突时以当前任务和本地文件为准]`
    : `[PEM参考｜来源:${origin}｜非权威，冲突时以当前任务和本地文件为准]`
  const lines = [
    header,
    `标题: ${item.title}`,
    `适用: ${item.when}`,
    `做法: ${item.content.join('；')}`,
  ]
  if (item.unless?.length) lines.push(`例外: ${item.unless.join('；')}`)
  if (item.checks?.length) lines.push(`核对: ${item.checks.join('；')}`)
  return lines.join('\n')
}

function lexicalSelectAll(candidates, timing) {
  const selected = []
  for (const entry of candidates) {
    const { score, matchedFields, matchedTokens } = entry
    const hasWhen = matchedFields.includes('when')
    const tokenCount = matchedTokens.length
    if (timing === 'on_error') {
      const hasCore = hasWhen || matchedFields.includes('title') || matchedFields.includes('content')
      if (hasCore && (tokenCount >= 2 || (matchedFields.length >= 2 && score >= 0.15))) {
        selected.push(entry.item)
      }
    } else if (hasWhen && (tokenCount >= 2 || (matchedFields.length >= 2 && score >= 0.15))) {
      selected.push(entry.item)
    }
  }
  return selected
}

function extractSelectedIds(parsed) {
  if (!parsed || typeof parsed !== 'object') return []
  const raw = parsed.selected
  if (Array.isArray(raw)) {
    return [...new Set(raw.filter(id => typeof id === 'string' && id.trim()).map(id => id.trim()))]
  }
  if (typeof raw === 'string' && raw.trim()) {
    return [raw.trim()]
  }
  return []
}

async function rerankCandidates({ ctx, selection, sessionId, timing, query, candidates, signal, timeoutMs, maxTokens, diag, meta }) {
  const llm = ctx.get('llm')
  if (!llm || !selection) return { items: [], status: 'unavailable' }
  const deadline = AbortSignal.any([signal, AbortSignal.timeout(timeoutMs)])
  const payload = {
    timing,
    query: query.slice(0, 1200),
    candidates: candidates.map(({ item }) => ({
      id: item.itemId,
      kind: item.kind,
      origin: originOf(item),
      title: item.title,
      when: item.when,
      unless: item.unless ?? [],
      steps: item.content.slice(0, item.kind === 'workflow' ? 6 : 3),
    })),
  }
  const start = Date.now()
  const assembler = new BlockAssembler()
  try {
    const call = await llm.prepareCall({
      provider: selection.provider,
      model: selection.model,
      maxTokens,
    }, deadline)
    const messages = [createUserMessage({
      content: [{ type: 'text', text: JSON.stringify(payload) }],
      source: { kind: 'pem-rerank' },
    })]
    for await (const chunk of call.stream({
      ...call.config,
      system: rerankInstruction,
      messages,
      sessionId,
      purpose: 'pem-rerank',
      signal: deadline,
    })) {
      deadline.throwIfAborted()
      assembler.push(chunk)
    }
  } catch (error) {
    diag?.record('llm_call', {
      ...meta,
      purpose: 'pem-rerank',
      provider: selection.provider,
      model: selection.model,
      ok: false,
      elapsedMs: Date.now() - start,
      ...classifyError(error),
    })
    throw error
  }
  const elapsedMs = Date.now() - start
  const usage = assembler.usage
  const finishKind = assembler.finish?.kind ?? 'unknown'
  ctx.logger?.info?.(
    `pem: rerank timing=${timing} elapsedMs=${elapsedMs} tokens=${usage?.totalTokens ?? 'unknown'} finish=${finishKind}`,
  )
  if (finishKind !== 'stop') {
    const failure = assembler.finish?.failure
    diag?.record('llm_call', {
      ...meta,
      purpose: 'pem-rerank',
      provider: selection.provider,
      model: selection.model,
      ok: false,
      elapsedMs,
      inputTokens: usage?.inputTokens,
      outputTokens: usage?.outputTokens,
      totalTokens: usage?.totalTokens,
      finishKind,
      ...(failure ? classifyError(failure) : { errorClass: finishKind === 'max-tokens' ? 'max_tokens' : 'incomplete_finish' }),
    })
    return { items: [], status: 'rerank_incomplete' }
  }
  const raw = textOf(assembler.blocks())
  let parsed
  try {
    parsed = parseModelJson(raw)
  } catch (error) {
    diag?.record('llm_call', {
      ...meta,
      purpose: 'pem-rerank',
      provider: selection.provider,
      model: selection.model,
      ok: false,
      elapsedMs,
      inputTokens: usage?.inputTokens,
      outputTokens: usage?.outputTokens,
      totalTokens: usage?.totalTokens,
      finishKind,
      ...classifyError(error),
    })
    throw error
  }
  diag?.record('llm_call', {
    ...meta,
    purpose: 'pem-rerank',
    provider: selection.provider,
    model: selection.model,
    ok: true,
    elapsedMs,
    inputTokens: usage?.inputTokens,
    outputTokens: usage?.outputTokens,
    totalTokens: usage?.totalTokens,
    finishKind,
  })
  const selectedIds = extractSelectedIds(parsed)
  if (!selectedIds.length) {
    return { items: [], status: 'rerank_rejected' }
  }
  const byId = new Map(candidates.map(c => [c.item.itemId, c.item]))
  const matched = selectedIds.map(id => byId.get(id)).filter(Boolean)
  return { items: matched, status: matched.length ? 'selected' : 'rerank_unknown_id' }
}

function packWithinBudget(items, timing, maxChars) {
  // Prioritize macro workflows first while preserving relative relevance order within each group.
  const ordered = [
    ...items.filter(i => i.kind === 'workflow'),
    ...items.filter(i => i.kind !== 'workflow'),
  ]
  const packed = []
  const separator = '\n\n'
  let usedChars = 0
  const firstCap = Math.max(maxChars, 4800)

  for (const item of ordered) {
    const text = formatRecallHint(item, timing)
    const addedLen = (packed.length ? separator.length : 0) + text.length
    if (!packed.length) {
      if (text.length > firstCap) continue
      packed.push({ id: item.itemId, origin: originOf(item), kind: item.kind, steps: item.content, text })
      usedChars = text.length
      continue
    }
    if (usedChars + addedLen > maxChars) continue
    packed.push({ id: item.itemId, origin: originOf(item), kind: item.kind, steps: item.content, text })
    usedChars += addedLen
  }
  return {
    packed,
    text: packed.map(p => p.text).join(separator),
    totalChars: usedChars,
    budgetTrimmedCount: ordered.length - packed.length,
  }
}

/**
 * Retrieve all applicable active experiences for `pre_task` or `on_error`
 * timing without a fixed item-count cap, bounded only by context character
 * budget (`maxChars`).
 */
export async function recall(items, query, options) {
  const {
    workspaceId,
    timing = 'pre_task',
    excludeIds,
    rerank = 'auto',
    ctx,
    selection,
    sessionId,
    turn,
    step,
    diag,
    signal = new AbortController().signal,
    nowMs = Date.now(),
    candidateLimit = 20,
    maxChars = timing === 'on_error' ? 3000 : 6000,
    rerankTimeoutMs = 20000,
    rerankMaxTokens = 1024,
  } = options

  const meta = { sessionId, turn, step, workspaceId, timing }
  const origins = timing === 'on_error' ? ON_ERROR_ORIGINS : PRE_TASK_ORIGINS
  const { results } = searchItems(items, query, {
    workspaceId,
    origins,
    excludeIds,
    limit: candidateLimit,
    nowMs,
  })
  if (!results.length) {
    diag?.record('recall', {
      ...meta,
      candidateCount: 0,
      rerankMode: rerank,
      rerankUsed: false,
      outcome: 'no_candidates',
    })
    return undefined
  }

  let selected = []
  let rerankUsed = false
  let rejectOutcome = 'lexical_rejected'
  if (rerank === 'auto' && ctx?.get?.('llm') && selection) {
    rerankUsed = true
    try {
      const res = await rerankCandidates({
        ctx,
        selection,
        sessionId,
        timing,
        query,
        candidates: results,
        signal,
        timeoutMs: rerankTimeoutMs,
        maxTokens: rerankMaxTokens,
        diag,
        meta,
      })
      selected = res.items
      rejectOutcome = res.status
    } catch (error) {
      // Never block or inject unverified hints when rerank times out or errors.
      const classified = classifyError(error)
      ctx.logger?.warn?.(`pem: skipped rerank (${classified.errorClass})`)
      diag?.record('recall', {
        ...meta,
        candidateCount: results.length,
        rerankMode: rerank,
        rerankUsed: true,
        outcome: 'rerank_error',
        ...classified,
      })
      return undefined
    }
  } else {
    selected = lexicalSelectAll(results, timing)
  }

  if (!selected.length) {
    diag?.record('recall', {
      ...meta,
      candidateCount: results.length,
      selectedCount: 0,
      rerankMode: rerank,
      rerankUsed,
      outcome: rejectOutcome,
    })
    return undefined
  }

  const { packed, text, totalChars, budgetTrimmedCount } = packWithinBudget(selected, timing, maxChars)
  if (!packed.length) {
    diag?.record('recall', {
      ...meta,
      candidateCount: results.length,
      selectedCount: selected.length,
      injectedCount: 0,
      budgetTrimmedCount,
      rerankMode: rerank,
      rerankUsed,
      outcome: 'hint_too_long',
    })
    return undefined
  }

  const ids = packed.map(p => p.id)
  diag?.record('recall', {
    ...meta,
    candidateCount: results.length,
    selectedCount: selected.length,
    injectedCount: packed.length,
    budgetTrimmedCount,
    injectedChars: totalChars,
    rerankMode: rerank,
    rerankUsed,
    outcome: 'injected',
    itemId: ids[0],
    itemIds: ids,
    origin: packed[0].origin,
  })
  return {
    id: packed[0].id,
    ids,
    origin: packed[0].origin,
    steps: packed[0].steps,
    items: packed,
    text,
    totalChars,
    budgetTrimmedCount,
  }
}
