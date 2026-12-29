import { readFileSync } from 'node:fs'
import { searchItems } from '../../plugin/retrieval.js'

const {items, query, workspaceId} = JSON.parse(readFileSync(0, 'utf8'))
// Only this isolated experiment reads unreviewed candidates.
const {results} = searchItems(items, query, {workspaceId, state: 'candidate'})
const match = results.find(r => r.matchedFields.includes('when') && r.matchedFields.length >= 2)
console.log(JSON.stringify(match ?? null))
