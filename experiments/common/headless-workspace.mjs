/**
 * Experiment-only Cordis helper plugin for `experiments/common/`.
 *
 * Registers isolated experiment directories with DSH's real `@deepseek-ai/dsh-workspace`
 * service when `PEM_EXEC_REGISTER_DIRS` (JSON array of paths) is set.
 * Never touches the official PEM plugin or `~/.dsh`.
 */

import { mkdirSync } from 'node:fs'

export const name = 'pem-exec-workspace-bootstrap'
export const inject = ['workspaceRegistry']

export async function apply(ctx) {
  const raw = process.env.PEM_EXEC_REGISTER_DIRS
  if (!raw) return
  let dirs
  try {
    dirs = JSON.parse(raw)
  } catch (error) {
    throw new Error(`PEM_EXEC_REGISTER_DIRS must be a JSON array of paths: ${error.message}`)
  }
  if (!Array.isArray(dirs)) {
    throw new Error('PEM_EXEC_REGISTER_DIRS must be a JSON array of paths')
  }
  const registry = ctx.get('workspaceRegistry')
  if (!registry) {
    throw new Error('workspaceRegistry service is unavailable in headless profile')
  }
  for (const dir of dirs) {
    if (typeof dir !== 'string' || !dir.trim()) {
      throw new Error(`Invalid workspace path in PEM_EXEC_REGISTER_DIRS: ${String(dir)}`)
    }
    mkdirSync(dir, { recursive: true })
    const existing = await registry.resolveByPath(dir)
    if (!existing) {
      await registry.create(dir)
    }
  }
}
