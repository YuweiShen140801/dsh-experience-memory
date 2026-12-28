// Only the input fields change. Keep production tokenization, eligibility and tie order.
import {readFileSync} from 'node:fs'
import assert from 'node:assert/strict'
import {FIELD_WEIGHTS, SEARCH_FIELDS, searchItems} from '../../plugin/retrieval.js'

const {records, cases} = JSON.parse(readFileSync(0,'utf8'))
const groups = {original: SEARCH_FIELDS}
for (const f of SEARCH_FIELDS) {
  groups['only_'+f] = [f]
  groups['drop_'+f] = SEARCH_FIELDS.filter(x=>x!==f)
}
const output = cases.map(({target, start, query, ids, original})=>{
  const items = ids.map(id=>records[id])
  assert(items.every(i=>i.updatedAt<start && i.workspaceId==='transfer01' && i.state==='probation'))
  const ranks = {}
  for (const [mode, fields] of Object.entries(groups)) {
    const masked = items.map(item=>{
      const copy = {...item}
      for (const f of SEARCH_FIELDS) if (!fields.includes(f)) delete copy[f]
      return copy
    })
    const mass = mode==='original' ? 1 : fields.reduce((s,f)=>s+FIELD_WEIGHTS[f],0)
    const {results} = searchItems(masked,query,{workspaceId:'transfer01'})
    ranks[mode] = results.map(({item,score})=>[item.itemId,score/mass])
  }
  assert.deepEqual(ranks.original.slice(0,3),original)
  return {target,ranks}
})
console.log(JSON.stringify({weights:FIELD_WEIGHTS, output}))
