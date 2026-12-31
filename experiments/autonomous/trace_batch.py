"""P0/P1: index source files and replay public events into the shipped PEM listener."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import time
from . import runtime

BASE=runtime.BASE
DATA=BASE.parents[2]/'weimates智能体记忆/记忆评估集/任务记忆'
PLUGIN=BASE.parents[1]/'plugin'
HINT=re.compile(r'experience_(?:record|search|get|review)|\bPEM\b|经验记忆|检索经验|提取经验|记住|\bremember\b',re.I)


def digest(text):
    return sha256(text.encode()).hexdigest()


def public(body):
    if isinstance(body,str):
        return body
    return '\n'.join(b.get('text','') for b in body or [] if isinstance(b,dict) and b.get('type')=='text')


def inventory():
    for f in sorted((DATA/'pi-web/_upload_staging').glob('*.jsonl')):
        with f.open() as fh:
            if json.loads(next(fh)).get('type')=='session':
                yield 'pi',f
    for harness in ('claude_code','cursor','opencode'):
        for f in sorted((DATA/'agent-traces/sessions'/harness).glob('*.json*')):
            if f.suffix in ('.json','.jsonl'):
                yield harness,f


def opencode(raw):
    out=[]
    for msg in json.loads(raw)['messages']:
        info=msg['info']
        if info['role']=='user':
            out.append(dict(kind='user',query=public(msg['parts'])))
        else:
            calls=[]; returns=[]
            for b in msg['parts']:
                if b['type']!='tool':
                    continue
                st=b['state']
                calls.append(dict(kind='call',id=b['callID'],tool=b['tool'],args=st['input']))
                if st['status'] in ('completed','error'):
                    returns.append(dict(kind='result',id=b['callID'],error=st['status']=='error',
                                        text=st.get('output',st.get('error',''))))
            out.append(dict(kind='model',key=info['id'],text=public(msg['parts']),calls=calls,
                            stop=info.get('finish')=='stop'))
            if returns:
                out.append(dict(kind='returns',returns=returns))
    return out


def parse(row,pi,idx):
    m=row.get('message')
    if not isinstance(m,dict):
        return None
    role=m.get('role')
    content=m.get('content',[])
    blocks=content if isinstance(content,list) else []
    if role=='toolResult':
        return dict(kind='returns',returns=[dict(kind='result',id=m['toolCallId'],tool=m['toolName'],
                    error=m.get('isError'),text=public(content))])
    if role=='user':
        results=[dict(kind='result',id=b['tool_use_id'],text=public(b.get('content')),
                      error=b.get('is_error',False),implicit='is_error' not in b)
                 for b in blocks if b['type']=='tool_result']
        if results:
            return dict(kind='returns',returns=results)
        text=public(content)
        system=row.get('isMeta') or row.get('isCompactSummary') or text.lstrip().startswith(
            ('[Request interrupted','<task-notification','<command-message','<bash-input','<bash-stdout',
             '<local-command','<command-name','<command-args'))
        return dict(kind='user',query=text,synthetic=bool(system),
                    media=any(b.get('type')=='image' for b in blocks))
    if role=='assistant':
        calls=[dict(kind='call',id=b.get('id'),tool=b.get('name'),args=b.get('arguments',b.get('input')))
               for b in blocks if b['type'] in ('toolCall','tool_use')]
        stop=m.get('stopReason',m.get('stop_reason'))
        return dict(kind='model',key=m.get('id') or idx,text=public(content),calls=calls,
                    stop=stop in ('stop','end_turn'),abort=stop in ('error','aborted') or row.get('isApiErrorMessage'))
    return None


def graph(harness,raw):
    nodes={}; parents={}
    if harness=='opencode':
        for i,row in enumerate(opencode(raw),1):
            nodes[i]=row
            parents[i]=i-1 or None
        return nodes,parents
    pi=harness=='pi'
    key,parent=('id','parentId') if pi else ('uuid','parentUuid')
    ids={}
    for i,line in enumerate(raw.splitlines(),1):
        row=json.loads(line)
        if row.get('type')=='session' or not row.get(key):
            continue
        if row[key] in ids:
            raise ValueError('duplicate node')
        ids[row[key]]=i
        parents[i]=row.get(parent)
        nodes[i]=parse(row,pi,i)
    for i,p in parents.items():
        if p and p not in ids:
            raise ValueError('missing parent')
        parents[i]=ids.get(p)
    return nodes,parents


def paths_of(nodes,parents):
    # Resolve branches via parent IDs. Do not concatenate leaf histories or replay
    # a shared prefix twice in the scored sample.
    seen=set()
    for leaf in sorted(nodes.keys()-set(parents.values())):
        cur=leaf
        path=[]; here=set()
        while cur is not None:
            if cur in here:
                raise ValueError('cycle')
            here.add(cur)
            if nodes[cur] is not None:
                path.append(cur)
            cur=parents[cur]
        seen.update(here)
        if path:
            yield path[::-1]
    if len(nodes)!=len(seen):
        raise ValueError('rootless cycle')


def build_turn(nodes,seq):
    user=nodes[seq[0]]
    q=user['query'].strip()
    if user.get('synthetic'): return 'system_or_interruption'
    if not q: return 'empty_request'
    if user.get('media'): return 'image_request'
    if HINT.search(q): return 'possible_memory_request'
    if len(q.encode('utf-16-le'))>16000:return 'long_query'
    if len(seq)==1 or not nodes[seq[-1]].get('stop'):return 'no_complete_stop'
    events=[]; step=0; last=None; calls={}; paired=set()
    for idx in seq[1:]:
        r=nodes[idx]
        if r['kind']=='model':
            if r.get('abort'):return 'interrupted'
            if r['key']==last and events and events[-1]['kind']=='answer':
                if r['text']:
                    events[-1]['text']=(events[-1]['text']+'\n'+r['text']).strip()
            if r['key']!=last:
                step+=1
                last=r['key']
                events.append(dict(kind='answer',text=r['text'],step=step))
            for c in r['calls']:
                if not c['id'] or not c['tool'] or c['args'] is None or c['id'] in calls:
                    return 'ambiguous_call'
                # Canonical tool casing for DSH lookup policy; no guess about shell read-only semantics.
                calls[c['id']]=(c['tool'],step)
                events.append(dict(c,tool=c['tool'].lower(),step=step))
        if r['kind']=='returns':
            for b in r['returns']:
                key=b['id']
                if key not in calls or key in paired or not isinstance(b['error'],bool):
                    return 'unpaired_result'
                tool,source_step=calls[key]
                if b.get('tool',tool)!=tool or step!=source_step:return 'cross_step'
                paired.add(key)
                events.append(dict(b,step=step))
    if len(calls)!=len(paired): return 'missing_result'
    if not nodes[seq[-1]]['text'].strip():return 'no_final_text'
    return dict(query=q,events=events)


def normalize(nodes,parents):
    turns={}; paths=set(); rejected={}; users=set()
    for path in paths_of(nodes,parents):
        prefix=[]; seq=[]
        for pos,i in enumerate(path):
            r=nodes[i]
            if r['kind']=='user':
                users.add(i)
                if seq:
                    prefix.append('gap'+str(seq[0]))
                seq=[i]
            elif seq:
                seq.append(i)
                # Claude may emit thinking and final text as separate rows, both
                # with end_turn. Do not end until this assistant message ends.
                nxt=nodes[path[pos+1]] if pos+1<len(path) else None
                same_message=(nxt and r.get('kind')=='model' and nxt.get('kind')=='model'
                              and nxt['key']==r['key'])
                if r.get('stop') and not same_message:
                    key=str(i)
                    if key not in turns:
                        t=build_turn(nodes,seq)
                        if isinstance(t,str):
                            rejected[key]=t
                            t={}
                        turns[key]=t
                    prefix.append(key)
                    seq=[]
        if prefix: paths.add(tuple(prefix))
    maximal=sorted(path for path in paths if not any(len(p)>len(path) and p[:len(path)]==path for p in paths))
    for path in maximal:
        for k in path:
            turns.setdefault(k,{})
    ended=set()
    for key in turns:
        if not key.isdigit():continue
        i=int(key)
        while i is not None and i not in users:i=parents[i]
        ended.add(i)
    for i in users-ended:rejected['u'+str(i)]='no_complete_stop'
    return turns,maximal,rejected


def grouped(rows):
    out={'turns':len(rows),'sessions':len({r['source'] for r in rows}),
         'pairs':sum(r['pairs'] for r in rows),'implicit_status_pairs':sum(r['implicit'] for r in rows),
         'distinct_queries':len(set(r['query_hash'] for r in rows)),
         'distinct_turns':len(set(r['turn_hash'] for r in rows)),
         'over_call_cap':sum(r['pairs']>64 for r in rows)}
    for mode in ('off','default','broad'):
        records=[r[mode] for r in rows]
        out[mode]={k:sum(m.get(k,0) for m in records) for k in
                   ('pre','errorSearch','requests','sources','truncated','omitted','inputChars','inputBytes')}
        out[mode]['error_turns']=sum(m['errorSearch']>0 for m in records)
        out[mode]['routes']=dict(Counter(m['route'] for m in records))
        out[mode]['all_tool_sources_clipped']=sum(m.get('sources',0)>0 and m['sources']==m['truncated'] for m in records)
    out['overflow_pairs']=sum(r['pairs'] for r in rows if r['pairs']>64)
    out['changed_requests']=dict(Counter(str(r['default']['requests'])+'->'+str(r['broad']['requests']) for r in rows))
    return out


def run():
    start=time.monotonic()
    runtime.verify_runtime()
    lab=BASE/'runs'/datetime.now(timezone.utc).strftime('p01-%Y%m%dT%H%M%S%fZ')
    lab.mkdir(mode=0o700,parents=True)
    print(lab,flush=True)
    def save(name,data):
        (lab/name).write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n')
    manifest=[]; rows=[]; anomalies=[]
    exe=runtime.DSH_BIN.parents[4]/'MacOS/DeepSeek Harness'
    command=[exe,'--import',PLUGIN/'integration/desktop-peers.mjs',BASE/'trace_host.mjs']
    env={'ELECTRON_RUN_AS_NODE':'1','PATH':os.environ['PATH'],'DSH_HOME':str(lab/'empty')}
    with subprocess.Popen(command,env=env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as proc:
        try:
            for harness,f in inventory():
                raw=f.read_bytes()
                sid=sha256(raw).hexdigest()
                source=dict(source=sid,harness=harness,file=str(f.relative_to(DATA)),bytes=len(raw))
                manifest.append(source)
                if harness=='cursor':
                    source.update(excluded='missing_call_id_and_results')
                    continue
                nodes,parents=graph(harness,raw)
                turns,paths,rejected=normalize(nodes,parents)
                source.update(paths=len(paths),forks=sum(v>1 for k,v in Counter(parents.values()).items() if k),
                              requests=sum(bool(r and r['kind']=='user') for r in nodes.values()),
                              valid=sum(bool(t) for t in turns.values()),excluded=dict(Counter(rejected.values())))
                anomalies.extend(dict(source=sid,node=k,reason=v) for k,v in rejected.items())
                proc.stdin.write(json.dumps(dict(scope=sid,paths=paths,turns=turns),ensure_ascii=False)+'\n')
                proc.stdin.flush()
                metrics=json.loads(proc.stdout.readline())
                assert len(metrics)==source['valid']
                for k,m in metrics.items():
                    t=turns[k]; results=[e for e in t['events'] if e['kind']=='result']
                    canonical=[{a:b for a,b in e.items() if a!='id'} for e in t['events']]
                    rows.append(dict(source=sid,harness=harness,node=int(k),pairs=len(results),
                                     implicit=sum(bool(r.get('implicit')) for r in results),
                                     query_hash=digest(t['query']),turn_hash=digest(json.dumps([t['query'],canonical],sort_keys=True)),**m))
        finally:
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=20)
    assert proc.returncode==0
    assert len({s['source'] for s in manifest})==len(manifest)
    save('manifest.json',manifest)
    save('anomalies.json',anomalies)
    with (lab/'turns.jsonl').open('w') as fh:
        for row in rows:fh.write(json.dumps(row)+'\n')
    summary=dict(version=json.loads((PLUGIN/'package.json').read_text())['version'],
                 git=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
                 files=len(manifest),elapsed_s=round(time.monotonic()-start,3),paid_calls=0,model_tokens=0,
                 excluded=dict(Counter(r['reason'] for r in anomalies)),total=grouped(rows))
    for kind in sorted({s['harness'] for s in manifest}):
        summary[kind]=grouped([r for r in rows if r['harness']==kind])
        summary[kind]['files']=sum(s['harness']==kind for s in manifest)
    unique={}
    for r in rows:
        unique.setdefault(r['turn_hash'],r)
    summary['distinct_turn_sensitivity']=grouped(list(unique.values()))
    summary['adapter_hashes']={p.name:sha256(p.read_bytes()).hexdigest() for p in
                                [Path(__file__), BASE/'trace_host.mjs']}
    summary['control']='empty memory, fake skip, no reranker'
    save('summary.json',summary)
    print(summary['total'])


if __name__=='__main__':
    run()
