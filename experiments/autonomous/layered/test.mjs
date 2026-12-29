import test from 'node:test'
import assert from 'node:assert/strict'
import {plan,assess,access,toPemRecord} from './policy.mjs'

const scope='workspace/session'
const row={id:'r1',tool:'execute',step:1,args:'a',output:'data',ok:true}
const trace={turn:1,scope,private:false,query:'计算',answer:'23',results:[row]}
const take=(changes={},opts)=>plan({...trace,...changes},[],opts)
const record={kind:'method',title:'库存核算方法',refs:['r1'],when:'w',unless:'u',action:'a',check:'c',basis:'b'}
test('phrasing is not an admission condition for paired tool evidence',()=>{
  for(const answer of ['23','两种路径均得到了 23','复核失败','The totals agree.','']) assert.equal(take({answer}).route,'tools')
  assert.equal(take({results:[],answer:'谢谢'}).route,'skip')
})
test('boundaries, duplicate prevention and budgets',()=>{
  for(const change of [{private:true},{scope:''},{interrupted:true},{private:undefined}])
    assert.equal(take(change).route,'skip')
  const b=[]
  assert.equal(plan(trace,b).route,'tools')
  assert.equal(plan({...trace,turn:2},b).reason,'duplicate')
  for(const turn of [3,4]) assert.equal(plan({...trace,turn,query:String(turn)},b).route,'tools')
  assert.equal(plan({...trace,turn:5,query:'new'},b).reason,'budget')
})
test('decline, missing, repeated or assistant-only proof rejected; truncated proof downgrades to observe',()=>{
  for(const refs of [[],['r9'],['r1','r1'],['a1']]) assert.equal(assess(take(),{...record,refs}),'none')
  assert.equal(assess(take({results:[{...row,truncated:true}]}),record),'observe')
  assert.equal(assess(take({results:[{...row,ok:false,truncated:true}]}),{...record,kind:'pitfall'}),'observe')
  assert.equal(assess(take({results:[{...row,output:'x'.repeat(1800)}]}),record),'trial')
  assert.equal(assess(take({results:[{...row,output:'x'.repeat(2500)}]}),record),'observe')
  assert.equal(assess(take(),{kind:'skip'}),'none')
  assert.equal(assess(take(),record),'trial')
  assert.equal(assess(take({recalled:true}),record),'observe')
})
test('failures can support warnings only, hypotheses remain outside recall',()=>{
  const packet=take({results:[{...row,ok:false}]})
  assert.equal(assess(packet,record),'none')
  assert.equal(assess(packet,{...record,kind:'pitfall'}),'warning')
  assert.equal(assess(take(),{...record,kind:'hypothesis'}),'observe')
})
test('feedback requires linked prior evidence in same scope',()=>{
  const previous={turn:1,scope,private:false,text:'prior'}
  const vote={...record,kind:'feedback',refs:['u1','p1']}
  for(const other of [previous,{...previous,scope:'x'},{...previous,turn:0},{...previous,private:true}]){
    const packet=take({previous:other,results:[],turn:2})
    assert.equal(assess(packet,vote),other===previous?'preference':'none')
  }
})
test('search and automatic reference do not require state promotion',()=>{
  const item={scope,level:'trial',policy:'layered-v1',state:'candidate',createdBy:'automatic'}
  for(const level of ['trial','warning','preference']) assert.equal(access({...item,level},scope),level)
  for(const changes of [{state:'retired'},{state:'suspended'},{scope:'other'},{level:'observe'},
    {blocked:true},{policy:undefined},{createdBy:'manual'}]) assert.equal(access({...item,...changes},scope),'none')
})

test('economy mode skips isolated successful lookups via defaults or readOnly metadata',()=>{
  const read={...row,tool:'read'}
  const grep={...row,tool:'grep'}
  const listing={...row,id:'r0',tool:'glob'}
  assert.equal(take({results:[listing,read]}).reason,'single_lookup')
  assert.equal(take({results:[grep]}).reason,'single_lookup')
  assert.equal(take({results:[{...row,tool:'custom_query',readOnly:true}]}).reason,'single_lookup')
  assert.equal(take({results:[{...read,readOnly:false}]}).route,'tools')
  assert.equal(plan({...trace,results:[read]},[],{conserve:false}).route,'tools')
  assert.equal(take({results:[{...read,ok:false}]}).route,'tools')
  assert.equal(take({results:[listing,read,{...read,id:'r2',args:'b'}]}).route,'tools')
})

test('toPemRecord preserves fields without copying when into title',()=>{
  const mapped=toPemRecord({...record,title:undefined,when:'核算库存时'})
  assert.equal(mapped.kind,'strategy')
  assert.notEqual(mapped.title,mapped.when)
  assert.deepEqual(mapped.content,['a'])
  assert.deepEqual(mapped.checks,['c'])
  assert.deepEqual(mapped.unless,['u'])
  assert.equal(toPemRecord({...record,kind:'pitfall'}).kind,'pitfall')
})
