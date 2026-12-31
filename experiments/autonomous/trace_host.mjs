// Offline event adapter. Import the shipped listener registration only, never call
// extraction / retrieval functions directly. No network, disk-backed store or real model.
import { createInterface } from 'node:readline'
import assert from 'node:assert/strict'
import { installAutonomy } from '../../plugin/autonomous/index.js'

import { drive } from './trace_events.mjs'
async function play(path, turns, mode, scope) {
  let metric, phase
  const session={id:scope,header:{cwd:'/isolated'}}
  const agent={session}, hooks={}
  const llm={async prepareCall() {
    return {config:{}, async *stream({purpose,messages,system}) {
      assert.equal(purpose,'pem-extraction')
      const input=messages[0].content[0].text
      const packet=JSON.parse(input)
      assert.equal(packet.existing.length,0)
      metric.requests++
      metric.route=packet.route
      metric.truncated=packet.evidence.filter(e=>e.truncated).length
      metric.sources=packet.evidence.filter(e=>e.tool).length
      metric.omitted=packet.omitted
      metric.inputChars=Array.from(system).length+Array.from(input).length
      metric.inputBytes=Buffer.byteLength(system)+Buffer.byteLength(input)
      // Count requests only. A fixed skip prevents fabricated memories and leakage.
      yield {type:'block-start',blockType:'text',index:0}
      yield {type:'block-end',index:0,block:{type:'text',text:'{"action":"skip","reason":"offline"}'}}
      yield {type:'finish',reason:{kind:'stop'}}
    }}
  }}
  const services={workspaceRegistry:{resolveByPath:async()=>({id:scope})},llm}
  const store={items:{entries(){
    if(phase==='entry') metric.pre++
    if(phase==='step') metric.errorSearch++
    return []
  }}}
  const ctx={on:(k,f)=>{hooks[k]=f}, get:k=>services[k],logger:{
    info:x=>{if(x.startsWith('pem: skip=')) metric.route=x.split('=')[1]},
    warn:x=>{metric.warning=x}
  }}
  const close=installAutonomy(ctx,store,mode==='off'?{autoExtract:false,autoRecall:false,errorRecall:false}:{conserve:mode==='default'})
  const out=[]
  for (let i=0;i<path.length;i++){
    const turn=i+1,t=turns[path[i]]
    if(!t.query) continue // invalid/interrupted turns leave a gap in the original sequence
    metric={requests:0,pre:0,errorSearch:0,route:'no_listener'}
    await drive(hooks, agent, turn, t, value => { phase=value })
    if(metric.warning==='pem: skipped trace' && t.events.filter(e=>e.kind==='call').length>64){metric.route='trace_overflow';delete metric.warning}
    assert.ok(!metric.warning && metric.requests<=1 && metric.pre<=1)
    if(mode==='off') assert.equal(metric.requests+metric.pre+metric.errorSearch,0)
    out.push([path[i],metric])
  }
  await close()
  return out
}
for await (const line of createInterface({input:process.stdin,crlfDelay:Infinity})) {
  const {paths,turns,scope}=JSON.parse(line)
  const records={}
  for(const mode of ['off','default','broad']) {
    for(const path of paths) {
      for(const [id,row] of await play(path,turns,mode,scope)){
        records[id]??={}
        if(records[id][mode]) assert.deepEqual(row,records[id][mode])
        records[id][mode]=row
      }
    }
  }
  process.stdout.write(JSON.stringify(records)+'\n')
}
