// Independent DSH tool for the local evaluation sandbox. Never run model-provided code.
import { defineTool } from '@deepseek-ai/dsh-tools'

export const worldTool = defineTool({
  name: 'appworld',
  description: 'Act in the current simulated AppWorld. Call one public app.api per invocation. Discover apps with api_docs.show_app_descriptions, endpoints with api_docs.show_api_descriptions (app_name), parameters with api_docs.show_api_doc (app_name, api_name). Supervisor profile and account details are available via supervisor APIs. Account passwords and access tokens are returned as account_ref and session_ref. Supply those values to the normal password and access_token parameters. Values starting with ref: are local session references: reuse them verbatim in the requested fields, never reveal them in the final answer. Complete the task using supervisor.complete_task, with answer if requested.',
  parameters: {
    action: { type: 'string', required: true, description: 'app_name.api_name' },
    arguments_json: { type: 'string', required: true, description: 'JSON object of named API arguments, or {}' },
  },
  output: {
    schema: { type: 'object', properties: { text: { type: 'string', required: true } }, additionalProperties: false },
    render: (_args, result) => [{ type: 'text', text: result.text }],
  },
  async execute(args) {
    const res = await fetch(process.env.PEM_WORLD_URL, {
      method: 'POST', body: JSON.stringify(args), signal: AbortSignal.timeout(30000),
    })
    if (!res.ok) throw new Error('AppWorld unavailable: ' + res.status)
    const result = await res.json()
    if (!result.ok) throw new Error(result.text)
    return { text: result.text }
  },
})
