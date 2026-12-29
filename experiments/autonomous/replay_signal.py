"""Diagnose an observed false negative with the exact public DSH events. Offline only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from . import runtime
from .native_pilot import PLUGIN, zstd, save

SOURCE = runtime.BASE / "runs/benefit-live-20261229T082415705591Z"
# Positive declarative results only, with no free text between subject and conclusion.
ADDITION = r"""const explicitResult = /(?:^|[。！？；\n])\s*(?:\*\*)?(?:独立)?(?:核对|复核|校验|验算|验证)(?:结果|结论)?(?:\*\*)?[：:，,\s]*(?:核算|计算|结果|答案|数据|数值|金额|合计)?(?:正确|相符|吻合)(?:\*\*)?(?:[。；！\n]|$)/u
"""
JS = """
import fs from 'node:fs'
import {pathToFileURL} from 'node:url'
import assert from 'node:assert/strict'
const {query,events}=JSON.parse(fs.readFileSync(0,'utf8'))
const out=[]
for(const dir of process.argv.slice(1)){
 const base=pathToFileURL(dir+'/autonomous/')
 const {observe}=await import(new URL('learn.js',base))
 const {decide}=await import(new URL('trigger.js',base))
 const trace={query,results:[],seen:new Set(),calls:new Map(),refs:new Map()}
 for (const row of events) observe(trace,row.type,row.data)
 const d=decide(trace)
 out.push({signal:d.reason||d.skip, evidence:d.evidence?.map(e=>e.args?JSON.parse(e.args).file_path:e.id)})
 if(out.length===2){
  const check=s=>decide({...trace,answer:'先按批次分组，再排除撤销项，避免重复计数。'+s})
  for(const s of ['复核结果：核算正确。','验算结果相符。','验证结论：计算正确。','复核通过。'])
    assert.equal(check(s).reason,'verified_method',s)
  for(const s of ['复核结果：核算不正确。','复核结果：尚未确认正确。','验算正确吗？','复核结果：核算正确？',
                  '复核结果：核算正确与否待定。','请验证结果正确。','复核失败。','结果正确。','复核结果：无法确认。'])
    assert.equal(check(s).skip,'weak_signal',s)
 }
}
console.log(JSON.stringify(out))
"""


def replay():
    lab = Path(tempfile.mkdtemp(dir=runtime.BASE/'runs',prefix='signal-'))
    bundle = lab/'candidate'
    shutil.copytree(SOURCE/'bundle',bundle)
    file = bundle/'autonomous/trigger.js'
    text = file.read_text()
    anchor = 'validated.test(answer) || validated.test(last.output)'
    assert text.count(anchor)==1
    file.write_text(text.replace('const validated = ',ADDITION+'const validated = ')
                    .replace(anchor,anchor+' || explicitResult.test(answer)'))
    events = []
    with zstd.open(next((SOURCE/'A').rglob('*.zstd')), 'rt',encoding='utf-8') as lines:
        for line in lines:
            row = json.loads(line)
            kind, data = row['type'], row.get('data')
            if kind=='user/message' and data['source']['kind']=='user':
                query = data['content'][0]['text']
            if kind in ('tool/call','tool/result','assistant/message'):
                if kind=='assistant/message':
                    data = dict(message=dict(content=[b for b in data['message']['content'] if b['type']=='text']))
                events.append(dict(type=kind,data=data))
    exe = runtime.DSH_BIN.parents[4]/'MacOS/DeepSeek Harness'
    proc = subprocess.run([exe,'--import',PLUGIN/'integration/desktop-peers.mjs','--input-type=module',
                           '-e',JS,SOURCE/'bundle',bundle],input=json.dumps(dict(query=query,events=events)),
                          text=True,stdout=subprocess.PIPE,env={**os.environ,'ELECTRON_RUN_AS_NODE':'1'},check=True)
    before, after = json.loads(proc.stdout)
    result = dict(source=SOURCE.name,before=before,after=after,paid_calls=0)
    save(lab/'summary.json',result)
    print(lab,result)
    assert before['signal']=='weak_signal' and after['signal']=='verified_method'
    assert {'rules.md','ledger.csv'} <= {Path(s).name for s in after['evidence']}


if __name__=='__main__':
    replay()
