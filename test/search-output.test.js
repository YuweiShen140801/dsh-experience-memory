/**
 * PEM — regression tests for the `experience_search` tool's declared output
 * schema. These validate the actual projected result against the same schema
 * object the tool registers (not a reimplementation of the retrieval logic),
 * so a schema/result mismatch — such as pinning `state` to the wrong value —
 * fails here.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { searchItems } from '../retrieval.js'
import { SEARCH_DEFAULT_STATE } from '../lifecycle.js'
import { projectResult, SEARCH_RESULT_SCHEMA } from '../search-result.js'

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
    state: 'probation',
    createdAt: '2026-01-01T00:00:00.000Z',
    updatedAt: '2026-01-01T00:00:00.000Z',
    createdBy: 'manual',
    workspaceId: 'ws-1',
    reviewHistory: [],
    ...overrides,
  }
}

/**
 * Minimal validator for the value-schema DSL subset used by the search output
 * schema (object/array/scalars + const/enum/additionalProperties). It is the
 * same contract `defineTool` enforces at runtime, without importing dsh-tools.
 */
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
    case 'boolean':
      if (typeof value !== 'boolean') errors.push(`${path}: expected boolean, got ${typeof value}`)
      return errors
    default:
      return errors
  }
}

test('search result schema pins state to SEARCH_DEFAULT_STATE (probation)', () => {
  const state = SEARCH_RESULT_SCHEMA.properties.results.items.properties.state
  assert.equal(state.type, 'string')
  assert.equal(state.const, SEARCH_DEFAULT_STATE)
  assert.equal(state.const, 'probation')
})

test('experience_search 非空返回结果符合声明的 output.schema', () => {
  const items = [
    makeItem({ itemId: 'a', title: '禅道接口分页查询', when: '调用禅道位置分页接口时' }),
    makeItem({ itemId: 'b', title: '无关内容', when: '其他场景' }),
  ]
  const { total, results } = searchItems(items, '禅道接口分页查询', {
    workspaceId: 'ws-1',
    state: SEARCH_DEFAULT_STATE,
  })
  assert.ok(results.length > 0, 'expected a non-empty search result')

  const value = { count: total, results: results.map(projectResult) }
  const errors = validateValueSchema(SEARCH_RESULT_SCHEMA, value)
  assert.deepEqual(errors, [])
})
