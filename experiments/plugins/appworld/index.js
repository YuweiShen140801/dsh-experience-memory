/**
 * Experiment-only DSH host plugin registering `appworld_execute`.
 *
 * Bridges Python code execution to `experiments/transfer/appworld_worker.py` via stdin/stdout
 * JSON lines (no network ports, no filesystem access to ground-truth files).
 */

import { spawn } from 'node:child_process'
import readline from 'node:readline'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'pem-exec-appworld'
export const inject = ['tools']

function createWorkerClient() {
  let child = null
  let rl = null
  let pending = null
  let queue = Promise.resolve()
  let readyPromise = null
  let stderrTail = ''

  function failPending(error) {
    if (pending) {
      const current = pending
      pending = null
      current.reject(error)
    }
  }

  function ensureStarted() {
    if (readyPromise) return readyPromise
    const pythonBin = process.env.APPWORLD_PYTHON
    const workerScript = process.env.APPWORLD_WORKER_SCRIPT
    if (!pythonBin || !workerScript) {
      return Promise.reject(
        new Error('appworld_execute is unavailable: APPWORLD_PYTHON and APPWORLD_WORKER_SCRIPT must be set'),
      )
    }
    readyPromise = new Promise((resolve, reject) => {
      child = spawn(pythonBin, ['-u', workerScript], {
        stdio: ['pipe', 'pipe', 'pipe'],
        env: process.env,
      })
      child.stderr.on('data', chunk => {
        stderrTail = (stderrTail + chunk.toString('utf8')).slice(-2000)
      })
      rl = readline.createInterface({ input: child.stdout })
      let initialized = false
      rl.on('line', line => {
        let msg
        try {
          msg = JSON.parse(line)
        } catch (err) {
          const parseErr = new Error(`Invalid JSON from appworld_worker: ${err.message}; line=${line.slice(0, 200)}`)
          if (!initialized) {
            initialized = true
            reject(parseErr)
          } else {
            failPending(parseErr)
          }
          return
        }
        if (!initialized) {
          initialized = true
          if (msg.ready) resolve()
          else reject(new Error(msg.error || `AppWorld worker failed to initialize: ${stderrTail}`))
          return
        }
        if (pending) {
          const current = pending
          pending = null
          current.resolve(msg)
        }
      })
      child.on('error', err => {
        if (!initialized) {
          initialized = true
          reject(err)
        } else {
          failPending(err)
        }
      })
      child.on('exit', (code, signal) => {
        const err = new Error(
          `AppWorld worker exited unexpectedly (code=${code}, signal=${signal}). stderr=${stderrTail}`,
        )
        if (!initialized) {
          initialized = true
          reject(err)
        } else {
          failPending(err)
        }
        child = null
        readyPromise = null
      })
    })
    return readyPromise
  }

  function send(request) {
    const run = async () => {
      await ensureStarted()
      return await new Promise((resolve, reject) => {
        pending = { resolve, reject }
        child.stdin.write(JSON.stringify(request) + '\n', 'utf8')
      })
    }
    const result = queue.then(run, run)
    queue = result.catch(() => {})
    return result
  }

  async function close() {
    if (!child) return
    const proc = child
    child = null
    readyPromise = null
    try {
      proc.stdin.write(JSON.stringify({ op: 'close' }) + '\n', 'utf8')
      proc.stdin.end()
    } catch {
      // Ignore write errors on already closing child.
    }
    await new Promise(resolve => {
      const timer = setTimeout(() => {
        try {
          proc.kill('SIGTERM')
        } catch {
          // Ignore kill errors.
        }
        resolve()
      }, 3000)
      proc.once('exit', () => {
        clearTimeout(timer)
        resolve()
      })
    })
    if (rl) {
      rl.close()
      rl = null
    }
  }

  return { send, close }
}

export async function apply(ctx) {
  const client = createWorkerClient()
  ctx.effect(() => () => client.close(), 'pem-exec-appworld.close')

  const tool = defineTool({
    name: 'appworld_execute',
    description:
      'Execute Python code in the persistent AppWorld sandbox for the current task. '
      + 'Use `apis.api_docs.show_app_descriptions()`, `apis.api_docs.show_api_descriptions(app_name=...)`, '
      + 'and `apis.api_docs.show_api_doc(app_name=..., api_name=...)` to inspect available APIs; '
      + 'call `apis.<app>.<api>(...)` to perform actions; and call `apis.supervisor.complete_task(...)` when done. '
      + 'Variables and app state persist across calls in the same task.',
    parameters: {
      code: {
        type: 'string',
        required: true,
        description: 'Python code to execute in the AppWorld IPython sandbox.',
      },
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          output: { type: 'string', required: true },
          taskCompleted: { type: 'boolean', required: true },
          interactions: { type: 'integer', required: true },
          truncated: { type: 'boolean', required: true },
        },
        additionalProperties: false,
      },
      render: (_args, value) => [{ type: 'text', text: value.output }],
    },
    async execute(args) {
      if (typeof args?.code !== 'string' || !args.code.trim()) {
        throw new Error('code must be a non-empty Python snippet')
      }
      const res = await client.send({ op: 'execute', code: args.code })
      if (!res.ok) {
        throw new Error(res.error || 'AppWorld execution failed')
      }
      return {
        output: String(res.output ?? ''),
        taskCompleted: Boolean(res.task_completed),
        interactions: Number(res.interactions ?? 0),
        truncated: Boolean(res.truncated),
      }
    },
  })

  ctx.tools.register(tool)
}
