"""Stage 1 offline replay & Stage 2 live extraction replay on archived AppWorld A trajectories.

Never modifies formal plugin/ or original batch files. Offline by default (0 paid calls).
Pass --live ONLY after user confirms budget (~10 extraction requests total).
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import appworld_eval as aw, benchmark as bm, evaluate as ev, native_pilot as native, runtime

DEFAULT_SOURCE = runtime.BASE / 'runs/appworld-batch-live-20261230T083632482319Z'
BRIDGE = runtime.BASE / 'replay_extract.mjs'
LEAK_RE = re.compile(r'(?:ref:[0-9a-f]{12}:\d+|[\w.+-]+@[\w.-]+\.[a-z]{2,})', re.I)


def stage_variant(root, variant):
    dst = root / f'bundle_{variant}'
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    bundle = native.stage(dst)
    if variant != 'v070':
        vdir = aw.VARIANTS_DIR / variant
        for src in vdir.rglob('*'):
            if src.is_file():
                target = bundle / src.relative_to(vdir)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
    return bundle


def call_bridge(payload):
    proc = subprocess.run(
        ['node', str(BRIDGE)],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def load_archived_pair(source_dir, meta):
    pid = meta['pair_id']
    pdir = source_dir / 'pairs' / pid
    a_events = [json.loads(ln) for ln in (pdir / 'A/events.jsonl').read_text().splitlines() if ln.strip()]
    a_ready = ev.read(pdir / 'worlds/A/ready.json')
    answer = ''
    for e in reversed(a_events):
        if e.get('type') in ('final', 'text') and e.get('text'):
            answer = e['text']
            break
    b_ready_path = pdir / 'worlds/B_ON/ready.json'
    if not b_ready_path.exists():
        b_ready_path = pdir / 'worlds/B_OFF/ready.json'
    b_query = ev.read(b_ready_path)['instruction'] if b_ready_path.exists() else ''

    b_errors = []
    for arm in ('B_OFF', 'B_ON'):
        ep = pdir / arm / 'events.jsonl'
        if not ep.exists():
            continue
        calls = {}
        for ln in ep.read_text().splitlines():
            if not ln.strip():
                continue
            e = json.loads(ln)
            if e.get('type') == 'tool_call':
                calls[e['callId']] = e
            elif e.get('type') == 'tool_result' and e.get('status') == 'error':
                c = calls.get(e['callId'], {})
                b_errors.append(f"{c.get('tool', 'appworld')}\n{str(e.get('result', ''))[:800]}")

    baseline_summary = ev.read(pdir / 'summary.json')
    return dict(
        pair_id=pid,
        meta=meta,
        a_query=a_ready['instruction'],
        a_events=a_events,
        a_answer=answer,
        b_query=b_query,
        b_errors=b_errors,
        baseline_a=baseline_summary['cases']['A'],
        baseline_frozen=baseline_summary.get('frozen', {}),
    )


def call_chat_completion(provider, system_prompt, user_text, *, max_tokens=4096, timeout=60):
    base = provider['DEEPSEEK_BASE_URL'].rstrip('/')
    url = base if base.endswith('/chat/completions') else f'{base}/chat/completions'
    body = json.dumps({
        'model': provider['DEEPSEEK_MODEL'],
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_text},
        ],
        'max_tokens': max_tokens,
        'stream': False,
    }).encode('utf-8')
    req = Request(
        url,
        data=body,
        headers={
            'Content-Type': 'application/json',
            'Authorization': f"Bearer {provider['DEEPSEEK_API_KEY']}",
        },
        method='POST',
    )
    t0 = time.monotonic()
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
            elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
            data = json.loads(raw)
            choice = (data.get('choices') or [{}])[0]
            msg = choice.get('message') or {}
            usage = data.get('usage') or {}
            return dict(
                ok=True,
                http_status=resp.status,
                finish_reason=choice.get('finish_reason'),
                content=msg.get('content') or '',
                reasoning_chars=len(msg.get('reasoning_content') or ''),
                usage=usage,
                elapsed_ms=elapsed_ms,
                error=None,
            )
    except HTTPError as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        return dict(ok=False, http_status=exc.code, finish_reason=None, content='', reasoning_chars=0, usage={}, elapsed_ms=elapsed_ms, error=f'HTTP {exc.code}')
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        return dict(ok=False, http_status=None, finish_reason=None, content='', reasoning_chars=0, usage={}, elapsed_ms=elapsed_ms, error=f'{type(exc).__name__}: {exc}')


def render_offline_report(summary):
    lines = [
        '# PEM v0.7.0 vs v0.7.1 离线提取结构回放报告',
        '',
        f"源批次 `{summary['source']}` · 样本 {summary['count']} 条真实 A 轨迹 · 付费请求 **0**",
        '',
        '## 汇总对照',
        '',
        f"- `plugin_trace_error`（64 工具上限中止）：v0.7.0 **{summary['v070']['trace_errors']}** → v0.7.1 **{summary['v071']['trace_errors']}**",
        f"- 可进入提取（`route=tools`）：v0.7.0 **{summary['v070']['admitted']}** → v0.7.1 **{summary['v071']['admitted']}**",
        f"- 平均核心非文档成功操作覆盖率（`evidence` 详细证据）：v0.7.0 **{round(summary['v070']['mean_evidence_coverage']*100, 1)}%** → v0.7.1 **{round(summary['v071']['mean_evidence_coverage']*100, 1)}%**",
        f"- 平均核心非文档成功操作覆盖率（`timeline` 全程概览）：v0.7.0 **0.0%** → v0.7.1 **{round(summary['v071']['mean_timeline_coverage']*100, 1)}%**",
        f"- 平均提取输入字符数：v0.7.0 **{summary['v070']['mean_input_chars']}** → v0.7.1 **{summary['v071']['mean_input_chars']}**",
        '',
        '## 逐轨迹对照',
        '',
        '| 场景 | A 工具数 | v070 路由 | v070 核心覆盖 | v070 字符 | v071 路由 | v071 证据覆盖 | v071 概览覆盖 | v071 字符 | v070 实测结果 |',
        '|---|---:|---|---:|---:|---|---:|---:|---:|---|',
    ]
    for row in summary['pairs']:
        v0, v1 = row['v070'], row['v071']
        lines.append(
            f"| {row['pair_id']} | {v1['totalToolCallsSeen']} | {v0['route']} | "
            f"{round(v0['evidenceCoverage']*100)}% ({len(v0['evidenceNonDocOkActions'])}/{len(v0['allNonDocOkActions'])}) | {v0['inputChars']} | "
            f"{v1['route']} | {round(v1['evidenceCoverage']*100)}% ({len(v1['evidenceNonDocOkActions'])}/{len(v1['allNonDocOkActions'])}) | "
            f"{round(v1['timelineCoverage']*100)}% | {v1['inputChars']} | {row['baseline_decision']} |"
        )
    return '\n'.join(lines) + '\n'


def render_live_report(summary):
    lines = [
        '# PEM v0.7.1 阶段 2 真实提取回放报告（10 条归档 A 轨迹）',
        '',
        f"模型 `{summary['model']}` · 源批次 `{summary['source']}` · 请求 {summary['requests']}（成功 {summary['ok_requests']}）· 总 Token {summary['total_tokens']} · 耗时 {summary['elapsed_seconds']} s",
        '',
        '## 关键指标对照（v0.7.0 实测基线 vs v0.7.1 回放）',
        '',
        f"- 写入 `active` `method` 对数：v0.7.0 **0/{summary['count']}** → v0.7.1 **{summary['active_methods']}/{summary['count']}**",
        f"- 写入 `active` 总条数（method + pitfall）：v0.7.0 **{summary['baseline_active']}/{summary['count']}** → v0.7.1 **{summary['active_total']}/{summary['count']}**（另有 observe {summary['observe_total']}、skip {summary['skips']}、无效/截断/错误 {summary['failed_or_invalid']}）",
        f"- 对应真实 B 题面 `pre_task` BM25 粗排命中：v0.7.0 **0/{summary['count']}** → v0.7.1 **{summary['b_pre_task_hits']}/{summary['count']}**",
        f"- 对应真实 B 报错 `on_error` BM25 粗排命中对数：v0.7.1 **{summary['b_on_error_hit_pairs']}/{summary['count']}**",
        f"- 凭据/引用/邮箱泄漏扫描命中数：**{summary['leak_hits']}**",
        '',
        '## 逐条提取结果',
        '',
        '| 场景 | finish | Token | 耗时(ms) | 决策/等级 | B pre_task 命中 | 泄漏 | 提取标题 |',
        '|---|---|---:|---:|---|---|---|---|',
    ]
    for row in summary['pairs']:
        item = row.get('item') or {}
        title = str(item.get('title') or row.get('skip_reason') or row.get('error') or '-').replace('|', '/')
        dec = f"{row['parsed_action']}:{row['parsed_kind']}({row['trust_level']})" if row['validated'] else f"{row['parsed_action'] or 'err'}"
        pt = f"是({row['b_pre_task_score']})" if row['b_pre_task_hit'] else '否'
        lines.append(
            f"| {row['pair_id']} | {row['finish_reason'] or row['error']} | {row['total_tokens']} | {row['elapsed_ms']} | {dec} | {pt} | {'是' if row['leak_matches'] else '否'} | {title} |"
        )
    return '\n'.join(lines) + '\n'


def run_replay(source_dir, *, live=False, variant='v071'):
    source_dir = Path(source_dir)
    manifest = ev.read(source_dir / 'manifest.json')
    mode = 'live' if live else 'offline'
    out_dir = runtime.BASE / 'runs' / datetime.now(timezone.utc).strftime(f'replay-{variant}-{mode}-%Y%m%dT%H%M%S%fZ')
    out_dir.mkdir(mode=0o700, parents=True)

    b0 = stage_variant(out_dir, 'v070')
    b1 = stage_variant(out_dir, variant)

    records = [load_archived_pair(source_dir, m) for m in manifest['pairs']]

    if not live:
        rows = []
        for rec in records:
            p0 = call_bridge(dict(cmd='plan', bundleDir=str(b0), events=rec['a_events'], query=rec['a_query'], answer=rec['a_answer']))
            p1 = call_bridge(dict(cmd='plan', bundleDir=str(b1), events=rec['a_events'], query=rec['a_query'], answer=rec['a_answer']))
            base_dec = (rec['baseline_a'].get('sidecar') or {}).get('extraction_decisions') or []
            dec_str = f"{base_dec[0]['action']}:{base_dec[0].get('kind') or 'skip'}" if base_dec else 'none'
            rows.append(dict(
                pair_id=rec['pair_id'],
                baseline_decision=dec_str,
                v070={k: p0[k] for k in ('route', 'skipReason', 'traceError', 'totalToolCallsSeen', 'evidenceCount', 'timelineCount', 'inputChars', 'allNonDocOkActions', 'evidenceNonDocOkActions', 'evidenceCoverage')},
                v071={k: p1[k] for k in ('route', 'skipReason', 'traceError', 'totalToolCallsSeen', 'evidenceCount', 'timelineCount', 'inputChars', 'allNonDocOkActions', 'evidenceNonDocOkActions', 'timelineNonDocOkActions', 'evidenceCoverage', 'timelineCoverage')},
            ))
        summary = dict(
            mode='offline',
            variant=variant,
            source=source_dir.name,
            count=len(rows),
            paid_requests=0,
            v070=dict(
                trace_errors=sum(1 for r in rows if r['v070']['traceError']),
                admitted=sum(1 for r in rows if r['v070']['route'] == 'tools'),
                mean_evidence_coverage=round(sum(r['v070']['evidenceCoverage'] for r in rows) / len(rows), 4),
                mean_input_chars=round(sum(r['v070']['inputChars'] for r in rows) / len(rows)),
            ),
            v071=dict(
                trace_errors=sum(1 for r in rows if r['v071']['traceError']),
                admitted=sum(1 for r in rows if r['v071']['route'] == 'tools'),
                mean_evidence_coverage=round(sum(r['v071']['evidenceCoverage'] for r in rows) / len(rows), 4),
                mean_timeline_coverage=round(sum(r['v071']['timelineCoverage'] for r in rows) / len(rows), 4),
                mean_input_chars=round(sum(r['v071']['inputChars'] for r in rows) / len(rows)),
            ),
            pairs=rows,
        )
        bm.save_json(out_dir / 'summary.json', summary)
        (out_dir / 'report.md').write_text(render_offline_report(summary))
        return out_dir, summary

    provider = runtime.provider()
    started = time.monotonic()
    rows = []
    for idx, rec in enumerate(records, 1):
        pid = rec['pair_id']
        pdir = out_dir / 'pairs' / pid
        pdir.mkdir(mode=0o700, parents=True)
        plan = call_bridge(dict(cmd='plan', bundleDir=str(b1), events=rec['a_events'], query=rec['a_query'], answer=rec['a_answer']))
        bm.save_json(pdir / 'packet.json', plan['packet'])
        if plan['route'] != 'tools':
            row = dict(
                pair_id=pid, ok=True, finish_reason=None, error=f"skipped:{plan['route']}",
                total_tokens=0, prompt_tokens=0, completion_tokens=0, elapsed_ms=0.0,
                parsed_action='skip', parsed_kind=None, skip_reason=plan['skipReason'],
                validated=False, trust_level=None, origin=None, item=None,
                b_pre_task_hit=False, b_pre_task_score=0, b_on_error_hits=0, leak_matches=[],
            )
            rows.append(row)
            continue
        print(f'[{idx}/{len(records)}] Extracting {pid} ({plan["inputChars"]} chars)...', flush=True)
        resp = call_chat_completion(provider, plan['systemInstruction'], plan['payloadText'])
        bm.save_json(pdir / 'response.json', resp)
        val = call_bridge(dict(
            cmd='validate_and_recall',
            bundleDir=str(b1),
            packet=plan['packet'],
            rawText=resp['content'] if resp['ok'] and resp['finish_reason'] == 'stop' else '',
            bQuery=rec['b_query'],
            bErrors=rec['b_errors'],
        ))
        item = val['item']
        if item:
            bm.save_json(pdir / 'item.json', item)
        leaks = LEAK_RE.findall(json.dumps(item, ensure_ascii=False)) if item else []
        usage = resp.get('usage') or {}
        row = dict(
            pair_id=pid,
            ok=resp['ok'],
            http_status=resp['http_status'],
            finish_reason=resp['finish_reason'],
            error=resp['error'] or val['parseError'],
            prompt_tokens=usage.get('prompt_tokens') or 0,
            completion_tokens=usage.get('completion_tokens') or 0,
            total_tokens=usage.get('total_tokens') or 0,
            elapsed_ms=resp['elapsed_ms'],
            parsed_action=val['parsedAction'],
            parsed_kind=val['parsedKind'],
            skip_reason=val['skipReason'],
            validated=val['validated'],
            trust_level=val['trustLevel'],
            origin=val['origin'],
            item=item,
            b_pre_task_hit=bool(val['preTask']),
            b_pre_task_score=val['preTask'][0]['score'] if val['preTask'] else 0,
            b_pre_task_tokens=val['preTask'][0]['matchedTokens'] if val['preTask'] else [],
            b_on_error_hits=val['onErrorHits'],
            b_on_error_total=val['onErrorTotal'],
            leak_matches=leaks,
        )
        rows.append(row)
        print(f"  -> finish={row['finish_reason']} tok={row['total_tokens']} valid={row['validated']} origin={row['origin']} pre_task={row['b_pre_task_hit']}", flush=True)

    summary = dict(
        mode='live',
        variant=variant,
        model=provider['DEEPSEEK_MODEL'],
        source=source_dir.name,
        count=len(rows),
        requests=sum(1 for r in rows if r['elapsed_ms'] > 0),
        ok_requests=sum(1 for r in rows if r['ok'] and r['finish_reason'] == 'stop'),
        total_tokens=sum(r['total_tokens'] for r in rows),
        prompt_tokens=sum(r['prompt_tokens'] for r in rows),
        completion_tokens=sum(r['completion_tokens'] for r in rows),
        elapsed_seconds=round(time.monotonic() - started, 3),
        baseline_active=sum(1 for rec in records if (rec['baseline_frozen'].get('active') or 0) > 0),
        active_methods=sum(1 for r in rows if r['trust_level'] == 'active' and r['origin'] == 'tool_method'),
        active_pitfalls=sum(1 for r in rows if r['trust_level'] == 'active' and r['origin'] == 'tool_pitfall'),
        active_total=sum(1 for r in rows if r['trust_level'] == 'active'),
        observe_total=sum(1 for r in rows if r['trust_level'] == 'observe'),
        skips=sum(1 for r in rows if r['parsed_action'] == 'skip'),
        failed_or_invalid=sum(1 for r in rows if not r['validated'] and r['parsed_action'] != 'skip'),
        b_pre_task_hits=sum(1 for r in rows if r['b_pre_task_hit']),
        b_on_error_hit_pairs=sum(1 for r in rows if r['b_on_error_hits'] > 0),
        leak_hits=sum(1 for r in rows if r['leak_matches']),
        pairs=rows,
    )
    bm.save_json(out_dir / 'summary.json', summary)
    (out_dir / 'report.md').write_text(render_live_report(summary))
    return out_dir, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--variant', default='v071')
    parser.add_argument('--live', action='store_true', help='send 10 real extraction calls (paid)')
    args = parser.parse_args()
    os.umask(0o077)
    out_dir, summary = run_replay(args.source, live=args.live, variant=args.variant)
    print(out_dir / 'report.md')
    print(json.dumps({k: v for k, v in summary.items() if k != 'pairs'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
