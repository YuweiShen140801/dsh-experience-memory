/**
 * PEM v0.7 — two-stage recall (BM25 coarse retrieval + lightweight semantic
 * rerank) and compact prompt rendering. Zero domain stopword lists.
 */

import { BlockAssembler, createUserMessage } from '@deepseek-ai/dsh-llm'
import { originOf } from '../lifecycle.js'
import { searchItems } from '../retrieval.js'
import { textOf } from './learn.js'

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

const rerankInstruction = `你是经验适用性筛选器。根据当前任务（或工具报错）判断候选经验中是否有明确适用、能改善操作且未命中例外条件（unless）的一项。
只输出严格 JSON：选中某条返回 {"selected":"<id>"}，均不适用或不确定返回 {"selected":null}。最多选一条，不要解释。`

/** Render a compact, low-token reference hint with explicit non-authority framing. */
export function formatRecallHint(item, timing = 'pre_task') {
  const origin = ORIGIN_LABELS[originOf(item)] ?? '历史经验'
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

function lexicalSelect(candidates, timing) {
  for (const entry of candidates) {
    const { score, matchedFields, matchedTokens } = entry
    const hasWhen = matchedFields.includes('when')
    const tokenCount = matchedTokens.length
    if (timing === 'on_error') {
      const hasCore = hasWhen || matchedFields.includes('title') || matchedFields.includes('content')
      if (hasCore && (tokenCount >= 2 || (matchedFields.length >= 2 && score >= 0.15))) {
        return entry.item
      }
    } else if (hasWhen && (tokenCount >= 2 || (matchedFields.length >= 2 && score >= 0.15))) {
      return entry.item
    }
  }
  return undefined
}

async function rerankCandidates({ ctx, selection, sessionId, timing, query, candidates, signal, timeoutMs, maxTokens }) {
  const llm = ctx.get('llm')
  if (!llm || !selection) return undefined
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
      steps: item.content.slice(0, 3),
    })),
  }
  const call = await llm.prepareCall({
    provider: selection.provider,
    model: selection.model,
    maxTokens,
  }, deadline)
  const messages = [createUserMessage({
    content: [{ type: 'text', text: JSON.stringify(payload) }],
    source: { kind: 'pem-rerank' },
  })]
  const assembler = new BlockAssembler()
  const start = Date.now()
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
  ctx.logger?.info?.(
    `pem: rerank timing=${timing} elapsedMs=${Date.now() - start} tokens=${assembler.usage?.totalTokens ?? 'unknown'}`,
  )
  if (assembler.finish.kind !== 'stop') return undefined
  const raw = textOf(assembler.blocks()).trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1')
  const parsed = JSON.parse(raw)
  if (typeof parsed?.selected !== 'string' || !parsed.selected) return undefined
  return candidates.find(c => c.item.itemId === parsed.selected)?.item
}

/**
 * Retrieve at most one applicable active experience for `pre_task` or `on_error`
 * timing. Runs BM25 coarse retrieval (Top-4), then optionally applies a fast
 * semantic rerank (`rerank: 'auto'`, default) or deterministic lexical gate
 * (`rerank: 'off'`).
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
    signal = new AbortController().signal,
    nowMs = Date.now(),
    rerankTimeoutMs = 8000,
    rerankMaxTokens = 512,
  } = options

  const origins = timing === 'on_error' ? ON_ERROR_ORIGINS : PRE_TASK_ORIGINS
  const { results } = searchItems(items, query, {
    workspaceId,
    origins,
    excludeIds,
    limit: 4,
    nowMs,
  })
  if (!results.length) return undefined

  let chosen
  if (rerank === 'auto' && ctx?.get?.('llm') && selection) {
    try {
      chosen = await rerankCandidates({
        ctx,
        selection,
        sessionId,
        timing,
        query,
        candidates: results,
        signal,
        timeoutMs: rerankTimeoutMs,
        maxTokens: rerankMaxTokens,
      })
    } catch {
      // Never block or inject unverified hints when rerank times out or errors.
      ctx.logger?.warn?.('pem: skipped rerank')
      return undefined
    }
  } else {
    chosen = lexicalSelect(results, timing)
  }

  if (!chosen) return undefined
  const text = formatRecallHint(chosen, timing)
  if (text.length > 2400) return undefined
  return {
    id: chosen.itemId,
    origin: originOf(chosen),
    steps: chosen.content,
    text,
  }
}
