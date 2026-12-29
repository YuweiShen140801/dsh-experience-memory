"""Replay recorded evidence and retrieval, without rerunning the model."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
from .native_pilot import zstd, PLUGIN
from . import runtime

SOURCE = runtime.BASE / 'runs/native-live-20261229T081149778144Z'
JS = """
import fs from 'node:fs'
import {pathToFileURL} from 'node:url'
const data=JSON.parse(fs.readFileSync(0,'utf8'))
for (const dir of process.argv.slice(1)) {
  const base=pathToFileURL(dir+'/autonomous/')
  const {observe}=await import(new URL('learn.js', base))
  const {decide}=await import(new URL('trigger.js', base))
  const {recall}=await import(new URL('recall.js', base))
  const trace={query:data.queries.A,results:[],seen:new Set(),calls:new Map(),refs:new Map()}
  for (const row of data.events) observe(trace,row.type,row.data)
  const decision=decide(trace)
  const sources=decision.evidence.map(e => e.args ? JSON.parse(e.args).file_path || e.tool : e.id)
  const matches=Object.fromEntries(['B_ON','C'].map(k=>[k,!!recall([data.item],data.queries[k],data.item.workspaceId,true)]))
  console.log(JSON.stringify({sources, matches, evidence_chars:JSON.stringify(decision.evidence).length}))
}
"""


def replay(plugin):
    queries, events = {}, []
    for name in ('A', 'B_ON', 'C'):
        with zstd.open(next((SOURCE/name).rglob('*.zstd')), 'rt', encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                kind, data = row['type'], row.get('data')
                if kind == 'user/message' and data['source']['kind'] == 'user':
                    queries[name] = data['content'][0]['text']
                if name == 'A' and kind in ('tool/call', 'tool/result', 'assistant/message'):
                    if kind == 'assistant/message':
                        data = dict(message=dict(content=[b for b in data['message']['content'] if b['type']=='text']))
                    events.append(dict(type=kind, data=data))
    item, = json.loads((SOURCE/'frozen.json').read_text())['tables']['items'].values()
    exe = runtime.DSH_BIN.parents[4] / 'MacOS/DeepSeek Harness'
    proc = subprocess.run([exe, '--import', plugin/'integration/desktop-peers.mjs',
                           '--input-type=module', '-e', JS, SOURCE/'bundle', plugin],
                          env={**os.environ, 'ELECTRON_RUN_AS_NODE':'1'},
                          input=json.dumps(dict(queries=queries,events=events,item=item)), text=True,
                          stdout=subprocess.PIPE, check=True)
    before, after = map(json.loads, proc.stdout.splitlines())
    result = dict(source=SOURCE.name, before=before, after=after, paid_calls=0)
    folder = Path(tempfile.mkdtemp(dir=runtime.BASE/'runs',prefix='replay-'))
    (folder/'summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(folder, result)
    assert before['matches'] == {'B_ON':True, 'C':True}
    assert after['matches'] == {'B_ON':True, 'C':False}
    assert {'rules.md','ledger.csv'} <= {Path(s).name for s in after['sources']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--plugin',type=Path, default=PLUGIN)
    replay(parser.parse_args().plugin.resolve())
