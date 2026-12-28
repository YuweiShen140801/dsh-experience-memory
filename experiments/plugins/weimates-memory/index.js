import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createHash } from 'node:crypto'

export const name = 'pem-weimates-memory'
export const inject = ['systemPrompt']

export function apply(ctx) {
  const expected = process.env.PEM_W_SHA256
  if (!expected) return // workspace bootstrap has no task
  const text = readFileSync(join(process.env.DSH_HOME, 'w-context.txt'), 'utf8')
  if (!text.trim() || createHash('sha256').update(text).digest('hex') !== expected) {
    throw new Error('Missing or changed W snapshot')
  }
  ctx.systemPrompt.section({
    name: 'weimates-frozen-memory',
    order: ctx.systemPrompt.getSectionOrder('HARNESS_SOURCE'),
    interpolate: false,
    text: () => text,
  })
}
