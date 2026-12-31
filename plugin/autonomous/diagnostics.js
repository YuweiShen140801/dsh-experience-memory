/**
 * PEM — structured, persistent, privacy-safe diagnostics (JSONL).
 *
 * Pure Node.js module with zero DSH imports. Records lifecycle, startup,
 * extraction, recall, LLM call metrics, and classified errors without ever
 * logging credentials, PII, or raw business payloads.
 */

import { appendFile, mkdir } from 'node:fs/promises'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'

const REDACT_PATTERNS = [
  [/-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)/gi, '<redacted_private_key>'],
  [/\bBearer\s+[^\s"',;}\]]+/gi, 'Bearer <redacted>'],
  [/\b(?:sk-|ghp_|github_pat_)[\w-]{6,}/g, '<redacted_key>'],
  [/(\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["']?\s*[:=]\s*["']?)([^\s"',;}\]]+)/gi, '$1<redacted>'],
  [/((?:密码|密钥|令牌)\s*[:：=是]\s*)([^\s"',;}\]]+)/g, '$1<redacted>'],
  [/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi, '<redacted_email>'],
  [/(?<!\d)1[3-9]\d{9}(?!\d)/g, '<redacted_phone>'],
  [/(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dX](?!\d)/gi, '<redacted_id>'],
  [/\/(Users|home)\/[^/\s"']+/g, '/$1/<user>'],
]

export function sanitizeDiagnosticText(value, maxLen = 220) {
  if (value === undefined || value === null) return ''
  let text = String(value)
  for (const [pattern, replacement] of REDACT_PATTERNS) {
    text = text.replace(pattern, replacement)
  }
  text = text.replace(/\s+/g, ' ').trim()
  return text.length > maxLen ? `${text.slice(0, maxLen - 1)}…` : text
}

export function classifyError(error) {
  if (!error) return { errorClass: 'unknown', errorDetail: '' }
  const code = typeof error.code === 'string' ? error.code : undefined
  const status = Number.isInteger(error.status) ? error.status : undefined
  const name = typeof error.name === 'string' ? error.name : undefined
  const rawMessage = typeof error === 'string'
    ? error
    : (error.message || (error.cause && error.cause.message) || String(error))
  const lower = `${code ?? ''} ${name ?? ''} ${rawMessage}`.toLowerCase()

  let errorClass = 'unknown'
  if (code === 'malformed-medium' || code === 'version-mismatch') {
    errorClass = 'storage_malformed'
  } else if (name === 'StorageError' || name === 'DomainError') {
    errorClass = 'storage_error'
  } else if (name === 'TimeoutError' || code === 'TIMEOUT' || lower.includes('timed out') || lower.includes('idle_timeout')) {
    errorClass = 'timeout'
  } else if (name === 'AbortError' || code === 'ABORTED' || lower.includes('aborted')) {
    errorClass = 'aborted'
  } else if (lower.includes('guardrail_violation') || rawMessage.includes('安全护栏')) {
    errorClass = 'http_400_guardrail'
  } else if (lower.includes('content_filter')) {
    errorClass = 'content_filter'
  } else if (code === 'INVALID_TOOL_ARGUMENTS') {
    errorClass = 'invalid_tool_arguments'
  } else if (status === 400) {
    errorClass = 'http_400'
  } else if (status === 401 || status === 403 || code === 'MISSING_CREDENTIAL' || code === 'INVALID_CREDENTIAL') {
    errorClass = 'http_401_403'
  } else if (status === 429 || code === 'RATE_LIMIT') {
    errorClass = 'http_429'
  } else if (status !== undefined && status >= 500) {
    errorClass = 'http_5xx'
  } else if (name === 'SyntaxError' || lower.includes('json')) {
    errorClass = 'json_parse'
  } else if (
    code === 'TRANSPORT'
    || code === 'ECONNREFUSED'
    || code === 'ECONNRESET'
    || code === 'ENOTFOUND'
    || code === 'ETIMEDOUT'
    || lower.includes('fetch failed')
    || lower.includes('network')
  ) {
    errorClass = 'network'
  }

  return {
    errorClass,
    ...(code ? { errorCode: code } : {}),
    ...(status !== undefined ? { errorStatus: status } : {}),
    errorDetail: sanitizeDiagnosticText(rawMessage),
  }
}

export function resolveDiagnosticsPath(config = {}) {
  if (config.diagnostics === false || config.diagnosticsLogPath === false || config.diagnosticsLogPath === '') {
    return null
  }
  if (typeof config.diagnosticsLogPath === 'string' && config.diagnosticsLogPath.trim()) {
    return config.diagnosticsLogPath.trim()
  }
  const envPath = process.env.PEM_DIAGNOSTICS_LOG
  if (typeof envPath === 'string') {
    const trimmed = envPath.trim()
    if (!trimmed || ['off', '0', 'false', 'none'].includes(trimmed.toLowerCase())) return null
    return trimmed
  }
  const dshHome = process.env.DSH_HOME && process.env.DSH_HOME.trim()
    ? process.env.DSH_HOME.trim()
    : join(homedir(), '.dsh')
  return join(dshHome, 'logs', 'pem-diagnostics.jsonl')
}

function cleanEntry(fields) {
  const out = {}
  for (const [k, v] of Object.entries(fields)) {
    if (v !== undefined) out[k] = v
  }
  return out
}

export function createDiagnostics(config = {}, { version = '0.8.3' } = {}) {
  const logPath = resolveDiagnosticsPath(config)
  if (!logPath) {
    return {
      path: null,
      enabled: false,
      record() {},
      async flush() {},
    }
  }

  let dirReady = false
  let chain = Promise.resolve()

  function record(event, fields = {}) {
    const entry = cleanEntry({
      ts: new Date().toISOString(),
      version,
      event,
      ...fields,
    })
    const line = `${JSON.stringify(entry)}\n`
    chain = chain.then(async () => {
      if (!dirReady) {
        await mkdir(dirname(logPath), { recursive: true })
        dirReady = true
      }
      await appendFile(logPath, line, 'utf8')
    }).catch(() => {
      // Never allow diagnostic I/O failures to disrupt the host or agent.
    })
  }

  return {
    path: logPath,
    enabled: true,
    record,
    flush() {
      return chain
    },
  }
}
