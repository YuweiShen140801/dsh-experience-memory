"""E2-03 语义与混合召回

E2-01 corpus, offline only. Run with python3 -B -m experiments.retrieval.semantic_trial."""
import json
import re
import subprocess
import time
from datetime import datetime, timezone

import numpy as np
from experiments.retrieval.retrieval_trial import BASE, check, e, read, score
from experiments.extraction.pilot import dump

FIELDS = ('title', 'when', 'content', 'preconditions', 'expectedEffect')
ROOT = BASE / 'runs' / 'semantic01'
WIDTH = 96


def flatten(value):
    if isinstance(value, list):
        return ' '.join(map(flatten, value))
    return str(value or '')


def inputs(records=None):
    # prepare verifies the isolated workspace replay against frozen top-3 ranks.
    jobs, ranks = e.prepare()
    sessions = read(e.t.OUT / 'plan.json')['sessions']
    manifest = read(e.ROOT / 'manifest.json')
    top = {r['target']: r['top'] for r in ranks}
    texts, rows = {}, []
    for n, job in jobs.items():
        check(e.digest(json.dumps(job, sort_keys=True).encode()) == manifest[str(n)], 'Changed job')
        memory = json.loads(job['task'].splitlines()[-1])['memory']
        ids = sorted(job['codes'].values())
        for code, key in job['codes'].items():
            if records is not None:
                records[key] = dict(memory[code], itemId=key, state='probation', workspaceId='transfer01',
                                    updatedAt=sessions[key.split('.')[0]]['end'])
            texts[key] = ' '.join(flatten(memory[code].get(f)) for f in FIELDS).strip()
        for label in e.validate(read(e.ROOT / f'{n:02}' / 'response.json'), job):
            t = label['target']
            s = sessions[str(t)]
            check(all(sessions[i.split('.')[0]]['end'] < s['start'] for i in ids), 'Future memory')
            check(all(i in ids for i, _ in top[t]), 'Unexpected keyword ID')
            texts[f'q{t}'] = s['query'].strip()
            rows.append(dict(target=t, start=s['start'], ids=ids, original=top[t],
                             **{k: label[k] for k in ('useful','risk','unclear')}))
    rows.sort(key=lambda r: r['start'])
    check(len(rows) == len({r['target'] for r in rows}) == 65 and len(texts) == 86, 'Input count')
    valid = [r for r in rows if not r['unclear']]
    check(len(valid) == 60, 'Label count')
    grid = read(BASE / 'reports/retrieval/transfer01-threshold-idf.json')['grid']
    for threshold in (0, .02):
        check(score(valid, 'original', threshold) in grid, 'Baseline drift')
    return texts, rows


def normalize(v):
    norm = np.linalg.norm(v)
    check(np.isfinite(norm) and norm > 0, 'Invalid vector')
    return v / norm


def encode(texts, out, stats):
    parts, index, groups = [], {}, {}
    for key, text in texts.items():
        check(bool(text), f'Empty input {key}')
        groups[key] = []
        for start in range(0, len(text), WIDTH):
            part = text[start:start+WIDTH].strip()
            if part:
                if part not in index:
                    index[part] = len(parts)
                    parts.append(part)
                groups[key].append(index[part])
    dump(out / 'segments.json', dict(groups=groups, hashes=[e.digest(x.encode()) for x in parts]))
    stats.update(texts=len(texts), unique_segments=len(parts), segment_chars=WIDTH,
                 split_ids=[k for k,g in groups.items() if len(g)>1],
                 no_han=[k for k,v in texts.items() if not re.search(r'[一-鿿]',v)])
    cmd = ['swift','-module-cache-path', str(BASE/'runs'/'swift-module-cache'), str(BASE/'retrieval/semantic_encoder.swift')]
    with (out/'encoder.json').open('xb') as raw, (out/'swift.log').open('xb') as log:
        subprocess.run(cmd, input=json.dumps(parts,ensure_ascii=False).encode(),
                       stdout=raw, stderr=log, check=True, timeout=300)
    data = read(out/'encoder.json')
    vectors = data['vectors']
    stats.update(local_calls=len(vectors), revision=data['revision'], dimension=data['dimension'])
    check(len(vectors)==len(parts), 'Segment count')
    bad = [i for i,v in enumerate(vectors) if not v or len(v)!=data['dimension']
           or not np.isfinite(v).all() or not np.linalg.norm(v)]
    stats['failed_segments'] = bad
    check(not bad, 'Invalid segments, see summary.json')
    unit = np.array([normalize(v) for v in vectors])
    return {k: normalize(np.average(unit[g], axis=0, weights=[len(parts[i]) for i in g]))
            for k,g in groups.items()}


def rank(row, vec):
    q = vec[f"q{row['target']}"]
    boost = dict(row['original'])
    pairs = [(i, float(q @ vec[i])) for i in row['ids']]
    # Equal weight cosine and frozen keyword score (zero outside keyword top 3).
    for name, values in [('semantic', pairs),
                         ('hybrid', [(i,(s+boost.get(i,0))/2) for i,s in pairs])]:
        row[name] = sorted(values, key=lambda x: (-x[1],x[0]))[:3]


def calibrate(train, mode):
    # Highest cutoff retaining every training hit. No hits => no calibration.
    return min((s for r in train for i,s in r[mode] if i in r['useful']), default=-2.0)


def compare(rows):
    valid = [r for r in rows if not r['unclear']]
    settings = {'A': ('original',0), 'B': ('original',.02)}
    for name, mode in [('C','semantic'),('D','hybrid')]:
        settings[name] = (mode,calibrate(valid[:40],mode))
    results = {}
    for split, subset in [('all',valid),('first40',valid[:40]),('last20',valid[40:])]:
        results[split] = {k:score(subset,m,t) for k,(m,t) in settings.items()}
        results[split]['ungated'] = {m:score(subset,m,-2) for m in ('semantic','hybrid')}
    anomalies = []
    for r in valid:
        for k,(m,t) in settings.items():
            ids = {i for i,s in r[m] if s>=t}
            if (r['useful'] and not ids.intersection(r['useful'])) or ids.intersection(r['risk']) or (ids and not r['useful']):
                anomalies.append(dict(target=r['target'], group=k, missed=sorted(set(r['useful'])-ids),
                                      risk=sorted(ids.intersection(r['risk'])), false_return=not r['useful']))
    return results, anomalies


def main():
    start = time.monotonic()
    out = ROOT / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out.mkdir(parents=True)
    print('结果目录', out, flush=True)
    stats = dict(status='failed', paid_calls=0, llm_tokens=0, local_calls=None)
    try:
        texts, rows = inputs()
        print('冻结数据核验通过，正在本地编码…', flush=True)
        vec = encode(texts,out,stats)
        for row in rows:
            rank(row,vec)
        dump(out/'rankings.json',rows)
        results, anomalies = compare(rows)
        dump(out/'comparison.json',results)
        dump(out/'anomalies.json',anomalies)
        stats.update(status='ok', excluded=[r['target'] for r in rows if r['unclear']],
                     metrics={s:{k:{f:v[f] for f in ('hits','positive','precision','false_returns','negative','risk','threshold')}
                                 for k,v in d.items() if k!='ungated'} for s,d in results.items() if s!='first40'})
    except Exception as exc:
        stats['error'] = f'{type(exc).__name__}: {exc}'[:300]
        raise SystemExit('未通过，请保留目录，无需重试。'+stats['error'])
    finally:
        stats['seconds'] = round(time.monotonic()-start,3)
        dump(out/'summary.json',stats)
    print('E2-03 语义与混合召回完成，已保存 summary.json、comparison.json 和异常清单。')


if __name__ == '__main__':
    main()
