"""E2-05 独立召回样本筛选

Only 'run' submits the two approved screening jobs. No automatic retries."""
import argparse
import json
import os
import time

from experiments.extraction import pilot
from experiments.extraction import review_v1
from experiments.extraction.batch_v4 import MODEL, config, digest, read
from experiments.extraction.pilot import BASE, check, dump
from experiments.retrieval.transfer02_screen import RULE

ROOT = BASE/'runs/transfer02-screen/20261225T072937171837Z'
OUT = ROOT/'review-05-17'
APPROVED = {
    5: ([23], '287dd2bf2b8184439cc45a47877d6f688565266e4310447512ffb5fe539fc518'),
    17: ([23,5], 'd1983d15772646e1730995aba1f3b6df69188a07d2b43a29f31591fc35fc24b6'),
}
OPTIONS = dict(project=('likely','different','unknown'), user_link=('explicit_hint','unknown'),
               duplicate=('yes','no','unknown'), procedure=('supported','suggested','unknown'),
               applicable=('yes','no','unknown'))


def jobs():
    check(config()==read(BASE/'runs/transfer01/plan.json')['config'], 'Configuration changed')
    result = {}
    for t,(sources,expected) in APPROVED.items():
        raw = (ROOT/f'{t:02}.txt').read_bytes()
        check(digest(raw)==expected, 'Frozen input changed')
        task = raw.decode()
        check(task.startswith(RULE), 'Rubric changed')
        data = json.loads(task[len(RULE):])
        check(data['target']['index']==t and [s['index'] for s in data['sources']]==sources,
              'Pair mismatch')
        result[t] = dict(task=task,run=ROOT.name,target=t,first=data['target']['first']['id'],
                         refs={s['index']:{e['id'] for e in s['events']} for s in data['sources']})
    return result


def validate(response, job):
    rows = json.loads(pilot.response_text(response))['pairs']
    check(isinstance(rows,list) and len(rows)==len(job['refs']), 'Wrong pair count')
    seen = set()
    for row in rows:
        s = row['source']
        check(type(s) is int and s in job['refs'] and s not in seen, 'Unknown or repeated source')
        seen.add(s)
        check(type(row['target']) is int and row['target']==job['target']
              and row['target_id']==job['first'], 'Wrong target reference')
        for name, allowed in OPTIONS.items():
            check(row[name] in allowed, 'Invalid '+name)
        refs = row['source_ids']
        check(isinstance(refs,list) and len(refs)==len(set(refs)) and set(refs)<=job['refs'][s],
              'Invalid source evidence')
        check(refs or all(row[k]=='unknown' for k in OPTIONS), 'Missing evidence')
        check(isinstance(row['reason'],str) and row['reason'].strip(), 'Missing reason')
    return rows


REPAIR = OUT/'offline-05.json'
NEXT = OUT/'remaining-17'


def repair05(tasks):
    summary = read(OUT/'summary.json')
    meta = summary['groups']['5']
    check(summary['submissions']==1 and set(summary['groups'])=={'5'}
          and meta['status']=='invalid' and meta['input_sha256']==APPROVED[5][1]
          and not (OUT/'17').exists(), 'Unexpected submission history')
    raw = (OUT/'05/response.json').read_bytes()
    sha = digest(raw)
    check(sha=='2ac378222e056f7d9ce1e8926b2f9b2d6b1e9fb057665842db62f800eeaa0908',
          'Unexpected response')
    response = json.loads(raw)
    data = json.loads(pilot.response_text(response))
    row, = data['pairs']
    check((row['source'],row['target'])==(0,0) and list(tasks[5]['refs'])==[23]
          and row['source_ids'] and row['target_id']==tasks[5]['first'], 'Ambiguous mapping')
    row.update(source=23,target=5)
    response['final'][0]['text']=json.dumps(data)
    result=dict(status='offline_repaired',original_sha256=sha,original_ids=[0,0],
                pairs=validate(response,tasks[5]),model_calls=0,llm_tokens=0)
    if not REPAIR.exists():
        dump(REPAIR,result)
    check(read(REPAIR)==result,'Repair changed')


def remaining(tasks):
    repair05(tasks)
    task=tasks[17]['task']
    example=task.splitlines()[2]
    check(example.startswith('{"pairs":') and task.count(example)==1,'Unexpected prompt')
    schema=json.loads(example)
    template=schema['pairs'][0]
    schema['pairs']=[dict(template,source=s,target=17,target_id=tasks[17]['first']) for s in (23,5)]
    rule='必须输出以下两条记录，保留给定的 source、target 和 target_id。source_ids 只能引用对应来源的事件。\n'
    revised=task.replace(example,rule+json.dumps(schema,ensure_ascii=False))
    check(revised.splitlines()[-1]==task.splitlines()[-1],'Payload changed')
    return {17:dict(tasks[17],task=revised)}


def run(tasks, env, out):
    if out==NEXT:
        check(tasks==remaining(jobs()), 'Unexpected continuation')
    else:
        check(tuple(tasks)==tuple(APPROVED), 'Unexpected job list')
    # Atomic reservation: even an interrupted batch cannot be resubmitted.
    out.mkdir(exist_ok=False)
    start = time.monotonic()
    stats = dict(status='incomplete', submissions=0, recorded_tokens=0, missing_usage=[],
                 groups={}, pairs=[], estimated_tokens=4600 if out==NEXT else 8350)
    if out==NEXT:
        (out/'prompt.txt').write_text(tasks[17]['task'],encoding='utf-8')
    try:
        for t, job in tasks.items():
            folder = out/f'{t:02}'
            print(f"评审目标 {t}，来源 {list(job['refs'])}",flush=True)
            stats['submissions'] += 1
            try:
                review_v1.submit(folder,job,env,validate,stop_on_invalid=True)
            finally:
                meta = read(folder/'meta.json') if (folder/'meta.json').exists() else dict(status='interrupted')
                stats['groups'][t] = meta
                usage = read(folder/'response.json')['usage'] if (folder/'response.json').exists() else []
                totals = [u.get('totalTokens') for u in usage if isinstance(u,dict)]
                known = [v for v in totals if type(v) is int and v>=0]
                if not usage or len(known)!=len(usage):
                    stats['missing_usage'].append(t)
                stats['recorded_tokens'] += sum(known)
            if meta['status']!='checked':
                raise SystemExit('评审未通过，已停止，请保留目录，无需重试。')
            stats['pairs'].extend(read(folder/'reviews.json'))
        stats['status']='checked'
    finally:
        stats['seconds']=round(time.monotonic()-start,3)
        dump(out/'summary.json',stats)
    total=sum(len(j['refs']) for j in tasks.values())
    print(f"E2-05 初筛完成，结构校验通过 {len(stats['pairs'])}/{total}，已记录 {stats['recorded_tokens']} Token。")
    if stats['missing_usage']:
        print('部分用量缺失，请以摘要为准。')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['check','run','prepare17','run17'])
    args=parser.parse_args()
    tasks=jobs()
    out=OUT
    if args.action in ('prepare17','run17'):
        tasks=remaining(tasks)
        out=NEXT
    print('结果目录',out,flush=True)
    if out.exists():
        raise SystemExit('已存在评审目录，未重复调用。')
    env=pilot.headless_env()
    check(env['DEEPSEEK_MODEL']==MODEL and os.access(pilot.DSH,os.X_OK),'Check DSH installation or model')
    print(f'输入核验通过，目标 {list(tasks)}。',flush=True)
    if args.action in ('run','run17'):
        run(tasks,env,out)
