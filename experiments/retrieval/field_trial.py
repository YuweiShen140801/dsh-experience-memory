"""E2-04 检索字段消融

Field ablation on frozen E2-01 judgments. No inference or writes to PEM."""
import json
import subprocess
import time
from datetime import datetime, timezone

from experiments.extraction.pilot import dump
from experiments.retrieval.retrieval_trial import BASE, check, score
from experiments.retrieval.semantic_trial import inputs


def rank(records, texts, rows):
    cases = [dict(target=r['target'], start=r['start'], ids=r['ids'], original=r['original'],
                  query=texts[f"q{r['target']}"]) for r in rows]
    proc = subprocess.run(['node', str(BASE/'retrieval/field_trial.mjs')],
                          input=json.dumps(dict(records=records, cases=cases)), text=True,
                          capture_output=True, check=True, timeout=60)
    return json.loads(proc.stdout)


def evaluate(rows, raw):
    valid, misses = [], []
    check(len(raw['output']) == len(rows), 'Missing ranks')
    modes = list(raw['output'][0]['ranks'])
    check(len(modes)==11 and 'original' in modes, 'Expected 11 field sets')
    for row, item in zip(rows, raw['output']):
        check(row['target']==item['target'] and list(item['ranks'])==modes, 'Ranking mismatch')
        if row['unclear']:
            continue
        valid.append({**row, **{m:pairs[:3] for m,pairs in item['ranks'].items()}})
        for m,pairs in item['ranks'].items():
            for key in row['useful']:
                pos, value = next(((j,s) for j,(i,s) in enumerate(pairs,1) if i==key), (None,0))
                reason = ('no_overlap' if not pos else 'outside_top3' if pos>3
                          else 'below_threshold' if value<.02 else None)
                if reason:
                    misses.append(dict(target=row['target'], memory=key, mode=m, rank=pos,
                                       score=value, reason=reason))
    comparison, table = {}, []
    for split, subset in [('all',valid), ('first40',valid[:40]), ('last20',valid[40:])]:
        comparison[split] = {m:[score(subset,m,t) for t in (0,.02)] for m in modes}
    for m in modes:
        unfiltered, result = comparison['all'][m]
        base = comparison['all']['original'][1]
        tail = comparison['last20'][m][1]
        expected = set(base['targets'])
        found = set(result['targets'])
        table.append(dict(mode=m, hits=result['hits'], ungated_hits=unfiltered['hits'],
                          lost=sorted(expected-found), gained=sorted(found-expected),
                          false_returns=result['false_returns'], risk=result['risk'],
                          precision=round(result['precision'],4) if result['precision'] is not None else None,
                          tail_hits=tail['hits'], tail_false_returns=tail['false_returns']))
    return comparison, table, misses


def main():
    start = time.monotonic()
    out = BASE/'runs'/'fields01'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out.mkdir(parents=True)
    print('结果目录', out, flush=True)
    stats = dict(status='failed', model_calls=0, llm_tokens=0, top_k=3, threshold=.02,
                 normalization='divide by retained weight sum')
    try:
        records = {}
        texts, rows = inputs(records)
        raw = rank(records,texts,rows)
        dump(out/'rankings.json',raw)
        comparison, table, misses = evaluate(rows,raw)
        dump(out/'comparison.json',comparison)
        dump(out/'anomalies.json',misses)
        stats.update(status='ok', cases=len(rows), memories=len(records),
                     excluded=[r['target'] for r in rows if r['unclear']], metrics=table,
                     baseline_misses=[m for m in misses if m['mode']=='original'])
    except Exception as exc:
        if isinstance(exc,subprocess.CalledProcessError):
            (out/'node.log').write_text(exc.stderr or '')
        stats['error'] = f'{type(exc).__name__}: {exc}'[:300]
        raise SystemExit('未通过，请保留目录，无需重试。'+stats['error'])
    finally:
        stats['seconds'] = round(time.monotonic()-start,3)
        dump(out/'summary.json',stats)
    print('E2-04 检索字段消融完成，已保存 11 组结果及漏检原因。')


if __name__ == '__main__':
    main()
