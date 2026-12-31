"""DSH evaluation on AppWorld tasks (single-pair and multi-pair batch). Offline unless --live."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
from urllib.request import build_opener, ProxyHandler, Request

from . import benchmark as bm, evaluate as ev, runtime

SETUP = runtime.BASE / 'runs/appworld-setup-013'
CONFIG = runtime.CONFIG / 'appworld.json'
VARIANTS_DIR = runtime.BASE / 'variants'
SPLITS = {
    'train': ('train',),
    'dev': ('dev',),
    'train_dev': ('train', 'dev'),
    'test_normal': ('test_normal',),
    'test_challenge': ('test_challenge',),
    'all': ('train', 'dev', 'test_normal', 'test_challenge'),
}
TEST_SPLITS = {'test_normal', 'test_challenge', 'all'}
MANUAL_TOOL_LINE = re.compile(r'^[ \t]*ctx\.tools\.register\(defineExperience\w+Tool\([^)]*\)\)\n?', re.M)


class AppWorldAdapter:
    name = 'AppWorld'
    limit = 30
    hide_manual_tools = True

    def __init__(self, *, allow_test=False, limit=30, variant='v070'):
        self.allow_test = allow_test
        self.limit = limit
        self.variant = variant

    def allowed_task_ids(self):
        splits = ('train', 'dev', 'test_normal', 'test_challenge') if self.allow_test else ('train', 'dev')
        ids = set()
        for split in splits:
            path = SETUP / 'data/datasets' / f'{split}.txt'
            if path.exists():
                ids.update(x.strip() for x in path.read_text().splitlines() if x.strip())
        return ids

    def tasks(self, data):
        allowed = self.allowed_task_ids()
        if set(data) != {'A', 'B'} or not set(data.values()) <= allowed or data['A'] == data['B']:
            raise ValueError('Expected distinct allowed AppWorld task IDs for A and B')
        return data

    def install(self, bundle):
        # Reuse the isolated DSH plugin loader and its host tool dependency.
        # Hide manual experience_* tools in the eval copy so both arms measure pure PEM autonomy.
        shutil.copyfile(runtime.BASE / 'appworld_tool.mjs', bundle / 'tools/appworld_tool.js')
        path = bundle / 'index.js'
        source = path.read_text()
        anchor = 'ctx.tools.register(experiencePing)'
        if source.count(anchor) != 1:
            raise RuntimeError('Unexpected tool registration interface')
        updated = "import { worldTool } from './tools/appworld_tool.js'\n" + source.replace(
            anchor, 'ctx.tools.register(worldTool)', 1
        )
        updated, removed = MANUAL_TOOL_LINE.subn('', updated)
        if removed < 6:
            raise RuntimeError(f'Expected >=6 manual PEM tool registrations, removed {removed}')
        path.write_text(updated)
        if self.variant and self.variant != 'v070':
            vdir = VARIANTS_DIR / self.variant
            if not vdir.is_dir():
                raise ValueError(f'Unknown variant {self.variant!r}: {vdir} not found')
            for src in vdir.rglob('*'):
                if src.is_file():
                    dst = bundle / src.relative_to(vdir)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)

    @contextmanager
    def open(self, lab, name, case):
        # Fresh Python process, clock and DB per arm. No gateway credentials in the worker.
        root = lab / 'worlds' / name
        root.mkdir(parents=True)
        (root / 'data').symlink_to(SETUP / 'data', target_is_directory=True)
        env = dict(
            APPWORLD_ROOT='.',
            APPWORLD_CACHE=str(root / 'cache'),
            HOME=str(root),
            PATH=os.defpath,
            PYTHONUNBUFFERED='1',
            LANG='en_US.UTF-8',
            WORLD_CALL=secrets.token_hex(20),
            WORLD_GRADE=secrets.token_hex(20),
        )
        if self.allow_test:
            env['APPWORLD_ALLOW_TEST'] = '1'
        command = [SETUP / '.venv/bin/python', '-B', runtime.BASE / 'appworld_worker.py', case]
        with (root / 'worker.log').open('w') as log:
            proc = subprocess.Popen(command, env=env, cwd=root, stdout=log, stderr=log)
            try:
                ready = root / 'ready.json'
                until = time.monotonic() + 90
                while not ready.exists():
                    if proc.poll() is not None or time.monotonic() > until:
                        raise RuntimeError(f'AppWorld startup failed, see {root}/worker.log')
                    time.sleep(.1)
                meta = ev.read(ready)
                host = f"http://127.0.0.1:{meta['port']}/"

                def score():
                    req = Request(host + env['WORLD_GRADE'], data=b'{}')
                    with build_opener(ProxyHandler({})).open(req, timeout=90) as response:
                        return json.load(response)

                yield dict(
                    id=case,
                    category='appworld',
                    files={},
                    query=meta['instruction'],
                    permission_mode='read-only',
                    tools=[],
                    gold=None,
                    grade_mode='appworld',
                    world_url=host + env['WORLD_CALL'],
                    initial_state=meta['initial_state'],
                    score_state=score,
                    limit=self.limit,
                )
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def discover_pairs(split='train', *, max_ref_calls=None, difficulties=None, order='stratified', offset=0, limit=None):
    if split not in SPLITS:
        raise ValueError(f'Unknown split {split!r}; choose from {sorted(SPLITS)}')
    tasks_dir = SETUP / 'data/tasks'
    items = []
    for sub in SPLITS[split]:
        ids = [x.strip() for x in (SETUP / 'data/datasets' / f'{sub}.txt').read_text().splitlines() if x.strip()]
        by_scen = defaultdict(list)
        for tid in ids:
            by_scen[tid.split('_')[0]].append(tid)
        for scen, tids in sorted(by_scen.items()):
            if len(tids) < 2:
                continue
            tids = sorted(tids)
            a_id = tids[0]
            b_id = tids[2] if scen == '302c169' and len(tids) > 2 else tids[1]
            tdir = tasks_dir / a_id
            meta_path = tdir / 'ground_truth/metadata.json'
            meta = ev.read(meta_path) if meta_path.exists() else {}
            apps_path = tdir / 'ground_truth/required_apps.json'
            apps = sorted(ev.read(apps_path)) if apps_path.exists() else []
            ref_calls = meta.get('num_api_calls')
            difficulty = meta.get('difficulty')
            if max_ref_calls is not None and (ref_calls is None or ref_calls > max_ref_calls):
                continue
            if difficulties and difficulty not in difficulties:
                continue
            items.append(dict(
                pair_id=scen,
                split=sub,
                A=a_id,
                B=b_id,
                difficulty=difficulty,
                apps=apps,
                ref_calls=ref_calls,
            ))

    if order == 'id':
        items.sort(key=lambda x: (x['split'], x['pair_id']))
    elif order == 'calls':
        items.sort(key=lambda x: (x['ref_calls'] if x['ref_calls'] is not None else 10**9, x['pair_id']))
    elif order == 'stratified':
        buckets = defaultdict(list)
        for row in sorted(items, key=lambda x: (x['ref_calls'] if x['ref_calls'] is not None else 10**9, x['pair_id'])):
            buckets[(row['difficulty'], tuple(row['apps']))].append(row)
        keys = sorted(buckets.keys(), key=lambda k: (k[0] if k[0] is not None else 99, k[1]))
        ordered = []
        while any(buckets[k] for k in keys):
            for k in keys:
                if buckets[k]:
                    ordered.append(buckets[k].pop(0))
        items = ordered
    else:
        raise ValueError(f'Unknown order {order!r}')

    sliced = items[offset:]
    if limit is not None:
        sliced = sliced[:limit]
    return sliced


def _mean(vals):
    clean = [v for v in vals if v is not None]
    return round(sum(clean) / len(clean), 4) if clean and len(clean) == len(vals) else None


def _summarize_group(entries):
    outcomes = Counter(e['outcome'] for e in entries)
    off = {}
    on = {}
    delta = {}
    n = len(entries)
    off['successes'] = sum(1 for e in entries if e['b_off_correct'])
    on['successes'] = sum(1 for e in entries if e['b_on_correct'])
    off['success_rate'] = round(off['successes'] / n, 4) if n else None
    on['success_rate'] = round(on['successes'] / n, 4) if n else None
    delta['success_rate'] = round(on['success_rate'] - off['success_rate'], 4) if n else None
    for col in ev.COLUMNS:
        off[col] = _mean([e['b_off'][col] for e in entries]) if n else None
        on[col] = _mean([e['b_on'][col] for e in entries]) if n else None
        delta[col] = _mean([e['delta'][col] for e in entries]) if n else None
    return dict(count=n, outcomes=dict(outcomes), OFF=off, ON=on, delta=delta)


def pair_record(meta, report):
    rows = report.get('cases', {})
    a = rows.get('A', {})
    off = rows.get('B_OFF', {})
    on = rows.get('B_ON', {})
    pair = report.get('comparison', {}).get('pairs', {}).get('B', {})
    frozen = report.get('frozen', {})
    on_mem = on.get('memory') or {}
    on_searches = on_mem.get('searches') or []
    a_checks = a.get('checks') or {}
    off_checks = off.get('checks') or {}
    on_checks = on.get('checks') or {}
    return dict(
        pair_id=meta['pair_id'],
        split=meta.get('split'),
        difficulty=meta.get('difficulty'),
        apps=meta.get('apps', []),
        ref_calls=meta.get('ref_calls'),
        A=meta['A'],
        B=meta['B'],
        status=report.get('status'),
        valid=bool(pair.get('valid')),
        outcome=pair.get('outcome', 'unknown'),
        delta=pair.get('delta') or {k: None for k in ev.COLUMNS},
        sequence_changed=pair.get('sequence_changed'),
        regression=pair.get('regression'),
        a_completed=a.get('status') == 'completed',
        a_correct=a.get('correct'),
        a_checks=f"{a_checks.get('passed')}/{a_checks.get('total')}" if 'total' in a_checks else None,
        a_signals=a.get('signals', []),
        a_extraction_calls=(a.get('sidecar') or {}).get('extraction_calls', 0),
        a_written=frozen.get('count', 0),
        a_active=frozen.get('active', 0),
        a_tokens=a.get('tokens'),
        a_known_tokens=a.get('known_tokens', 0),
        a_token_breakdown=a.get('token_breakdown', {}),
        a_requests=a.get('requests', 0),
        a_elapsed_ms=a.get('elapsed_ms'),
        b_off_correct=off.get('correct'),
        b_off_checks=f"{off_checks.get('passed')}/{off_checks.get('total')}" if 'total' in off_checks else None,
        b_off={k: off.get(k) for k in ev.COLUMNS},
        b_off_requests=off.get('requests', 0),
        b_off_known_tokens=off.get('known_tokens', 0),
        b_on_correct=on.get('correct'),
        b_on_checks=f"{on_checks.get('passed')}/{on_checks.get('total')}" if 'total' in on_checks else None,
        b_on={k: on.get(k) for k in ev.COLUMNS},
        b_on_requests=on.get('requests', 0),
        b_on_known_tokens=on.get('known_tokens', 0),
        b_on_token_breakdown=on.get('token_breakdown', {}),
        b_on_searched=bool(on_searches),
        b_on_candidates=sum(len(s.get('candidates') or []) for s in on_searches),
        b_on_selected=len(on_mem.get('selected') or []),
        b_on_injected=on_mem.get('injected'),
        b_on_rerank_calls=(on.get('sidecar') or {}).get('rerank_calls', 0),
        requests=report.get('requests', 0),
        paid_requests=report.get('paid_requests', 0),
        known_tokens=report.get('known_tokens', 0),
        missing_usage=report.get('missing_usage', 0),
        elapsed_seconds=report.get('elapsed_seconds', 0.0),
        anomalies=report.get('anomalies', {}),
    )


def _int(x):
    return x if isinstance(x, (int, float)) else 0


def aggregate_batch(manifest, pair_reports, pair_errors, started_wall=None):
    entries = []
    for meta in manifest['pairs']:
        pid = meta['pair_id']
        if pid in pair_reports:
            entries.append(pair_record(meta, pair_reports[pid]))
    valid_entries = [e for e in entries if e['valid']]
    injected_valid = [e for e in valid_entries if e['b_on_injected'] is True]
    not_injected_valid = [e for e in valid_entries if e['b_on_injected'] is not True]
    both_pass_valid = [e for e in valid_entries if e['outcome'] == 'both_pass']

    outcomes = Counter(e['outcome'] for e in entries)
    funnel = dict(
        completed_pairs=len(entries),
        a_completed=sum(1 for e in entries if e['a_completed']),
        a_correct=sum(1 for e in entries if e['a_correct'] is True),
        a_skip_boundary=sum(1 for e in entries if 'boundary' in (e['a_signals'] or [])),
        a_extraction_called=sum(1 for e in entries if (e['a_extraction_calls'] or 0) > 0),
        a_written_pairs=sum(1 for e in entries if (e['a_written'] or 0) > 0),
        a_active_pairs=sum(1 for e in entries if (e['a_active'] or 0) > 0),
        a_total_items=sum(e['a_written'] or 0 for e in entries),
        a_total_active=sum(e['a_active'] or 0 for e in entries),
        b_on_searched=sum(1 for e in entries if e['b_on_searched']),
        b_on_candidates_pairs=sum(1 for e in entries if (e['b_on_candidates'] or 0) > 0),
        b_on_rerank_pairs=sum(1 for e in entries if (e['b_on_rerank_calls'] or 0) > 0),
        b_on_selected_pairs=sum(1 for e in entries if (e['b_on_selected'] or 0) > 0),
        b_on_injected_pairs=sum(1 for e in entries if e['b_on_injected'] is True),
    )

    learning_cost = dict(
        pairs=len(entries),
        requests=sum(_int(e['a_requests']) for e in entries),
        known_tokens=sum(_int(e['a_known_tokens']) for e in entries),
        main_tokens=sum(_int((e['a_token_breakdown'] or {}).get('main')) for e in entries),
        extraction_tokens=sum(_int((e['a_token_breakdown'] or {}).get('extraction')) for e in entries),
        elapsed_ms=round(sum(_int(e['a_elapsed_ms']) for e in entries), 1),
    )
    test_cost = dict(
        OFF=dict(
            requests=sum(_int(e['b_off_requests']) for e in entries),
            known_tokens=sum(_int(e['b_off_known_tokens']) for e in entries),
            elapsed_ms=round(sum(_int((e['b_off'] or {}).get('elapsed_ms')) for e in entries), 1),
        ),
        ON=dict(
            requests=sum(_int(e['b_on_requests']) for e in entries),
            known_tokens=sum(_int(e['b_on_known_tokens']) for e in entries),
            main_tokens=sum(_int((e['b_on_token_breakdown'] or {}).get('main')) for e in entries),
            rerank_tokens=sum(_int((e['b_on_token_breakdown'] or {}).get('rerank')) for e in entries),
            elapsed_ms=round(sum(_int((e['b_on'] or {}).get('elapsed_ms')) for e in entries), 1),
        ),
    )

    anomalies = {}
    for e in entries:
        if e['anomalies']:
            anomalies[e['pair_id']] = e['anomalies']
    for pid, err in pair_errors.items():
        anomalies[pid] = dict(runner=[err])

    planned = len(manifest['pairs'])
    done = len(entries) + len(pair_errors)
    if done < planned:
        status = 'running'
    elif anomalies or len(valid_entries) < planned:
        status = 'complete_with_anomalies'
    else:
        status = 'complete'

    return dict(
        mode=manifest['mode'],
        status=status,
        environment='AppWorld',
        model=manifest['model'],
        dsh=runtime.VERSION,
        variant=manifest.get('variant', 'v070'),
        split=manifest['split'],
        planned=planned,
        completed=len(entries),
        failed_runs=len(pair_errors),
        valid=len(valid_entries),
        invalid=len(entries) - len(valid_entries),
        outcomes=dict(outcomes),
        overall=_summarize_group(valid_entries),
        subgroups=dict(
            injected=_summarize_group(injected_valid),
            not_injected=_summarize_group(not_injected_valid),
            both_pass=_summarize_group(both_pass_valid),
        ),
        funnel=funnel,
        learning_cost=learning_cost,
        test_cost=test_cost,
        requests=sum(_int(e['requests']) for e in entries),
        paid_requests=sum(_int(e['paid_requests']) for e in entries),
        known_tokens=sum(_int(e['known_tokens']) for e in entries),
        missing_usage=sum(_int(e['missing_usage']) for e in entries),
        sum_pair_seconds=round(sum(_int(e['elapsed_seconds']) for e in entries), 3),
        wall_seconds=round(time.monotonic() - started_wall, 3) if started_wall is not None else None,
        anomalies=anomalies,
        pairs=entries,
    )


def render_batch(summary):
    labels = dict(win='ON 独对', loss='OFF 独对', both_pass='均正确', both_fail='均失败', unknown='不可比较')

    def show(x, digits=2):
        if x is None:
            return '未知'
        if isinstance(x, bool):
            return '是' if x else '否'
        if isinstance(x, float):
            return str(round(x, digits))
        return str(x)

    o = summary['overall']
    f = summary['funnel']
    lines = [
        '# PEM AppWorld 批量自主记忆评估',
        '',
        '真实 DSH + 本地脚本模型，仅验证批量流程。' if summary['mode'] == 'mock' else '真实 DSH + 项目模型，AppWorld 批量配对对照。',
        '',
        f"模型 {summary['model']} · 变体 `{summary.get('variant', 'v070')}` · Split `{summary['split']}` · 完成 {summary['completed']}/{summary['planned']} 对（可比 {summary['valid']} 对，异常失败 {summary['failed_runs']} 对）· `{summary['status']}`",
        '',
        '## 汇总结果（可比配对）',
        '',
        f"- 配对胜负：ON 独对 **{o['outcomes'].get('win', 0)}** · OFF 独对 **{o['outcomes'].get('loss', 0)}** · 均正确 **{o['outcomes'].get('both_pass', 0)}** · 均失败 **{o['outcomes'].get('both_fail', 0)}**",
        f"- 官方完全成功率：OFF **{o['OFF']['successes']}/{o['count']}**（{show(o['OFF']['success_rate'], 3)}） → ON **{o['ON']['successes']}/{o['count']}**（{show(o['ON']['success_rate'], 3)}），差值 **{show(o['delta']['success_rate'], 3)}**",
        f"- 平均检查通过率（质量）：OFF {show(o['OFF']['quality'], 3)} → ON {show(o['ON']['quality'], 3)}，差值 {show(o['delta']['quality'], 3)}",
        f"- 效率差值（ON − OFF 均值）：步数 {show(o['delta']['steps'])} · 工具 {show(o['delta']['tool_calls'])} · 错误 {show(o['delta']['tool_errors'])} · 重复错误 {show(o['delta']['repeated_errors'])} · Token {show(o['delta']['tokens'])} · 耗时 {show(o['delta']['elapsed_ms'])} ms",
    ]
    for title, key in [('其中：B_ON 实际注入子集', 'injected'), ('其中：B_ON 未注入子集', 'not_injected'), ('其中：双方均通过子集（纯效率）', 'both_pass')]:
        g = summary['subgroups'][key]
        lines.append(
            f"- {title}（n={g['count']}）：成功率 {show(g['OFF']['success_rate'], 3)} → {show(g['ON']['success_rate'], 3)}，"
            f"工具差 {show(g['delta']['tool_calls'])}，Token 差 {show(g['delta']['tokens'])}，耗时差 {show(g['delta']['elapsed_ms'])} ms"
        )

    lines += [
        '',
        '## 记忆链路漏斗',
        '',
        f"- A 完成 {f['a_completed']}/{f['completed_pairs']}（A 官方全对 {f['a_correct']}）· `skip=boundary` {f['a_skip_boundary']} · 发起提取 {f['a_extraction_called']} · 写入≥1条 {f['a_written_pairs']}（共 {f['a_total_items']} 条）· 冻结 active≥1条 {f['a_active_pairs']}（共 {f['a_total_active']} 条）",
        f"- B_ON 自动检索 {f['b_on_searched']} · 有候选 {f['b_on_candidates_pairs']} · 触发精排 {f['b_on_rerank_pairs']} · 选中 {f['b_on_selected_pairs']} · 确认注入 {f['b_on_injected_pairs']}",
        '',
        '## 成本拆分（A 学习成本单列）',
        '',
        f"- **A 学习合计**：{summary['learning_cost']['requests']} 请求 · {summary['learning_cost']['known_tokens']} Token（主模型 {summary['learning_cost']['main_tokens']} + 提取 {summary['learning_cost']['extraction_tokens']}）· {round(summary['learning_cost']['elapsed_ms']/1000, 2)} s",
        f"- **B_OFF 合计**：{summary['test_cost']['OFF']['requests']} 请求 · {summary['test_cost']['OFF']['known_tokens']} Token · {round(summary['test_cost']['OFF']['elapsed_ms']/1000, 2)} s",
        f"- **B_ON 合计**：{summary['test_cost']['ON']['requests']} 请求 · {summary['test_cost']['ON']['known_tokens']} Token（主模型 {summary['test_cost']['ON']['main_tokens']} + 精排 {summary['test_cost']['ON']['rerank_tokens']}）· {round(summary['test_cost']['ON']['elapsed_ms']/1000, 2)} s",
        f"- **全批合计**：{summary['requests']} 请求（付费 {summary['paid_requests']}）· 已知 {summary['known_tokens']} Token · 缺用量 {summary['missing_usage']} 会话 · 累计对耗时 {summary['sum_pair_seconds']} s",
        '',
        '## 逐对明细',
        '',
        '| 场景 | 难度 | App | A 评分 | A active | B_OFF | B_ON | 注入 | 结果 | 工具差 | 重复错差 | Token 差 | 耗时差(ms) | 异常 |',
        '|---|---:|---|---|---|---|---|---|---|---|---:|---:|---:|---|',
    ]
    for e in summary['pairs']:
        anom = ', '.join(f"{k}:{','.join(v)}" for k, v in (e['anomalies'] or {}).items())
        d = e['delta'] or {}
        lines.append(
            '| ' + ' | '.join([
                f"{e['pair_id']} ({e['A']}→{e['B']})",
                show(e['difficulty']),
                ','.join(e['apps']) or '-',
                show(e['a_checks']),
                show(e['a_active']),
                show(e['b_off_checks']),
                show(e['b_on_checks']),
                show(e['b_on_injected']),
                labels.get(e['outcome'], e['outcome']),
                show(d.get('tool_calls')),
                show(d.get('repeated_errors')),
                show(d.get('tokens')),
                show(d.get('elapsed_ms')),
                anom,
            ]) + ' |'
        )
    if summary['anomalies']:
        lines += ['', '异常汇总 `' + json.dumps(summary['anomalies'], ensure_ascii=False) + '`']
    lines += ['', '所有失败、零收益、未写入与未召回均如实保留。候选、选中与注入分别观测，实际采用与经验质量需另行评审。']
    return '\n'.join(lines) + '\n'


def execute_batch(pairs, provider, mode, *, split='train', allow_test=False, workers=1, limit_per_session=30, variant='v070', resume_dir=None, runner=None):
    if mode not in ('live', 'mock'):
        raise ValueError('Unknown execution mode')
    started = time.monotonic()
    if resume_dir is not None:
        batch_dir = Path(resume_dir)
        manifest = ev.read(batch_dir / 'manifest.json')
        if manifest['mode'] != mode:
            raise ValueError(f"Resume mode mismatch: manifest={manifest['mode']}, requested={mode}")
        pairs = manifest['pairs']
        allow_test = bool(manifest.get('allow_test', False))
        limit_per_session = int(manifest.get('request_limit_per_session', limit_per_session))
        variant = manifest.get('variant', 'v070')
    else:
        if not pairs:
            raise ValueError('No AppWorld pairs selected')
        batch_dir = runtime.BASE / 'runs' / datetime.now(timezone.utc).strftime(f'appworld-batch-{mode}-%Y%m%dT%H%M%S%fZ')
        batch_dir.mkdir(mode=0o700, parents=True)
        manifest = dict(
            mode=mode,
            model=provider['DEEPSEEK_MODEL'],
            dsh=runtime.VERSION,
            variant=variant,
            split=split,
            allow_test=allow_test,
            request_limit_per_session=limit_per_session,
            pairs=pairs,
            manifest_hash=ev.digest(pairs),
        )
        bm.save_json(batch_dir / 'manifest.json', manifest)

    pairs_root = batch_dir / 'pairs'
    pairs_root.mkdir(mode=0o700, parents=True, exist_ok=True)

    pair_reports = {}
    pair_errors = {}
    pending = []
    for meta in pairs:
        pid = meta['pair_id']
        pdir = pairs_root / pid
        sfile = pdir / 'summary.json'
        if sfile.exists():
            saved = ev.read(sfile)
            if saved.get('status') in ('complete', 'complete_with_anomalies'):
                pair_reports[pid] = saved
                continue
            # Preserve partial interrupted output instead of overwriting or mixing.
            quarantine = batch_dir / 'interrupted' / f"{pid}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
            quarantine.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.move(str(pdir), str(quarantine))
        pending.append(meta)

    lock = threading.Lock()

    def persist():
        summary = aggregate_batch(manifest, pair_reports, pair_errors, started_wall=started)
        bm.save_json(batch_dir / 'summary.json', summary)
        (batch_dir / 'report.md').write_text(render_batch(summary))
        return summary

    print(f'batch_dir={batch_dir} planned={len(pairs)} reused={len(pair_reports)} pending={len(pending)} workers={workers}', flush=True)
    summary = persist()
    if not pending:
        return batch_dir, summary

    adapter = AppWorldAdapter(allow_test=allow_test, limit=limit_per_session, variant=variant)

    def run_one(meta):
        pid = meta['pair_id']
        pdir = pairs_root / pid
        data = {'A': meta['A'], 'B': meta['B']}
        if runner is not None:
            _, rep = runner(data, adapter, pdir)
        else:
            _, rep = ev.execute(data, provider, mode, adapter=adapter, lab=pdir)
        return pid, rep

    if workers <= 1:
        for idx, meta in enumerate(pending, 1):
            pid = meta['pair_id']
            print(f"[{idx}/{len(pending)}] START {pid} ({meta['A']} -> {meta['B']})", flush=True)
            try:
                _, rep = run_one(meta)
                pair_reports[pid] = rep
            except Exception as exc:
                err = f'{type(exc).__name__}: {exc}'
                pair_errors[pid] = err
                (pairs_root / pid).mkdir(mode=0o700, parents=True, exist_ok=True)
                bm.save_json(pairs_root / pid / 'error.json', dict(pair_id=pid, error=err))
            summary = persist()
            print(f"[{idx}/{len(pending)}] DONE {pid} status={summary['status']} completed={summary['completed']}/{summary['planned']} valid={summary['valid']}", flush=True)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(run_one, meta): meta for meta in pending}
            done_n = 0
            for fut in as_completed(futs):
                meta = futs[fut]
                pid = meta['pair_id']
                done_n += 1
                try:
                    _, rep = fut.result()
                    with lock:
                        pair_reports[pid] = rep
                        summary = persist()
                except Exception as exc:
                    err = f'{type(exc).__name__}: {exc}'
                    with lock:
                        pair_errors[pid] = err
                        (pairs_root / pid).mkdir(mode=0o700, parents=True, exist_ok=True)
                        bm.save_json(pairs_root / pid / 'error.json', dict(pair_id=pid, error=err))
                        summary = persist()
                print(f"[{done_n}/{len(pending)}] DONE {pid} status={summary['status']} completed={summary['completed']}/{summary['planned']} valid={summary['valid']}", flush=True)

    return batch_dir, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--pair', default='pilot')
    parser.add_argument('--batch', action='store_true', help='run multi-pair AppWorld batch evaluation')
    parser.add_argument('--split', default='train', choices=sorted(SPLITS))
    parser.add_argument('--limit', type=int, default=None)
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--max-ref-calls', type=int, default=None)
    parser.add_argument('--difficulty', default=None, help='comma-separated difficulties, e.g. 1,2')
    parser.add_argument('--order', default='stratified', choices=('stratified', 'id', 'calls'))
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--request-limit', type=int, default=30)
    parser.add_argument('--variant', default='v070')
    parser.add_argument('--resume', type=Path, default=None)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)

    if args.batch or args.resume is not None:
        diffs = {int(x) for x in args.difficulty.split(',') if x.strip()} if args.difficulty else None
        pairs = [] if args.resume is not None else discover_pairs(
            args.split,
            max_ref_calls=args.max_ref_calls,
            difficulties=diffs,
            order=args.order,
            offset=args.offset,
            limit=args.limit,
        )
        if args.dry_run:
            if args.resume is not None:
                manifest = ev.read(args.resume / 'manifest.json')
                pairs = manifest['pairs']
            by_diff = Counter(p['difficulty'] for p in pairs)
            by_split = Counter(p['split'] for p in pairs)
            print(f"DRY RUN: {len(pairs)} pairs | splits={dict(by_split)} | diffs={dict(sorted(by_diff.items()))}")
            for i, p in enumerate(pairs, 1):
                print(f"  {i:2d}. {p['pair_id']} [{p['split']} d={p['difficulty']} ref_calls={p['ref_calls']} apps={p['apps']}]: {p['A']} -> {p['B']}")
            return
        allow_test = args.split in TEST_SPLITS
        if args.live:
            batch_dir, summary = execute_batch(
                pairs,
                runtime.provider(),
                'live',
                split=args.split,
                allow_test=allow_test,
                workers=args.workers,
                limit_per_session=args.request_limit,
                variant=args.variant,
                resume_dir=args.resume,
            )
        else:
            from .tests.appworld_mock import offline_batch
            batch_dir, summary = offline_batch(pairs, split=args.split, allow_test=allow_test, workers=args.workers, variant=args.variant, resume_dir=args.resume)
        print(summary['status'], batch_dir / 'report.md')
        return

    data = ev.read(CONFIG)[args.pair]
    adapter = AppWorldAdapter(limit=args.request_limit, variant=args.variant)
    if args.live:
        lab, report = ev.execute(data, runtime.provider(), 'live', adapter=adapter)
    else:
        from .tests.appworld_mock import offline
        lab, report = offline(data, adapter)
    print(report['status'], lab / 'report.md')
    if report['anomalies']:
        raise SystemExit(report['anomalies'])
    if not args.live and not all(r['correct'] for r in report['cases'].values()):
        raise SystemExit('Scripted alarm smoke test failed. See report and worlds/*/score.json.')


if __name__ == '__main__':
    main()
