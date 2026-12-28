// Offline only. Inputs are isolated pi-web records already filtered by completion time.
import {readFileSync} from 'node:fs'
import {searchItems, tokenizeQuery, tokenizeField, FIELD_WEIGHTS} from '../../plugin/retrieval.js'
import assert from 'node:assert/strict'

function idfRank(items, query) {
  const terms=tokenizeQuery(query)
  const fields=Object.keys(FIELD_WEIGHTS)
  const docs=items.map(item=>fields.map(f=>tokenizeField(item[f])))
  const weights=terms.map(t=>{
    const df=docs.filter(d=>d.some(field=>field.has(t))).length
    return 1+Math.log((items.length+1)/(df+1))
  })
  const sum=weights.reduce((a,b)=>a+b,0)
  if(!sum) return []
  return items.map((item,i)=>{
    let score=0
    fields.forEach((f,k)=>{
      const matched=terms.reduce((acc,t,j)=>acc+(docs[i][k].has(t)?weights[j]:0),0)
      score+=FIELD_WEIGHTS[f]*(matched/sum)
    })
    return {item,score}
  }).filter(r=>r.score>0).sort((a,b)=>b.score-a.score ||
    (a.item.updatedAt===b.item.updatedAt ? (a.item.itemId<b.item.itemId?-1:1)
     : (a.item.updatedAt>b.item.updatedAt?-1:1))).slice(0,3)
}

const results=JSON.parse(readFileSync(0,'utf8')).map(({items,query,top,target,start})=>{
  assert(items.every(i=>i.updatedAt<start && i.workspaceId==='transfer01' && i.state==='probation'))
  const pairs=rows=>rows.map(({item,score})=>[item.itemId,score])
  const original=pairs(searchItems(items,query,{workspaceId:'transfer01',limit:3}).results)
  assert.deepEqual(original,top)
  return {target,original,idf:pairs(idfRank(items,query))}
})
console.log(JSON.stringify(results))
