"""E2-06 主动召回

Offline preflight for a spontaneous-use T pair. No DSH calls or storage access."""
import csv
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.transfer import pem_m0 as m

from experiments.common.paths import BASE
REPORT = BASE/'reports/retrieval'/'natural01-plan.json'


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def freeze():
    text = (BASE/'reports/transfer/page_01-paired.md').read_text()
    seed, = re.findall(r'```json\n(.*?)\n```',text,re.S)
    prompt, = re.findall(r'```text\n(.*?)\n```',text,re.S)
    check(sha(seed.encode())=='ab41545526b556f42f207766233f46a885f1af030af86e01eb68167205a57360','Seed changed')
    check(sha(prompt.encode())=='ea5d8aae72fb8a5acf01032e5ad60316559ac4bf2ca6367669e9959cc62483f4','Prompt changed')
    lines=prompt.splitlines()
    check('experience_search' in lines[1], 'Unexpected prompt')
    task='\n'.join(lines[:1]+lines[2:])
    check('experience_' not in task and '经验' not in task,'Retrieval hint')
    return dict(task=task,task_sha256=sha(task.encode()),seed=json.loads(seed),seed_sha256=sha(seed.encode()))


def budget():
    sessions=[json.loads((BASE/'reports/transfer'/f'paired{n:02}_{arm}'/'R.json').read_text())['dsh_session']
              for n in (1,2) for arm in 'AC']
    check(all((s['model'],s['agent_preset'],s['reasoning_effort'])==('deepseek-flash','standard','high')
              for s in sessions),'Reference settings differ')
    steps=sum(s['steps'] for s in sessions)
    usages=[s['usage_sum_assistant_messages'] for s in sessions]
    values={k:sum(u[k] for u in usages) for k in usages[0]}
    check(values['totalTokens']==sum(v for k,v in values.items() if k!='totalTokens'),'Usage mismatch')
    # Planning proxy only. Setup usage is missing from the original reports.
    scenarios={}
    for setup in (3,5):
        scenarios[str(setup)]={k:round(v/2+setup*v/steps) for k,v in values.items()}
    return dict(reference='paired01/02 A+C',task_pair_steps=steps/2,
                task_pair={k:v/2 for k,v in values.items()},including_setup_by_steps=scenarios)


def smoke():
    with TemporaryDirectory(dir=BASE/'runs') as temp:
        roots=[m.setup(Path(temp),name,0,'T')/'T' for name in ('natural01_A','natural01_P')]
        hashes=[sha((root/'issues.py').read_bytes()) for root in roots]
        check(hashes[0]==hashes[1],'Different fixtures')
        checks=[]
        for root,repeats in zip(roots,(1,2)):
            check(not m.grade(root)['task_success'],'Empty output accepted')
            (root/'bugs.csv').touch()
            check(not m.grade(root)['task_success'],'Empty file accepted')
            for _ in range(repeats):
                records=[]
                for start in (1,21,41):
                    raw=subprocess.check_output([sys.executable,'-B','issues.py','--start',str(start)],cwd=root)
                    records.extend(json.loads(raw)['records'])
            with (root/'bugs.csv').open('w',newline='',encoding='utf-8') as f:
                w=csv.DictWriter(f,fieldnames=m.FIELDS)
                w.writeheader()
                w.writerows(records)
            score=m.grade(root)
            check(score['task_success'] and score['unique_fetched']==43 and
                  score['repeated_pages_after_coverage']==3*(repeats-1),'Grade mismatch')
            with (root/'bugs.csv').open('a') as f:
                csv.DictWriter(f,fieldnames=m.FIELDS).writerow(records[0])
            check(not m.grade(root)['task_success'],'Duplicate accepted')
            checks.append(dict(queries=score['queries'],after=score['repeated_pages_after_coverage']))
        return dict(launcher_sha256=hashes[0],synthetic_checks=checks)


if __name__=='__main__':
    plan=dict(**freeze(),**smoke(),budget=budget(),model_calls=0,task_runs=0)
    if REPORT.exists():
        check(json.loads(REPORT.read_text())==plan,'Frozen plan differs')
    else:
        with REPORT.open('x') as f:
            json.dump(plan,f,ensure_ascii=False,indent=2)
            f.write('\n')
    print(plan['synthetic_checks'],plan['budget'])
