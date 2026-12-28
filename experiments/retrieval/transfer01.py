"""E2-01 关键词召回基线

Time-ordered pi-web retrieval pilot. Only run submits new DSH extractions."""
import argparse
from collections import Counter
import fcntl
import json
import re
import subprocess
from pathlib import Path

from experiments.extraction import batch_v4 as b
from experiments.common.paths import PLUGIN
from experiments.extraction import pilot
from experiments.common import trace_io
from experiments.extraction.pilot import BASE, check, dump
from experiments.extraction.batch_v4 import read, digest

GROUP = 'transfer01'
OUT = BASE / 'runs' / GROUP
NEW = (51,60,78,82,87,131)
OLD = (62,63,98,99,119,120,127)
# Same or near-same requests are kept outside transfer evaluation.
REPEAT = {46,80,95,122,126,136}
# Exploratory links, chosen by reading initial requests. Never supplied to the ranker.
PAIRS = [(51,54),(51,88),(60,65),(82,121),(87,101),(98,114),
         (99,128),(119,137),(127,130),(131,134)]
NODE = """
import {searchItems} from './retrieval.js'
import {readFileSync} from 'node:fs'
const tests=JSON.parse(readFileSync(0,'utf8'))
console.log(JSON.stringify(tests.map(({items,query})=>{
 const {total,results}=searchItems(items,query,{workspaceId:'transfer01',limit:3})
 return {total,top:results.map(({item,score})=>[item.itemId,score])}
})))
"""


def prepare(root):
    raw=(BASE/'datasets/pilot01/index.json').read_bytes()
    check(digest(raw)==b.INDEX_HASH,'Index changed')
    idx=json.loads(raw)
    check(list(pilot.catalog(root))==idx,'Source catalog changed')
    audit=trace_io.audit(root,idx)
    sessions={}
    inputs={}
    workspaces=set()
    seen=set()
    used={m['session'] for _,m in b.history()}
    for i,item in enumerate(idx):
        if item['harness']!='pi':
            continue
        rows=list(map(json.loads,(root/item['source']).read_bytes().splitlines()))
        workspaces.add(rows[0]['cwd'])
        es=trace_io.load_trace(root,item)['events']
        user=next(e for e in es if e['role']=='user')
        q=re.sub('woxqaq','<owner>',user['text'],flags=re.I).strip()
        key=re.sub(r'\s+','',q.lower())
        start=rows[int(user['id'][1:].split('.')[0])-1]['timestamp']
        end=max(r['timestamp'] for r in rows)
        check(all(re.fullmatch(r'.{19}\.\d{3}Z',x) for x in (start,end)), 'Unexpected time')
        role='target'
        if i in OLD or i in NEW:
            role='source'
        elif key in seen or i in REPEAT or key=='hello':
            role='repeat_or_greeting'
        elif item['session_id'] in used:
            role='prior_pilot'
        elif i==58:
            role='other_project'
        seen.add(key)
        sessions[str(i)]=dict(start=start,end=end,session=item['session_id'],query=q,role=role)
        if i in NEW:
            check(item['session_id'] not in used,'Already used')
            turn=es[:next((k for k,e in enumerate(es) if k and e['role']=='user'),len(es))]
            check(turn[0]['role']=='user' and turn[-1]['role']=='assistant','Incomplete turn')
            for e in turn:
                check(e.get('link')!='unpaired','Incomplete tool pair')
                e['text']=re.sub('woxqaq','<owner>',e['text'],flags=re.I)
                if e['role']=='result':
                    e['error']=e['status']!='ok'
            lookup={e['id']:e for e in turn}
            trace_io.resolve_evidence([e['id'] for e in turn if e['role']=='result'],lookup)
            inputs[i]=dict(**item,format='normalized-v1',events=turn)
    check(len(workspaces)==1 and len(sessions)==108,'Workspace mismatch')
    for source,target in PAIRS:
        check(sessions[str(source)]['end']<sessions[str(target)]['start']
              and sessions[str(target)]['role']=='target','Invalid pair')
    OUT.mkdir(exist_ok=False)
    hashes={}
    for i,s in inputs.items():
        path=OUT/f'{i}.json'
        dump(path,s)
        hashes[str(i)]=digest(path.read_bytes())
    dump(OUT/'plan.json',dict(sessions=sessions,inputs=hashes,config=b.config(),
                              pairs=PAIRS,corpus=audit['by_harness']))


def replay(plan, records):
    sessions=plan['sessions']
    tests=[]
    ids=[]
    for n,s in sessions.items():
        if s['role']!='target':
            continue
        items=[]
        for i,cs in records.items():
            end=sessions[str(i)]['end']
            if end>=s['start']:
                continue
            for j,c in enumerate(cs,1):
                items.append(dict(**c['record'],itemId=f'{i}.{j}',workspaceId=GROUP,
                                  state='probation',updatedAt=end))
        if items:
            ids.append(int(n))
            tests.append(dict(items=items,query=s['query']))
    proc=subprocess.run(['node','--input-type=module','-e',NODE],cwd=PLUGIN,
                        input=json.dumps(tests,ensure_ascii=False),text=True,capture_output=True,check=True)
    ranks=json.loads(proc.stdout)
    check(len(ids)==len(ranks),'Missing ranks')
    rows=[dict(target=n,available=len(t['items']),**result) for n,t,result in zip(ids,tests,ranks)]
    print(f"历史候选 {sum(map(len,records.values()))} 条，可回放 {len(rows)} 个请求，"
          f"其中 {sum(x['total']>0 for x in rows)} 个有关键词命中。")
    return rows


def batch(run=False):
    with (OUT/'plan.json').open('rb') as file:
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        plan=json.load(file)
        check(plan['config']==b.config() and set(map(int,plan['inputs']))==set(NEW),'Plan changed')
        prompt=(BASE/"extraction" / pilot.PROMPTS['v4']).read_text(encoding='utf-8')
        env=pilot.headless_env()
        check(env['DEEPSEEK_MODEL']==b.MODEL,'Model changed')
        inputs={}
        for i in NEW:
            raw=(OUT/f'{i}.json').read_bytes()
            check(digest(raw)==plan['inputs'][str(i)] and json.loads(raw)['session_id']==plan['sessions'][str(i)]['session'],'Sample changed')
            inputs[i]=raw
        found={}
        records={}
        for i in OLD+NEW:
            sid=plan['sessions'][str(i)]['session']
            match=[(f,m) for f,m in b.history() if m['session']==sid and m.get('prompt_version')=='v4']
            if not match:
                check(i in NEW,'Missing prior run')
                continue
            check(len(match)==1,'Duplicate run')
            f,m=match[0]
            check(m['prompt_sha256']==b.PROMPT_HASH and m['configured_model']==b.MODEL,'Wrong run')
            if i in NEW:
                check(m['group']==GROUP and m['sample_sha256']==digest(inputs[i]),'Unexpected run')
            found[i]=f
            if m['status']=='checked':
                records[i]=read(f/'candidates.json')['candidates']
        pending=[i for i in NEW if i not in found]
        print(f'新增学习任务待提交 {len(pending)}/6。')
        replay(plan,{i:records[i] for i in OLD})
        if not run:
            return
        for i in pending:
            print(f'提取历史会话 {i}',flush=True)
            meta=pilot.submit(inputs[i],'v4',prompt,env,GROUP)
            folder,= [f for f,m in b.history() if m==meta]
            records[i]=read(folder/'candidates.json')['candidates']
        check(len(records)==len(OLD+NEW),'Incomplete extraction')
        rows=replay(plan,records)
        path=OUT/'ranking.json'
        if not path.exists():
            dump(path,rows)
        check(read(path)==rows,'Ranking changed')


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    sub=cli.add_subparsers(dest='action',required=True)
    sub.add_parser('prepare').add_argument('root',type=Path)
    sub.add_parser('check')
    sub.add_parser('run')
    args=cli.parse_args()
    if args.action=='prepare':
        prepare(args.root)
    else:
        batch(args.action=='run')
