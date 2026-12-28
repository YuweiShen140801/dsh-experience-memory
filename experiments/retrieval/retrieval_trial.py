"""E2-02 阈值与 IDF 对照

Compare keyword retrieval and time-local IDF against frozen DSH judgments."""
import json
import subprocess

from experiments.retrieval import transfer_eval as e
from experiments.extraction.pilot import check
from experiments.extraction.batch_v4 import read
from experiments.common.paths import BASE

GRID=[0,.005,.01,.02,.03,.04,.05,.075,.1,.15,.2,.25,.3,.4,.5]


def load():
    jobs,ranks=e.prepare()
    sessions=read(e.t.OUT/'plan.json')['sessions']
    manifest=read(e.ROOT/'manifest.json')
    labels={}
    cases=[]
    by_id={r['target']:r for r in ranks}
    for n,job in jobs.items():
        check(e.digest(json.dumps(job,sort_keys=True).encode())==manifest[str(n)],'Changed input')
        for x in e.validate(read(e.ROOT/f'{n:02}'/'response.json'),job):
            labels[x['target']]=x
        memory=json.loads(job['task'].splitlines()[-1])['memory']
        items=[dict(**memory[k],itemId=i,workspaceId='transfer01',state='probation',
                    updatedAt=sessions[i.split('.')[0]]['end']) for k,i in job['codes'].items()]
        for target in job['queries'].values():
            s=sessions[str(target)]
            cases.append(dict(target=target,start=s['start'],query=s['query'],items=items,top=by_id[target]['top']))
    check(len(labels)==len(cases)==65,'Incomplete replay')
    cases.sort(key=lambda c:c['start'])
    proc=subprocess.run(['node',str(BASE/'retrieval/retrieval_trial.mjs')],input=json.dumps(cases),text=True,
                        capture_output=True,check=True)
    return [{**x,**labels[x['target']]} for x in json.loads(proc.stdout) if not labels[x['target']]['unclear']]


def score(rows,mode,t):
    returned=hit=wrong=risk=0
    positives=sum(bool(r['useful']) for r in rows)
    good=[]
    for r in rows:
        ids={i for i,s in r[mode] if s>=t}
        overlap=ids.intersection(r['useful'])
        if overlap: good.append(r['target'])
        returned+=len(ids)
        hit+=len(overlap)
        wrong+=bool(ids) and not r['useful']
        risk+=bool(ids.intersection(r['risk']))
    return dict(mode=mode,threshold=t,returned=returned,hits=len(good),positive=positives,
                precision=hit/returned if returned else None,negative=len(rows)-positives,
                false_returns=wrong,risk=risk,targets=good)


def run():
    rows=load()
    check(len(rows)==60,'Unexpected sample size')
    table=[score(rows,m,t) for m in ('original','idf') for t in GRID]
    check((table[0]['returned'],table[0]['hits'],table[0]['false_returns'])==(119,6,44),'Baseline mismatch')
    # Select using early requests only, keeping all baseline hits. Prefer smaller cutoffs on ties.
    train,test=rows[:40],rows[40:]
    splits=[]
    for m in ('original','idf'):
        early=[score(train,m,t) for t in GRID]
        best=min((a for a in early if a['hits']==early[0]['hits']),key=lambda a:a['returned'])
        splits.append(dict(train=best,test=score(test,m,best['threshold']),baseline=score(test,m,0)))
    out=dict(grid=table,chronological=splits)
    path=BASE/'reports/retrieval/transfer01-threshold-idf.json'
    if path.exists():
        check(read(path)==out,'Prior trial differs')
    else:
        e.dump(path,out)
    for x in table:
        print(*(x[k] for k in ('mode','threshold','returned','hits','false_returns','risk','targets')))
    print(splits)


if __name__=='__main__':
    run()
