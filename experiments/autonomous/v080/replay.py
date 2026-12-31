"""python3 -B -m experiments.autonomous.v080.replay (offline, frozen inputs only)."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time

from .. import baseline as b
from .capture import Window, capture, project_events, dump, PASS, FAIL
from .lifecycle import legacy, typed_verdict

AUDIT = b.LAB.parent/'diag-v070-20261230/audit_samples'
HERE = Path(__file__).parent
GRID = [(limit, enabled) for limit in range(1,6) for enabled in (False,True)]


def windows():
    return {(limit,enabled):Window() for limit,enabled in GRID}


def method_funnel(events):
    """Cumulative ceilings under the original role and output heuristics, never proof."""
    events = list(events)
    changes = [e for e in events if e['role']=='change']
    steps = [e['step'] for e in changes if e['ok']]
    checks = [e for e in events if e['role']=='check' and steps and e['step']>min(steps)]
    explicit = [e for e in checks if e['ok'] and not e['implicit']]
    full = [e for e in explicit if not e.get('truncated')]
    return dict(change=bool(changes), success=bool(steps), later_check=bool(checks),
                explicit_success=bool(explicit), complete=bool(full),
                pass_text=any(PASS.search(e['output']) and not FAIL.search(e['output']) for e in full))


def p2(key, turn):
    folder = b.LAB/'live'/key
    body, result = (b.read(folder/f) for f in ('input.json','result.json'))
    b.check(result['key']==key and b.digest(b.encode(body).encode())==result['input_hash'], 'input drift')
    d = result['decision']
    row = dict(key=key, decision=d, applied=result['applied'], old=result.get('trust','none'))
    if d not in ('add','merge','supersede'):
        return dict(row, new='not_scored', reason=d)
    answer = b.read(folder/'response.json')
    b.check(answer['finish']=='stop', 'incomplete proposal')
    proposal = json.loads(answer['content'].strip().removeprefix('```json').removeprefix('```').removesuffix('```'))
    b.check(proposal['action']==d,'proposal drift')
    packet = json.loads(body['messages'][1]['content'])
    ids = {e['id'] for e in packet['evidence']}
    raw = list(project_events(turn))
    meta = {e['id']:{f:e[f] for f in ('role','tool','step','implicit','ok')}
            for e in raw if e['id'] in ids}
    state, reason = legacy(proposal,packet,meta)
    # Optional diagnostic: could the observed failure alone or a later check be bound?
    # This never grants trust to a v0.7 instruction or invents a quote.
    cited = [e for e in packet['evidence'] if e['id'] in proposal.get('refs',[]) and 'tool' in e]
    checks = [e for e in cited if meta.get(e['id'],{}).get('role')=='check' and e['ok']
              and not e['truncated'] and not meta[e['id']]['implicit'] and PASS.search(e['output'])
              and not FAIL.search(e['output'])]
    changes = [e for e in cited if meta.get(e['id'],{}).get('role')=='change' and e['ok']]
    failures = [dict(e, implicit=meta[e['id']]['implicit']) for e in cited
                if not e['ok'] and e['id'] in meta and e['step']==meta[e['id']]['step']
                and e['tool']==meta[e['id']]['tool'] and not meta[e['id']]['ok']]
    fact_only = (proposal.get('kind')=='pitfall' and state!='reject'
                 and typed_verdict('pitfall', {'failure':failures})[0]=='active')
    diagnostic = {}
    if proposal.get('kind')=='method' and state!='reject':
        visible = [dict(e, **meta[e['id']]) for e in packet['evidence'] if e['id'] in meta]
        b.check(all(e['id'] in meta and all(e[k]==meta[e['id']][k] for k in ('step','tool','ok'))
                    for e in packet['evidence'] if 'tool' in e), 'diagnostic alignment')
        diagnostic['funnel'] = dict(cited=method_funnel(e for e in visible if e['id'] in proposal['refs']),
                                    visible=method_funnel(visible), raw=method_funnel(raw))
    return dict(row, new=state, reason=reason, kind=proposal.get('kind'), **diagnostic,
                failure_only_candidate=fact_only,
                later_check_candidate=any(c['step']>a['step'] for a in changes for c in checks))


def walk(manifest, expected):
    p1, proposals = {}, {}
    for entry in manifest:
        sid = entry['source']
        if not expected[sid]:
            continue
        raw = (b.traces.DATA/entry['file']).read_bytes()
        turns, paths, _ = b.traces.normalize(*b.traces.graph(entry['harness'],raw))
        states = {}
        for path in paths:
            branches = windows()
            for i,node in enumerate(path):
                key = sid+'-'+node
                if node in states:
                    prefix,saved = states[node]
                    b.check(prefix==path[:i], 'divergent parent')
                    branches = deepcopy(saved)
                    continue
                if node not in expected[sid]:
                    branches = windows()
                    continue
                t = turns[node]
                old = expected[sid][node]
                captured = capture(t)
                options = [branches[limit,enabled].admit(key,captured,limit,enabled) for limit,enabled in GRID]
                decision, alternative = options[GRID.index((5,True))], options[GRID.index((3,True))]
                states[node] = (path[:i],deepcopy(branches))
                row = dict(key=key, source='pi-web' if entry['harness']=='pi' else 'agent-traces',
                           old=bool(old['requests']), route=old['route'], priority=decision,
                           sequential_priority=alternative, budget_grid=options,
                           new=decision in ('probe','medium','high'))
                if captured:
                    data,signals,_ = captured
                    kept = data['evidence']
                    row.update(signals=sorted(signals), chars=len(dump(data)), counts=data['counts'],
                               selected=[x['id'] for x in kept], retained=dict(Counter(x['role'] for x in kept)),
                               truncated=sum(x['truncated'] for x in kept))
                    row['omitted'] = data['counts'].get('total',0) - len(kept)
                p1[key] = row
                if row['old']:
                    proposals[key] = p2(key,t)
    return p1,proposals


def ratio(a,b):
    return round(a/b,4) if b else None


def trigger_metrics(rows):
    labels = b.read(AUDIT/'p1_trigger_audit.json')
    strata = labels['strict_worth_learning_score2']['per_stratum']
    out = {}
    for version in ('old','new'):
        counts, totals = Counter(),Counter()
        for label in labels['items']:
            row = rows[label['key']]
            b.check(row['old']==label['triggered'], 'label alignment')
            positive = label['worth_score'] == 2
            name = ('tp' if positive else 'fp') if row[version] else ('fn' if positive else 'tn')
            counts[name] += 1
            s = strata[label['stratum']]
            totals[name] += s['pop']/s['sampled']
        tp,fp,fn,tn = (totals[k] for k in ('tp','fp','fn','tn'))
        b.check(abs(sum(totals.values())-len(rows))<0.001,'stratum drift')
        out[version] = dict(sample=dict(counts), weighted_precision=ratio(tp,tp+fp),
                            weighted_recall=ratio(tp,tp+fn), weighted_fpr=ratio(fp,fp+tn))
    return out


def capture_stats(rows):
    data = [r for r in rows if 'counts' in r]
    coverage = {}
    for role in ('change','check'):
        total = sum(r['counts'].get(role,0) for r in data)
        kept = sum(r['retained'].get(role,0) for r in data)
        coverage[role] = dict(kept=kept,total=total,rate=ratio(kept,total))
    return dict(n=len(rows), captured=len(data), old=sum(r['old'] for r in rows),
                new=sum(r['new'] for r in rows), priority=dict(Counter(r['priority'] for r in rows)),
                signals=dict(Counter(s for r in data for s in r['signals'])),
                new_only=sum(r['new'] and not r['old'] for r in rows),
                old_only=sum(r['old'] and not r['new'] for r in rows),
                coverage=coverage, max_chars=max((r['chars'] for r in data),default=0),
                max_events=max((len(r['selected']) for r in data),default=0))


def batch_cap(rows, limit):
    # Secondary retrospective analysis only. No label, outcome or model input.
    rank = {'high':0, 'probe':1, 'medium':2}
    eligible = [r for r in rows.values() if r['new']]
    ordered = sorted(eligible, key=lambda r: (rank[r['priority']], b.digest(('budget:'+r['key']).encode())))
    selected = {r['key'] for r in ordered[:limit]}
    return {k:dict(row, new=k in selected) for k,row in rows.items()}


def compare(p1,p2rows):
    rows = list(p1.values())
    p1report = {'all':capture_stats(rows),'audit76':trigger_metrics(p1),
                'overflow':capture_stats([r for r in rows if r['route']=='trace_overflow'])}
    for label in ('pi-web','agent-traces'):
        p1report[label] = capture_stats([r for r in rows if r['source']==label])
    a = p1report['audit76']
    p1report['direction_pass'] = (p1report['all']['new']<=386
        and a['new']['weighted_recall']>a['old']['weighted_recall']
        and a['new']['weighted_fpr']<a['old']['weighted_fpr'])
    constrained = {k:dict(r, new=r['sequential_priority'] in ('high','medium','probe'),
                          priority=r['sequential_priority']) for k,r in p1.items()}
    p1report['exploratory_sequential'] = dict(all=capture_stats(list(constrained.values())),
                                            audit76=trigger_metrics(constrained)['new'])
    p1report['sensitivity'] = []
    for idx,(limit,enabled) in enumerate(GRID):
        variant = {k:dict(r, new=r['budget_grid'][idx] in ('high','medium','probe')) for k,r in p1.items()}
        p1report['sensitivity'].append(dict(ordinary_limit=limit, probes=enabled,
            n=sum(r['new'] for r in variant.values()), **trigger_metrics(variant)['new']))
    limited = batch_cap(p1,386)
    p1report['exploratory_batch_limit'] = dict(n=sum(r['new'] for r in limited.values()),
        audit76=trigger_metrics(limited)['new'])
    for key,r in p1.items():
        r['exploratory_selected'] = limited[key]['new']
    records = list(p2rows.values())
    sample = b.read(AUDIT/'p3_quality_audit.json')['items']
    quality = {}
    for version in ('old','new'):
        active = [x for x in sample if p2rows[x['key']][version]=='active']
        good = sum(x['verdict']=='effective_high' for x in active)
        quality[version] = dict(active=len(active), high=good, fraction=ratio(good,len(active)))
    rejected = b.read(AUDIT/'p2_rejected48_audit.json')['items']
    b.check(all(p2rows[x['key']]['applied']=='none' for x in rejected),'rejection alignment')
    report = dict(n=len(records), original=dict(Counter(r['decision'] for r in records)),
                  states=dict(Counter(r['new'] for r in records)),
                  transitions=dict(Counter(r['old']+'->'+r['new'] for r in records if r['new']!='not_scored')),
                  reasons=dict(Counter(r['reason'] for r in records if r['new']!='not_scored')),
                  checks_without_target=sum(r.get('later_check_candidate',False) for r in records),
                  isolated_failure_candidates=sum(r.get('failure_only_candidate',False) for r in records),
                  paired_quality50_unweighted=quality,
                  high_value_retention_pass=quality['new']['high']>=quality['old']['high'],
                  eligible_after_p1=sum(p1[r['key']]['new'] for r in records if r['new']!='not_scored'),
                  rejected48=dict(Counter(x['judgment']+'->'+p2rows[x['key']]['new'] for x in rejected)))
    report['by_kind'] = {kind:dict(Counter(r['reason'] for r in records if r.get('kind')==kind))
                         for kind in sorted({r['kind'] for r in records if 'kind' in r})}
    methods = [r['funnel'] for r in records if 'funnel' in r]
    report['method_funnel'] = {scope:dict(n=len(methods), **{
        field:sum(m[scope][field] for m in methods) for field in method_funnel([])})
        for scope in ('cited','visible','raw')}
    report['paired_high'] = [dict(key=x['key'], **{k:p2rows[x['key']][k]
        for k in ('old','new','kind','reason')}) for x in sample
        if x['verdict']=='effective_high' and p2rows[x['key']]['old']=='active']
    return p1report,report


def main():
    start = time.monotonic()
    os.umask(0o077)
    manifest,expected = b.inputs(b.LAB)
    p1,p2rows = walk(manifest,expected)
    b.check(len(p1)==sum(map(len, expected.values()))==585, 'turn coverage')
    b.check(set(p2rows)==set(b.read(b.LAB/'plan.json')['keys']) and len(p2rows)==386, 'call coverage')
    p1report,p2report = compare(p1,p2rows)
    old = b.read(b.LAB/'live/summary.json')
    b.check(p2report['original']==old['decisions'] and p2report['states']['not_scored']==196, 'decision drift')
    run = b.LAB.parent/('v080-offline-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    run.mkdir()
    for name,values in [('capture',p1),('validation',p2rows)]:
        (run/(name+'.jsonl')).write_text(''.join(dump(r)+'\n' for r in values.values()))
    b.save(run/'anomalies.json',dict(blocked=[k for k,r in p1.items() if r['priority']=='blocked'],
            failed_or_incomplete=[k for k,r in p2rows.items() if r['new']=='not_scored' and r['decision']!='skip'],
            rejected=[k for k,r in p2rows.items() if r['new']=='reject']))
    report = dict(p1=p1report,p2=p2report, baseline=b.LAB.name, audit=AUDIT.parent.name,
                  source_hashes={p.name:b.digest(p.read_bytes()) for p in sorted(HERE.glob('*')) if p.suffix in ('.md','.py')},
                  model_calls=0, tokens=0, elapsed_seconds=round(time.monotonic()-start,3))
    b.save(run/'summary.json',report)
    print(run)
    print(dump(dict(frozen=p1report['all']['new'], direction_pass=p1report['direction_pass'],
                    sequential=p1report['exploratory_sequential'], states=p2report['states'])))


if __name__=='__main__':
    main()
