/**
 * PEM v0.7 — regression tests for `experience_search` output schema contract.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { searchItems } from '../retrieval.js'
import { EXPERIENCE_ORIGINS, EXPERIENCE_STATES, TRUST_LEVELS } from '../lifecycle.js'
import { projectResult, SEARCH_RESULT_SCHEMA } from '../search-result.js'

const NOW = Date.parse('2026-06-01T00:00:00.000Z')

function makeItem(overrides = {}) {
  return {
    itemId: 'item-1',
    version: 1,
    kind: 'workflow',
    title: '禅道接口分页查询',
    when: '调用位置分页接口时',
    preconditions: [],
    unless: [],
    content: ['从 start=1 开始请求'],
    expectedEffect: '完整获取全部记录',
    checks: [],
    state: 'candidate',
    trustLevel: 'active',
    origin: 'tool_method',
    createdAt: '2026-05-25T00:00:00.000Z',
    updatedAt: '2026-05-25T00:00:00.000Z',
    createdBy: 'automatic',
    workspaceId: 'ws-1',
    reviewHistory: [],
    ...overrides,
  }
}

function validateValueSchema(schema, value, path = '$') {
  const errors = []
  if (Object.hasOwn(schema, 'const') && value !== schema.const) {
    errors.push(`${path}: expected const ${JSON.stringify(schema.const)}, got ${JSON.stringify(value)}`)
  }
  if (Object.hasOwn(schema, 'enum') && !schema.enum.includes(value)) {
    errors.push(`${path}: ${JSON.stringify(value)} not in enum [${schema.enum.join(', ')}]`)
  }
  switch (schema.type) {
    case 'object': {
      if (typeof value !== 'object' || value === null || Array.isArray(value)) {
        errors.push(`${path}: expected object, got ${JSON.stringify(value)}`)
        return errors
      }
      if (schema.additionalProperties === false) {
        const allowed = new Set(Object.keys(schema.properties ?? {}))
        for (const key of Object.keys(value)) {
          if (!allowed.has(key)) errors.push(`${path}.${key}: unexpected property`)
        }
      }
      for (const [key, subSchema] of Object.entries(schema.properties ?? {})) {
        if (Object.hasOwn(value, key)) {
          errors.push(...validateValueSchema(subSchema, value[key], `${path}.${key}`))
        }
      }
      return errors
    }
    case 'array': {
      if (!Array.isArray(value)) {
        errors.push(`${path}: expected array, got ${JSON.stringify(value)}`)
        return errors
      }
      if (schema.items) {
        for (let i = 0; i < value.length; i++) {
          errors.push(...validateValueSchema(schema.items, value[i], `${path}[${i}]`))
        }
      }
      return errors
    }
    case 'string':
      if (typeof value !== 'string') errors.push(`${path}: expected string, got ${typeof value}`)
      return errors
    case 'integer':
      if (!Number.isInteger(value)) errors.push(`${path}: expected integer, got ${JSON.stringify(value)}`)
      return errors
    case 'number':
      if (typeof value !== 'number' || !Number.isFinite(value)) errors.push(`${path}: expected number, got ${JSON.stringify(value)}`)
      return errors
    default:
      return errors
  }
}

test('search result schema allows v0.7 states, trustLevel, and origin', () => {
  const props = SEARCH_RESULT_SCHEMA.properties.results.items.properties
  assert.deepEqual(props.state.enum, EXPERIENCE_STATES)
  assert.deepEqual(props.trustLevel.enum, TRUST_LEVELS)
  assert.deepEqual(props.origin.enum, EXPERIENCE_ORIGINS)
})

test('experience_search 返回结果（含 active candidate 与 legacy probation）均符合 output.schema', () => {
  const items = [
    makeItem({ itemId: 'a', state: 'candidate', trustLevel: 'active', origin: 'tool_method' }),
    makeItem({ itemId: 'b', state: 'probation', trustLevel: undefined, origin: undefined }),
  ]
  const { total, results } = searchItems(items, '禅道接口分页查询', { workspaceId: 'ws-1', nowMs: NOW })
  assert.equal(total, 2)
  const value = { count: total, results: results.map(projectResult) }
  assert.deepEqual(validateValueSchema(SEARCH_RESULT_SCHEMA, value), [])
})
