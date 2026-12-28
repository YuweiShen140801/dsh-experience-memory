"""E2-06 主动召回

Local DSH v4 metrics. Never submit tasks or copy transcripts into reports."""
from collections import Counter
from compression import zstd
import json
from pathlib import Path
import sys

from experiments.retrieval.natural01 import BASE, REPORT, check, m, sha


def audit(arm):
    check(arm in ('A','P'),'Unknown arm')
    plan=json.loads(REPORT.read_text())
    name='natural01_'+arm
    root=BASE/'runs/pagination'/name/'T'
    # Historical DSH sessions retain the absolute workspace path at execution.
    original=BASE.parent/'pem-m0/runs'/name/'T'
    check(sha((root/'issues.py').read_bytes())==plan['launcher_sha256'],'Fixture changed')
    score=m.grade(root)
    matches=[]
    for path in (Path.home()/'.dsh/sessions').glob(f'*-{name}-T--/*/session.v4.jsonl.zstd'):
        with zstd.open(path,'rt') as stream:
            rows=[json.loads(line) for line in stream]
        if not rows or rows[0].get('cwd') not in {str(root), str(original)}:
            continue
        prompts=[''.join(p['text'] for p in r['data']['content'] if p['type']=='text').strip()
                 for r in rows if r['type']=='user/message' and r['data']['source']['kind']=='user']
        if prompts==[plan['task']]:
            matches.append(rows)
    check(len(matches)==1,f'Expected one exact task session, found {len(matches)}')
    rows=matches[0]
    def events(kind):
        return [r['data'] for r in rows if r['type']==kind]
    starts=[r['time'] for r in rows if r['type']=='turn/start']
    ends=[r['time'] for r in rows if r['type']=='turn/end']
    check(len(starts)==len(ends)==1,'Incomplete or multiple turns')
    headers=[d['header'] for d in events('request/header')]
    check(headers and all('tools' in h for h in headers),'Missing tool inventory')
    tools={t['name'] for h in headers for t in h['tools'] if t['name'].startswith('experience_')}
    calls=events('tool/call')
    counts=Counter(d['name'] for d in calls)
    usage=Counter()
    for d in events('assistant/message'):
        usage.update(d['usage'])
    protocol=dict(arm=arm,exact_prompt=True,fresh=not rows[0].get('isSeeded',True),
        standard=rows[0]['agentPreset']=='standard',
        model_ok=all(h['config'].get('model')=='deepseek-flash' and
                     h['config'].get('reasoningEffort')=='high' for h in headers),
        pem_tools=sorted(tools),pem_expected=(not tools if arm=='A' else
            {'experience_search','experience_get'}<=tools),
        completed=events('turn/end')[0]['reason']['kind']=='completed')
    return dict(score=score,protocol=protocol,session=rows[0]['id'],
                turn_ms=ends[0]-starts[0],steps=len(events('step/start')),
                assistant_messages=len(events('assistant/message')),tool_calls=counts,
                usage=usage,verification='requires separate tool evidence check')


if __name__=='__main__':
    result=audit(sys.argv[1])
    out=BASE/'reports/retrieval'/('natural01_'+sys.argv[1])
    out.mkdir(exist_ok=True)
    path=out/'metrics.json'
    if path.exists():
        check(json.loads(path.read_text())==result,'Existing metrics differ')
    else:
        with path.open('x') as f:
            json.dump(result,f,indent=2)
    print(json.dumps(result))
