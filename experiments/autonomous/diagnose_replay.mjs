/**
 * Offline diagnostic replay bridge over the FROZEN v0.7.0 plugin modules.
 * Zero external model calls; zero mutations to frozen or live directories.
 *
 * Reads JSON-line commands from stdin and writes JSON-line responses to stdout:
 * - { cmd: 'diagnose_validation', packet, rawContent, existingIds, priorStore, workspaceId, nowMs }
 * - { cmd: 'replay_recall', items, query, workspaceId, timing, excludeIds, nowMs, limit }
 * - { cmd: 'tokenize', text }
 */

import { createInterface } from 'node:readline'
import { validateExtraction } from './runs/baseline-v070-20261229T111329779879Z/frozen/plugin/autonomous/policy.js'
import { searchItems, tokenizeQuery } from './runs/baseline-v070-20261229T111329779879Z/frozen/plugin/retrieval.js'
import { effectiveTrustLevel, originOf } from './runs/baseline-v070-20261229T111329779879Z/frozen/plugin/lifecycle.js'

const SENSITIVE_FULL = /(?:\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]|(?:密码|密钥|令牌)\s*[:：=是]|\bBearer\s+|\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|-----BEGIN .*PRIVATE KEY|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b1[3-9]\d{9}\b)/i

const SENSITIVE_PARTS = [
  ['keyword_kv', /\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]/i],
  ['cn_secret_kv', /(?:密码|密钥|令牌)\s*[:：=是]/],
  ['bearer', /\bBearer\s+/i],
  ['api_key_prefix', /\b(?:sk-|ghp_|github_pat_)[\w-]{10,}/],
  ['private_key', /-----BEGIN .*PRIVATE KEY/i],
  ['email', /[\w.+-]+@[\w.-]+\.[a-z]{2,}/i],
  ['cn_phone', /\b1[3-9]\d{9}\b/],
]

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

const nonempty = s => typeof s === 'string' && s.trim().length > 0

function normalizeList(value) {
  if (Array.isArray(value)) {
    const items = value.filter(nonempty).map(s => s.trim())
    return items.length === value.length ? items : null
  }
  if (nonempty(value)) return [value.trim()]
  return null
}

function matchSensitiveParts(text) {
  const hits = []
  for (const [name, re] of SENSITIVE_PARTS) {
    const m = text.match(re)
    if (m) hits.push({ pattern: name, match: m[0].slice(0, 60) })
  }
  return hits
}

function formatRecallHint(item, timing = 'pre_task') {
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

function lexicalSelectDetailed(candidates, timing) {
  for (let i = 0; i < candidates.length; i++) {
    const entry = candidates[i]
    const { score, matchedFields, matchedTokens } = entry
    const hasWhen = matchedFields.includes('when')
    const tokenCount = matchedTokens.length
    if (timing === 'on_error') {
      const hasCore = hasWhen || matchedFields.includes('title') || matchedFields.includes('content')
      if (hasCore && (tokenCount >= 2 || (matchedFields.length >= 2 && score >= 0.15))) {
        return { item: entry.item, rank: i + 1, score, matchedFields, matchedTokens }
      }
    } else if (hasWhen && (tokenCount >= 2 || (matchedFields.length >= 2 && score >= 0.15))) {
      return { item: entry.item, rank: i + 1, score, matchedFields, matchedTokens }
    }
  }
  return null
}

function diagnoseValidation({ packet, rawContent, existingIds, priorStore = [], workspaceId, nowMs }) {
  const existingSet = new Set(existingIds || [])
  const raw = String(rawContent ?? '').trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1')
  let parsed
  try {
    parsed = JSON.parse(raw)
  } catch (err) {
    return {
      parsedOk: false,
      frozenValid: false,
      stage: 'json_parse',
      reason: 'json_parse_error',
      detail: String(err.message),
    }
  }

  // Exact frozen call
  const frozenMutation = validateExtraction(packet, parsed, existingSet)

  // Step-by-step mirror to identify exact rejection reason
  const reasons = []
  let details = {}
  if (!packet?.evidence || !parsed || typeof parsed !== 'object') {
    reasons.push('not_object_or_no_evidence')
  } else {
    const { action } = parsed
    if (action === 'skip') {
      reasons.push('action_skip')
    } else if (!['add', 'merge', 'supersede'].includes(action)) {
      reasons.push('invalid_action')
    } else {
      if (action === 'merge' || action === 'supersede') {
        if (!nonempty(parsed.targetId)) {
          reasons.push('missing_targetId')
        } else if (!existingSet.has(parsed.targetId)) {
          reasons.push('targetId_not_in_existing')
          details.targetId = parsed.targetId
          details.existingIds = [...existingSet]
        }
      }
      const { kind, title, refs, when, unless, steps, checks, basis } = parsed
      if (!['method', 'pitfall', 'feedback', 'hypothesis'].includes(kind)) {
        reasons.push('invalid_kind')
        details.kind = kind
      }
      const missingText = []
      if (!nonempty(title)) missingText.push('title')
      if (!nonempty(when)) missingText.push('when')
      if (!nonempty(basis)) missingText.push('basis')
      if (missingText.length) {
        reasons.push('missing_required_text')
        details.missingText = missingText
      }
      const jsonLen = JSON.stringify(parsed).length
      details.parsedJsonLength = jsonLen
      if (jsonLen > 2400) {
        reasons.push('parsed_over_2400_chars')
      }
      const normSteps = normalizeList(steps)
      const normChecks = normalizeList(checks)
      const normUnless = unless === undefined || (Array.isArray(unless) && unless.length === 0)
        ? []
        : normalizeList(unless)
      if (!normSteps?.length) reasons.push('invalid_or_empty_steps')
      if (!normChecks?.length) reasons.push('invalid_or_empty_checks')
      if (normUnless === null) reasons.push('invalid_unless_entries')

      if (!Array.isArray(refs) || !refs.length) {
        reasons.push('missing_or_empty_refs')
      } else if (new Set(refs).size !== refs.length) {
        reasons.push('duplicate_refs')
        details.refs = refs
      } else {
        const evidenceMap = new Map(packet.evidence.map(e => [e.id, e]))
        const missingRefs = refs.filter(id => !evidenceMap.has(id))
        if (missingRefs.length) {
          reasons.push('unknown_ref_id')
          details.missingRefs = missingRefs
          details.availableRefs = packet.evidence.map(e => e.id)
        } else {
          const rows = refs.map(id => evidenceMap.get(id))
          const fullSuccess = rows.some(r => r.ok === true && !r.truncated)
          const anySuccess = rows.some(r => r.ok === true)
          const fullFailure = rows.some(r => r.ok === false && !r.truncated)
          const anyFailure = rows.some(r => r.ok === false)
          details.refSummary = rows.map(r => ({
            id: r.id,
            tool: r.tool || null,
            ok: r.ok ?? null,
            truncated: r.truncated ?? null,
          }))
          if (kind === 'method' && !anySuccess) {
            reasons.push('method_no_success_tool_ref')
          } else if (kind === 'pitfall' && !anyFailure) {
            reasons.push('pitfall_no_failure_tool_ref')
          } else if (kind === 'feedback') {
            const hasU1 = refs.includes('u1')
            const hasP1 = refs.includes('p1')
            const isFollowup = packet.route === 'followup'
            if (!(hasU1 && (hasP1 || isFollowup))) {
              if (!hasU1) reasons.push('feedback_missing_u1')
              if (!hasP1 && !isFollowup) reasons.push('feedback_missing_p1_in_non_followup_route')
              details.packetRoute = packet.route
              details.hasP1InPacket = evidenceMap.has('p1')
            }
          }
        }
      }
    }
  }

  let stage = 'passed_all'
  let primaryReason = 'accepted'
  let sensitiveHits = []
  let duplicateMatchId = null

  if (!frozenMutation) {
    stage = 'validateExtraction'
    primaryReason = reasons[0] || 'unknown_validation_failure'
  } else {
    const recordJson = JSON.stringify(frozenMutation.record)
    if (SENSITIVE_FULL.test(recordJson)) {
      stage = 'learn_sensitive_filter'
      primaryReason = 'record_sensitive_regex'
      sensitiveHits = matchSensitiveParts(recordJson)
    } else if (frozenMutation.action !== 'merge') {
      const dup = priorStore.find(
        item =>
          item.workspaceId === workspaceId
          && effectiveTrustLevel(item, nowMs) !== 'disabled'
          && item.when === frozenMutation.record.when
          && JSON.stringify(item.content) === JSON.stringify(frozenMutation.record.content),
      )
      if (dup) {
        stage = 'applyMutation_duplicate_guard'
        primaryReason = 'exact_duplicate'
        duplicateMatchId = dup.itemId
      }
    }
  }

  return {
    parsedOk: true,
    frozenValid: Boolean(frozenMutation),
    action: parsed?.action ?? null,
    kind: parsed?.kind ?? null,
    trustLevel: frozenMutation?.trustLevel ?? null,
    origin: frozenMutation?.origin ?? null,
    stage,
    primaryReason,
    allReasons: reasons,
    sensitiveHits,
    duplicateMatchId,
    details,
    parsed,
  }
}

function replayRecall({ items, query, workspaceId, timing = 'pre_task', excludeIds, nowMs, limit = 4 }) {
  const origins = timing === 'on_error' ? ON_ERROR_ORIGINS : PRE_TASK_ORIGINS
  const queryTokens = tokenizeQuery(query)
  const { total, results } = searchItems(items, query, {
    workspaceId,
    origins,
    excludeIds,
    limit,
    nowMs,
  })
  const lexical = lexicalSelectDetailed(results, timing)
  let lexicalTooLong = false
  let hintLen = null
  if (lexical) {
    const hint = formatRecallHint(lexical.item, timing)
    hintLen = hint.length
    if (hintLen > 2400) lexicalTooLong = true
  }
  return {
    queryTokenCount: queryTokens.length,
    queryTokens: queryTokens.slice(0, 40),
    bm25Total: total,
    candidates: results.map((r, idx) => ({
      rank: idx + 1,
      itemId: r.item.itemId,
      title: r.item.title,
      kind: r.item.kind,
      origin: originOf(r.item),
      trustLevel: effectiveTrustLevel(r.item, nowMs),
      score: Number(r.score.toFixed(6)),
      matchedFields: r.matchedFields,
      matchedTokens: r.matchedTokens,
    })),
    lexicalSelected: lexical && !lexicalTooLong
      ? {
          itemId: lexical.item.itemId,
          rank: lexical.rank,
          score: Number(lexical.score.toFixed(6)),
          matchedFields: lexical.matchedFields,
          matchedTokens: lexical.matchedTokens,
          hintLen,
        }
      : null,
    lexicalTooLong,
  }
}

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity })
for await (const line of rl) {
  if (!line.trim()) continue
  const req = JSON.parse(line)
  let out
  if (req.cmd === 'diagnose_validation') {
    out = diagnoseValidation(req)
  } else if (req.cmd === 'replay_recall') {
    out = replayRecall(req)
  } else if (req.cmd === 'tokenize') {
    out = { tokens: tokenizeQuery(req.text) }
  } else {
    out = { error: 'unknown_cmd' }
  }
  process.stdout.write(JSON.stringify(out) + '\n')
}
