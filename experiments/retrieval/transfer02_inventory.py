"""E2-05 独立召回样本筛选

Read only catalog metadata and initial requests. No DSH and no new labels."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
import argparse
import json
import re
import time

from experiments.extraction import batch_v4 as b
from experiments.extraction import pilot
from experiments.common import trace_io
from experiments.extraction.pilot import BASE, check, dump
from experiments.extraction.batch_v4 import read


def key(q):
    return re.sub(r'\s+', '', q.casefold())


def inventory(root):
    raw = (BASE/'datasets/pilot01/index.json').read_bytes()
    check(b.digest(raw)==b.INDEX_HASH, 'Frozen index changed')
    idx = json.loads(raw)
    catalog = list(pilot.catalog(root))
    by_id = {(x['harness'],x['session_id']):x for x in catalog}
    check(all(by_id.get((x['harness'],x['session_id']))==x for x in idx), 'Source changed')
    sessions = read(BASE/'runs/transfer01/plan.json')['sessions']
    pi = {x['session_id'] for x in idx if x['harness']=='pi'}
    check(pi=={s['session'] for s in sessions.values()}, 'Pi plan mismatch')
    cutoff = max(s['end'] for s in sessions.values())
    staged = Counter()
    for folder in (root/'pi-web').glob('_upload_staging_*'):
        for path in folder.glob('2026*.jsonl'):
            with path.open() as f:
                sid = json.loads(f.readline())['id']
            staged['known' if sid in pi else 'unknown'] += 1
    used = {m['session'] for _,m in b.history()}
    groups = defaultdict(list)
    counts, flags = Counter(), Counter()
    for i,x in enumerate(idx):
        h = x['harness']
        if h=='pi' or x['session_id'] in used:
            continue
        counts[h]+=1
        if h!='claude_code':
            continue
        rows = [json.loads(line) for line in (root/x['source']).open()]
        events = trace_io.load_trace(root,x)['events']
        u = next((e for e in events if e['role']=='user'),None)
        if not u:
            flags['missing_user']+=1
            continue
        first = rows[int(u['id'][1:].split('.')[0])-1]
        dirs = {r['cwd'] for r in rows if r.get('cwd')}
        if not first.get('cwd') or not first.get('timestamp'):
            flags['missing_metadata']+=1
            continue
        start = datetime.fromisoformat(first['timestamp'].replace('Z','+00:00'))
        end = max(datetime.fromisoformat(r['timestamp'].replace('Z','+00:00')) for r in rows if r.get('timestamp'))
        groups[first['cwd']].append((start,end,i,key(u['text']),len(dirs)))
        flags['multi_cwd' if len(dirs)>1 else 'single_cwd']+=1
    pairs = []
    for group in groups.values():
        group.sort()
        for j,(start,end,i,q,n) in enumerate(group):
            for _,prev,k,other,m in group[:j]:
                same = q==other
                near = not same and SequenceMatcher(None,other,q,autojunk=False).ratio()>=.85
                pairs.append(dict(source=k,target=i,ordered=prev<start,exact=same,near=near,
                                  both_single_cwd=n==m==1))
    review = BASE/'runs/transfer01/relevance-v1/10'
    labels = read(review/'reviews.json')
    available = {r['target']:r['available'] for r in read(BASE/'runs/transfer01/ranking.json')}
    check(len(labels)==5 and all(available[r['target']]==21 for r in labels),'Cost reference changed')
    tokens = sum(u['totalTokens'] for u in read(review/'response.json')['usage'])
    return dict(frozen=len(idx), catalog_additions=len(catalog)-len(idx), pi_roles=Counter(
        s['role'] for s in sessions.values()), pi_cutoff=cutoff, staging_copies=staged,
        unused_non_pi=counts, claude_initial_dirs=len(groups), claude_flags=flags,
        claude_dates=[f(d[0] for g in groups.values() for d in g).date().isoformat() for f in (min,max)],
        pairs=pairs, clean_pair_targets=sorted({p['target'] for p in pairs if p['ordered'] and
          p['both_single_cwd'] and not p['exact'] and not p['near']}),
        cost_reference=dict(requests=5,memories=21,tokens=tokens,estimated_tokens_per_20=4*tokens))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    start=time.monotonic()
    result=inventory(parser.parse_args().root)
    result.update(seconds=round(time.monotonic()-start,3),model_calls=0,llm_tokens=0)
    out=BASE/'runs/transfer02-inventory'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out.mkdir(parents=True)
    dump(out/'summary.json',result)
    print(out)
    print(json.dumps(result))
