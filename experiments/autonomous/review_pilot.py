"""Prepare only. No provider configuration, network client or live mode."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import statistics
import time

import numpy as np

from . import baseline as b
from .diagnose_baseline import match_sensitive, OPT_OUT_RE
from .v080.capture import blocked, clean, dump, project_events

BASE = Path(__file__).resolve().parent
RUNS = BASE/'runs'
FREEZE = RUNS/'v080-p2-freeze-20261230T070943680342Z/manifest.json'
PIN = '3a802bb7a2bea20a19c2544561ec6e2984a11bb467c0e5c48ebc1125f978b6d8'
HISTORY = RUNS/'v080-offline-20261230T065432709414Z'
MODEL = 'DeepSeek-V4.1-Flash'
QUOTAS = dict(proposal=(28,20),skip=(18,14),incomplete=(10,10),budget=(14,14),
              boundary=(8,6),trace_overflow=(10,3),other=(4,1))
PI = dict(trace_overflow=2,budget=2,other=1,boundary=2,incomplete=3,skip=5,proposal=7)


def sha(text):
    return b.digest(text.encode())


def session(key):
    return key.split('-')[0]


def split(rows):
    """All v1 formal cases are held out along with every sibling in those sessions."""
    pools = defaultdict(list)
    for key, (source,group) in rows.items():
        pools[source,group].append(key)
    held = []
    for (src,g),keys in sorted(pools.items()):
        limit = QUOTAS[g][src=='agent-traces']
        held.extend(sorted(keys,key=lambda k:sha('pem-feasibility-v1|'+k))[:limit])
    reserved = set(map(session,held))
    available = [k for k in rows if session(k) not in reserved]
    chosen = {}
    for k in sorted(available,key=lambda k:sha('pem-pilot-v1|'+k)):
        if rows[k][0]=='agent-traces':
            chosen.setdefault(session(k),k)
    for g,n in PI.items():
        for k in sorted(pools['pi-web',g],key=lambda k:sha('pem-pilot-v1|'+k)):
            if session(k) not in reserved and session(k) not in chosen:
                chosen[session(k)] = k
                n -= 1
                if not n:
                    break
        b.check(n==0,'pilot stratum shortage: '+g)
    b.check(len(held)==160 and len(chosen)==26 and not reserved.intersection(chosen),'split drift')
    return sorted(held),sorted(chosen.values(),key=lambda k:sha('order|'+k))


def frame():
    b.check(b.digest(FREEZE.read_bytes())==PIN,'freeze drift')
    for files in b.read(FREEZE)['source'],b.read(FREEZE)['results']:
        for name,h in files.items():
            b.check(b.digest((BASE/name).read_bytes())==h,'frozen source/result changed')
    def load(name):
        with (HISTORY/(name+'.jsonl')).open() as f:
            return {r['key']:r for r in map(json.loads,f)}
    capture,validation = load('capture'),load('validation')
    b.check(len(capture)==585 and len(validation)==386,'frame drift')
    rows = {}
    for k,r in capture.items():
        if r['old']:
            decision = validation[k]['decision']
            g = ('proposal' if decision in ('add','merge','supersede') else
                 'skip' if decision=='skip' else 'incomplete')
        else:
            g = r['route'] if r['route'] in ('budget','trace_overflow','boundary') else 'other'
        rows[k] = (r['source'],g)
    return rows,capture,validation


def normalized(keys):
    manifest,_ = b.inputs(b.LAB)
    index = {r['source']+'-'+str(r['node']):r for r in
             map(json.loads,(b.LAB/'frozen/turns.jsonl').read_text().splitlines())}
    entries = {e['source']:e for e in manifest}
    for k in keys:
        sid,node = k.split('-')
        e = entries[sid]
        raw = (b.traces.DATA/e['file']).read_bytes()
        turns,paths,_ = b.traces.normalize(*b.traces.graph(e['harness'],raw))
        t = turns[node]
        canonical = [{a:v for a,v in event.items() if a!='id'} for event in t['events']]
        h = sha(json.dumps([t['query'],canonical],sort_keys=True))
        b.check(index[k]['turn_hash']==h,'normalized input drift')
        prefixes = {p[:p.index(node)] for p in paths if node in p}
        b.check(len(prefixes)==1,'ambiguous parent')
        prefix = prefixes.pop()
        prev = turns.get(prefix[-1],{}) if prefix else {}
        following = {p[p.index(node)+1:p.index(node)+9] for p in paths if node in p}
        nxt = next(iter(following)) if len(following)==1 else ()
        visible = 0
        for key in nxt:
            if not turns.get(key):
                break
            visible += 1
        yield k,t,prev,h,dict(fork=len(following)>1,available_later_turns=visible,
                              prefix_gap=bool(prefix and not prev))


URL = re.compile(r"""(?i)\b(?:https?|wss?|ftp)://[^\s<>"'`\\]+""")
OPAQUE = re.compile(r'[A-Za-z0-9+/=_-]{48,}')
SECRET = re.compile(r"""(?i)\b(?:[\w.-]*[_-])?(?:password|passwd|secret|token|sessionid|authorization|cookie|api[_-]?key|access[_-]?key|signature|pwd)\b["']?\s*[:=]\s*[^\n,;]{1,512}""")
PROMPTS = {name:BASE/'config'/('review_'+name+'.zh.txt') for name in ('value','evidence')}


def scrub(s):
    s = SECRET.sub('[MASKED_FIELD]',s)
    s = OPAQUE.sub('[MASKED_BLOB]',URL.sub('[MASKED_URL]',s))
    return clean(s)


def views(t,prev):
    """No old decisions, retrieval records, subsequent turns or source IDs in either view."""
    previous = prev.get('query','') if prev and not blocked(prev) else ''
    def meta(i,text):
        return dict(id=i,text=scrub(text))
    base = dict(task=meta('u1',t['query']))
    if previous:
        base['previousRequest'] = meta('p1',previous)
    calls,actions,events = {},[],[]
    redacted = 0
    n = answer = 0
    for e in t['events']:
        if e['kind']=='call':
            calls[e['id']]=e
        elif e['kind']=='result':
            c=calls.pop(e['id'])
            if c['tool'].startswith('experience_'):
                raise ValueError('memory tool')
            args = c['args'] if isinstance(c['args'],str) else dump(c['args'])
            if args and e['text'].strip():
                n+=1
                ref='r'+str(n)
            else:
                ref='empty'+str(len(actions)+1)
            item=dict(id=ref,step=c['step'],tool=scrub(c['tool']),args=scrub(args))
            out=scrub(e['text'])
            redacted+=int(out!=e['text'] or args!=item['args'])
            actions.append(item)
            events.append(dict(item,output=out,status='implicit' if e.get('implicit') else
                               'error' if e['error'] else 'ok'))
        elif e['kind']=='answer' and e['text'].strip():
            answer+=1
            events.append(dict(meta('a'+str(answer),e['text']),step=e['step'],role='assistant'))
    b.check(not calls and n==sum(1 for _ in project_events(t)),'projection mismatch')
    return dict(base,actions=actions),dict(base,events=events),redacted


def packets(a,e):
    def message(phase,body):
        return [dict(role='system',content=PROMPTS[phase].read_text()),
                dict(role='user',content=dump(body))]
    return dict(value=message('value',a),
                evidence=message('evidence',dict(material=e,claims=None)))


def bind_claims(template,claims):
    """Carry locked claims only; never pass value scores or the historical decision."""
    system,user = template
    body=json.loads(user['content'])
    b.check(body['claims'] is None and isinstance(claims,list),'expected unbound template')
    body['claims']=[{k:c[k] for k in ('id','kind','claim','refs','test')} for c in claims]
    return [system,dict(user,content=dump(body))]


def audit(k,t,c):
    projected=list(project_events(t))
    lookup={e['id']:e for e in projected}
    def compare(items):
        if items is None:
            return None
        refs={}
        for x in items:
            if 'tool' not in x:
                continue
            e=lookup[x['id']]
            b.check(all(e[a]==x[a] for a in ('step','tool','ok')),'evidence drift')
            refs[x['id']]=bool(x['truncated'])
        return dict(kept=len(refs),truncated=sum(refs.values()),
                    missing=[key for key in lookup if key not in refs],
                    truncated_refs=[r for r,v in refs.items() if v])
    old = None
    if c['old']:
        root=b.LAB/'live'/k
        body=b.read(root/'input.json')
        b.check(sha(b.encode(body))==b.read(root/'result.json')['input_hash'],'old input drift')
        old=compare(json.loads(body['messages'][1]['content'])['evidence'])
    from .v080.capture import capture
    bundle=capture(t)
    new=compare(bundle[0]['evidence']) if bundle else None
    if bundle:
        b.check([r['id'] for r in bundle[0]['evidence']]==c['selected']
                and new['truncated']==c['truncated'],'selection drift')
    else:
        b.check(c['priority']=='blocked','privacy drift')
    pairs=sum(e['kind']=='result' for e in t['events'])
    return dict(pairs=pairs,projected=len(lookup),implicit=sum(e['implicit'] for e in projected),
                explicit_errors=sum(not e['ok'] and not e['implicit'] for e in projected),
                steps={e['id']:[e['step'],e['role']] for e in projected},
                v070=old,v080=new,v080_trigger=c['new'])


def features(messages):
    # Fit against actual tokenizer usage; proxy only. No remote tokenizer downloads.
    s='\n'.join(m['content'] for m in messages)
    counts=[len(re.findall(rx,s)) for rx in
            (r'[a-zA-Z]',r'[0-9]',r'[ \t]',r'\n',r'[\u3400-\u9fff]',r'[^\x00-\x7f]')]
    counts[-1]-=counts[-2]
    return [1,*counts,len(s)-sum(counts)]


def fit(X,y):
    # Nonnegative least squares with only eight features, with a fixed chat overhead.
    x=np.asarray(X,dtype=float)
    weights=np.zeros(x.shape[1])
    weights[0]=8
    residual=np.array(y,dtype=float)-8
    norms=(x*x).sum(axis=0)
    for _ in range(250):
        for j in range(1,len(weights)):
            delta=max(-weights[j],float(x[:,j]@residual)/max(1,norms[j]))
            weights[j]+=delta
            residual-=x[:,j]*delta
    return weights


def calibrate(validation):
    X,y,folds,out=[],[],[],[]
    for k in validation:
        root=b.LAB/'live'/k
        result=b.read(root/'result.json')
        usage=result.get('usage') or {}
        if not usage.get('prompt_tokens'):
            continue
        body=b.read(root/'input.json')
        b.check(sha(b.encode(body))==result['input_hash'] and body['model']==MODEL,'calibration drift')
        X.append(features(body['messages']))
        y.append(usage['prompt_tokens'])
        out.append(usage['completion_tokens'])
        folds.append(int(session(k)[:8],16)%5)
    X,y,folds=map(np.asarray,(X,y,folds))
    pred=np.zeros(len(y))
    for f in range(5):
        mask=folds==f
        pred[mask]=X[mask]@fit(X[~mask],y[~mask])
    err=abs(pred/y-1)
    stats=dict(n=len(y),median_abs_pct=round(float(np.median(err))*100,2),
               p90_abs_pct=round(float(np.quantile(err,.9))*100,2),
               wape_pct=round(float(abs(pred-y).sum()/y.sum())*100,2),
               historical_max_input=int(max(y)),historical_median_output=statistics.median(out))
    return fit(X,y),stats


def budget(n,base):
    """Two passes, no retries. Uncached Flash list price in CNY per million."""
    scenarios={}
    for name,mult,carry,output in [('lean',1,200,900),('plan',1,500,1800),('stress',1.3,1500,4096)]:
        inputs=round(base*mult)+carry*n
        outputs=2*n*output
        fee=(inputs+4*outputs)/1e6
        scenarios[name]=dict(requests=2*n,input_tokens=inputs,output_tokens=outputs,
                             total=inputs+outputs,offpeak_cny=round(fee,4),peak_cny=round(fee*2,4))
    return scenarios
def prepare(run):
    started=time.monotonic()
    rows,capture,validation=frame()
    held,selected=split(rows)
    weights,calibration=calibrate(validation)
    cases=[]
    out=run/'local_only'
    out.mkdir()
    for key,t,prev,h,branch in normalized(selected):
        source,group=rows[key]
        cid=sha('pilot|'+key)[:12]
        diag=audit(key,t,capture[key])
        row=dict(case=cid,key=key,turn_hash=h,source=source,stratum=group,**branch,
                 decision=validation.get(key,{}).get('decision'),audit=diag)
        cases.append(row)
        if blocked(t) or OPT_OUT_RE.search(t['query']) or group=='boundary':
            row['hold']='boundary' if group=='boundary' else 'privacy'
            continue
        a,e,changes=views(t,prev)
        if match_sensitive(dump(e)):
            row['hold']='residual_sensitive'
            continue
        messages=packets(a,e)
        packed=out/(cid+'.json')
        b.save(packed,messages)
        estimates={phase:round(features(msg)@weights) for phase,msg in messages.items()}
        row.update(packet_hash=b.digest(packed.read_bytes()),input_estimate=estimates,
                   redacted_pairs=changes,previous_request='previousRequest' in a,
                   max_input_extrapolated=max(estimates.values())>calibration['historical_max_input'])
    ready=[r for r in cases if 'hold' not in r]
    b.check(len({r['case'] for r in cases})==len(cases),'case collision')
    b.check(len(set(r['turn_hash'] for r in cases))==len(cases),'duplicated task')
    b.save(run/'split.json',dict(held=held,pilot=selected,split_hash=sha(dump([held,selected]))))
    (run/'audit.jsonl').write_text(''.join(dump(r)+'\n' for r in cases))
    b.save(run/'anomalies.json',dict(held={r['case']:r['hold'] for r in cases if 'hold' in r},
        beyond_calibration=[r['case'] for r in ready if r['max_input_extrapolated']],
        long_inputs=[r['case'] for r in ready if max(r['input_estimate'].values())>32000]))
    totals={phase:sum(r['input_estimate'][phase] for r in ready) for phase in PROMPTS}
    compare={}
    for label in ('v070','v080'):
        pool=[r['audit'][label] for r in ready if r['audit'][label] is not None and r['audit']['v070'] is not None]
        compare[label]=dict(n=len(pool),kept=sum(i['kept'] for i in pool),missing=sum(len(i['missing']) for i in pool),
            truncated=sum(i['truncated'] for i in pool),rounds_with_omission=sum(bool(i['missing']) for i in pool),
            rounds_with_truncation=sum(bool(i['truncated']) for i in pool))
    b.check(sum(compare['v070'][k] for k in ('kept','missing'))==sum(compare['v080'][k] for k in ('kept','missing')),
            'comparison denominator mismatch')
    b.save(run/'comparison.json',dict(same_old_packets=compare,
        note='Old visible events vs frozen v080 projection on the same turns, irrespective of v080 trigger.'))
    summary=dict(status='offline_only',model_calls=0,tokens=0,actual_cost_cny=0,
        formal_reserved=len(held),reserved_sessions=len(set(map(session,held))),
        pilot=len(cases),sessions=len(set(map(session,selected))),overlap=0,
        sources=dict(Counter(r['source'] for r in cases)),strata=dict(Counter(r['stratum'] for r in cases)),
        local_packets=len(ready),eligible_sources=dict(Counter(r['source'] for r in ready)),
        eligible_strata=dict(Counter(r['stratum'] for r in ready)),holds=dict(Counter(r['hold'] for r in cases if 'hold' in r)),
        paired_tools=sum(r['audit']['pairs'] for r in ready),implicit=sum(r['audit']['implicit'] for r in ready),
        future_available=sum(r['available_later_turns']>0 for r in ready),
        value_inputs=totals['value'],evidence_inputs_before_claims=totals['evidence'],
        max_input_before_claims=max(max(r['input_estimate'].values()) for r in ready),
        over_32k=sum(max(r['input_estimate'].values())>32000 for r in ready),
        calibration=calibration,coefficients=weights.tolist(),
        pricing=dict(reference='https://api-docs.deepseek.com/zh-cn/quick_start/pricing/',
                     model=MODEL,uncached_per_million_cny=dict(offpeak=[1,4],peak=[2,8]),gateway_rate='unknown'),
        estimate=budget(len(ready),sum(totals.values())),
        code_hashes={str(p.relative_to(BASE)):b.digest(p.read_bytes()) for p in
            (Path(__file__).resolve(),*PROMPTS.values(),BASE/'diagnose_baseline.py',BASE/'extraction.py',BASE/'trace_batch.py')},
        freeze=PIN,elapsed_seconds=round(time.monotonic()-started,3))
    b.save(run/'summary.json',summary)
    return summary


if __name__=='__main__':
    os.umask(0o077)
    run=RUNS/('review-pilot-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    run.mkdir()
    print(run,flush=True)
    print(dump(prepare(run)['estimate']))
