"""Run only synthetic P2 cases, with optional parity check of two local historical replays."""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import chain
import json
import os
from pathlib import Path
import time

from .. import baseline as b
from ..tests.v080_cases import cli_scenarios, scenarios
from .binding import EvidenceLedger
from .capture import dump


def score(case):
    name,domain,family,steps,expected,index = case
    ledger = EvidenceLedger()
    trace = []
    for task,turn,proposal in steps:
        before = [(i.trust,i.version,len(i.history)) for i in ledger.items.values()]
        state,reason = ledger.consume(task,turn,proposal)
        items = list(ledger.items.values())
        after = [(i.trust,i.version,len(i.history)) for i in items]
        trace.append(dict(state=state,reason=reason,items=after))
    # Include extra transitions on unrelated items, even when the return value looks correct.
    changed = [j for j,end in enumerate(after) if j<len(before) and before[j]!=end
               or j>=len(before) and end[0] in ('active','disabled')]
    activated = [j for j in changed if after[j][0]=='active']
    expected_changes = [] if index is None else [index]
    passed = (state in ('observe','reject') if expected=='blocked' else state==expected)
    if len(steps)>1:
        passed &= len(after)==len(before)
    passed &= (changed==expected_changes and all(after[j][0]==expected for j in changed))
    if len(steps)>1:
        passed &= all(x['state'] in (('observe','active') if step[2] is not None
                      else ('abstain','disabled')) for step,x in zip(steps[:-1],trace[:-1]))
        passed &= len(before)==sum(p is not None for _,_,p in steps[:-1])
        if family in ('later','background'):
            passed &= bool(before) and before[0]==('observe',1,0)
        if expected=='active':
            passed &= index<len(before) and before[index]==('observe',1,0)
        if expected=='disabled':
            passed &= index<len(before) and before[index][0]=='active'
        if expected=='duplicate':
            passed &= trace[-2]['state']=='disabled'
    return dict(id=f'{domain}/{family}/{name}',family=family,expected=expected,index=index,
                state=state,changed=changed,passed=passed,
                correct_activation=int(expected=='active' and index in activated),
                false_activation=sum(expected!='active' or j!=index for j in activated),
                missed_activation=int(expected=='active' and index not in activated),
                wrong_attribution=sum(j!=index for j in changed if len(steps)>1),
                trace=trace,history=[i.history for i in items])


def metrics(rows):
    counts = {key:sum(r[key] for r in rows) for key in
              ('passed','correct_activation','false_activation','missed_activation','wrong_attribution')}
    return dict(n=len(rows),**counts,expected_active=sum(r['expected']=='active' for r in rows),
                expected_abstain=sum(r['expected']=='abstain' for r in rows),
                correct_abstain=sum(r['expected']=='abstain' and r['passed'] for r in rows),
                states=dict(Counter(r['state'] for r in rows)))


def compare(previous,current):
    def load(name):
        folder = b.LAB.parent/name
        report = b.read(folder/'summary.json')
        with (folder/'validation.jsonl').open() as f:
            rows = [json.loads(line) for line in f]
        b.check(len(rows)==len({r['key'] for r in rows})==386,'incomplete archive')
        return report,{r['key']:r for r in rows}
    old,a = load(previous)
    new,c = load(current)
    b.check(a.keys()==c.keys() and all(r.items()<=c[k].items() for k,r in a.items()),'legacy drift')
    b.check(old['p1']==new['p1'] and old['p2'].items()<=new['p2'].items(),'summary drift')
    tools = Counter()
    for k,r in c.items():
        if 'funnel' in r:
            body = b.read(b.LAB/'live'/k/'input.json')
            evidence = json.loads(body['messages'][1]['content'])['evidence']
            tools.update(e['tool'] for e in evidence if 'tool' in e)
    return dict(previous=previous,current=current,unchanged=len(a),methods_visible_tools=dict(tools),
                **{k:new['p2'][k] for k in ('method_funnel','by_kind','paired_high','states')})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--compare',nargs=2,metavar=('PREVIOUS','CURRENT'))
    args = parser.parse_args()
    start = time.monotonic()
    os.umask(0o077)
    run = b.LAB.parent/('v080-p2-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    run.mkdir()
    print(run,flush=True)
    groups = defaultdict(list)
    rows = []
    with (run/'synthetic.jsonl').open('w') as raw,(run/'results.jsonl').open('w') as results:
        for case in chain(scenarios(),cli_scenarios(run)):
            row = score(case)
            raw.write(dump(dict(id=row['id'],events=[(asdict(t),r,p) for t,r,p in case[3]]))+'\n')
            results.write(dump(row)+'\n')
            rows.append(row)
            groups[row['family']].append(row)
    b.check(len({r['id'] for r in rows})==len(rows),'duplicate case')
    failures = [r['id'] for r in rows if not r['passed']]
    b.save(run/'anomalies.json',failures)
    if args.compare:
        b.save(run/'comparison.json',compare(*args.compare))
    files = [*Path(__file__).parent.glob('*.py'),*Path(__file__).parents[1].glob('tests/*v080*.py')]
    summary = dict(all=metrics(rows),groups={k:metrics(v) for k,v in groups.items()},
                   model_calls=0,tokens=0,elapsed_seconds=round(time.monotonic()-start,3),
                   source_hashes={p.name:b.digest(p.read_bytes()) for p in files})
    b.save(run/'summary.json',summary)
    print(dump(summary['all']))
    if failures:
        raise SystemExit(failures)


if __name__=='__main__':
    main()
