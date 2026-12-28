// Test-only resolver for the DSH Desktop build on macOS. Use ELECTRON_RUN_AS_NODE.
// Limit resolution to the plugin's declared peers. Do not install or patch Desktop.
import { registerHooks } from 'node:module'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { readFileSync } from 'node:fs'

const manifest = new URL('../../plugin/package.json', import.meta.url)
const peers = JSON.parse(readFileSync(manifest, 'utf8')).peerDependencies
const dsh = pathToFileURL(join(dirname(process.execPath), '../Resources/app.asar/dsh/package.json'))
registerHooks({
  resolve(name, context, next) {
    if (Object.hasOwn(peers, name)) return next(name, { ...context, parentURL: dsh.href })
    return next(name, context)
  },
})
