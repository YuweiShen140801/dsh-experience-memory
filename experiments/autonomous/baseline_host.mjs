// Same plugin listeners as P0/P1. Only the LLM transport and storage are local adapters.
import assert from 'node:assert/strict'
import { createInterface } from 'node:readline'
import { drive } from './trace_events.mjs'
import { installAutonomy } from './frozen/plugin/autonomous/index.js'

const lines=createInterface({input:process.stdin, crlfDelay:Infinity})[Symbol.asyncIterator]()
const send=x=>process.stdout.write(JSON.stringify(x)+'\n')
async function receive(){
  const {value,done}=await lines.next()
  if(done) throw Error('driver closed')
  return JSON.parse(value)
}
const registry={resolveByPath:async id=>({id})}
async function replay({scope,path,turns,expected}){
  const hooks={}, agent={session:{id:scope,header:{cwd:scope}}}
  let node, response, request, warning, data=new Map()
  const items={
    entries:()=>data.entries(), get:id=>data.get(id),
    put:async(id,v)=>data.set(id,v), update:async(id,fn)=>data.set(id,fn(data.get(id)))
  }
  const llm={async prepareCall({maxTokens}){
    return {config:{},async *stream({messages,system,purpose}){
      const packet=JSON.parse(messages[0].content[0].text)
      const base=JSON.stringify({...packet,existing:[]})
      if (purpose!=='pem-extraction' || request || !expected[node]?.requests ||
          packet.route!==expected[node].route ||
          [...system].length+[...base].length!==expected[node].inputChars) {
        throw Error('frozen admission drift')
      }
      request={node,system,packet,maxTokens}
      send(request)
      response=await receive()
      yield {type:'block-start',blockType:'text',index:0}
      yield {type:'block-end',index:0,block:{type:'text',text:response.content}}
      yield {type:'finish',reason:{kind:'stop'}}
    }}
  }}
  const ctx={on:(k,f)=>{hooks[k]=f},get:k=>({workspaceRegistry:registry,llm})[k],
    logger:{info(){},warn:x=>{warning=x}}}
  const close=installAutonomy(ctx,{items},{autoRecall:false,errorRecall:false})
  for (let i=0;i<path.length;i++){
    node=path[i]
    if(!turns[node].query) continue
    request=response=warning=undefined
    const before=data.size
    const versions=new Map([...data].map(([id,item])=>[id,item.version]))
    await drive(hooks,agent,i+1,turns[node])
    // publish is a tracked asynchronous write, and this store is in-memory.
    await new Promise(resolve=>setImmediate(resolve))
    assert.equal(Number(!!response),expected[node].requests,'trigger drift')
    if(!response) {
      if(warning) assert.equal(expected[node].route,'trace_overflow')
      continue
    }
    if(response.restore) {
      // Retain assigned item IDs and versions, so later merges reference the original IDs.
      data=new Map(response.restore.map(x=>[x.itemId,x]))
      assert.ok([...data.values()].every(x=>x.workspaceId===scope))
      send({node,reused:true})
      continue
    }
    const store=[...data.values()]
    const added=store.find(x=>!versions.has(x.itemId))
    const changed=store.find(x=>versions.has(x.itemId) && versions.get(x.itemId)!==x.version)
    const applied=added ? (added.supersedes?'supersede':'add') : changed?'merge':'none'
    send({node,store,before,applied,warning,trust:(added??changed)?.trustLevel})
  }
  await close()
  send({done:true})
}
while(true){
  const next=await receive()
  if(next.exit) break
  await replay(next)
}
lines.return()
