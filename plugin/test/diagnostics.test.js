/**
 * PEM v0.8.3 — unit tests for structured diagnostics, error classification,
 * and strict credential/PII redaction.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  classifyError,
  createDiagnostics,
  resolveDiagnosticsPath,
  sanitizeDiagnosticText,
} from '../autonomous/diagnostics.js'

test('sanitizeDiagnosticText 脱敏凭据、邮箱、手机号、身份证与用户目录', () => {
  const raw = [
    'Authorization: Bearer secret-jwt-token-12345',
    'api_key=sk-1234567890abcdef',
    'password: mySecretValue',
    '密码：abc12345',
    'contact alice@example.com or 13812345678',
    'id 11010119900101001X',
    'file /Users/alice/docs/secret.txt',
  ].join('\n')
  const clean = sanitizeDiagnosticText(raw, 400)
  for (const forbidden of [
    'secret-jwt-token-12345',
    'sk-1234567890abcdef',
    'mySecretValue',
    'abc12345',
    'alice@example.com',
    '13812345678',
    '11010119900101001X',
    '/Users/alice',
  ]) {
    assert.ok(!clean.includes(forbidden), `leaked: ${forbidden} in ${clean}`)
  }
  assert.match(clean, /<redacted>/)
  assert.match(clean, /<redacted_email>/)
  assert.match(clean, /<redacted_phone>/)
  assert.match(clean, /<redacted_id>/)
  assert.match(clean, /\/Users\/<user>/)
})

test('classifyError 准确归类存储损坏、安全护栏、内容过滤、超时与解析错误', () => {
  const malformed = Object.assign(new Error("unit 'pem': file is not valid JSON"), {
    name: 'StorageError',
    code: 'malformed-medium',
  })
  assert.equal(classifyError(malformed).errorClass, 'storage_malformed')

  const guardrail = Object.assign(
    new Error('400: {"type":"guardrail_violation","message":"请求已被安全护栏拦截"}'),
    { status: 400, code: 'INVALID_REQUEST' },
  )
  assert.equal(classifyError(guardrail).errorClass, 'http_400_guardrail')
  assert.equal(classifyError(guardrail).errorStatus, 400)

  const filter = Object.assign(new Error('Provider finish_reason: content_filter'), { code: 'PI_AI_ERROR' })
  assert.equal(classifyError(filter).errorClass, 'content_filter')

  const timeout = Object.assign(new Error('The operation timed out'), { name: 'TimeoutError' })
  assert.equal(classifyError(timeout).errorClass, 'timeout')

  assert.equal(classifyError(new SyntaxError('Unexpected token')).errorClass, 'json_parse')
  assert.equal(classifyError(Object.assign(new Error('rate limit'), { status: 429 })).errorClass, 'http_429')
  assert.equal(classifyError(Object.assign(new Error('server error'), { status: 502 })).errorClass, 'http_5xx')
})

test('createDiagnostics 顺序写入 JSONL 且支持显式关闭', async () => {
  assert.equal(resolveDiagnosticsPath({ diagnosticsLogPath: false }), null)
  const dir = await mkdtemp(join(tmpdir(), 'pem-diag-'))
  const logPath = join(dir, 'nested', 'pem-diagnostics.jsonl')
  try {
    const diag = createDiagnostics({ diagnosticsLogPath: logPath }, { version: '0.8.3' })
    assert.equal(diag.enabled, true)
    diag.record('startup', { storageReady: true, autonomyInstalled: true, ignored: undefined })
    diag.record('extract_skip', { sessionId: 's1', turn: 1, reason: 'single_lookup' })
    await diag.flush()

    const lines = (await readFile(logPath, 'utf8')).trim().split('\n').map(l => JSON.parse(l))
    assert.equal(lines.length, 2)
    assert.equal(lines[0].event, 'startup')
    assert.equal(lines[0].version, '0.8.3')
    assert.equal('ignored' in lines[0], false)
    assert.equal(lines[1].event, 'extract_skip')
    assert.equal(lines[1].reason, 'single_lookup')
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
