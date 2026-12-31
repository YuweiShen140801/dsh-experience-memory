"""One isolated A → frozen memory → paired B/C/D evaluation, offline by default."""
import argparse
from contextlib import nullcontext
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import time

from . import benchmark as bm, benefit, native_pilot as native, runtime

DEFAULT = runtime.CONFIG / 'eval.json'
ORDER = ('A', 'B_OFF', 'B_ON', 'C_ON', 'C_OFF', 'D_OFF', 'D_ON')
LIMIT = 12
COLUMNS = ('quality','steps','tool_calls','tool_errors','repeated_errors','tokens','elapsed_ms')


def digest(obj):
    return sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def tasks(data):
    if set(data)!=set('ABCD'):
        raise ValueError('Expected one A/B/C/D group')
    result = {}
    for key,case in data.items():
        files,query,gold = case['files'],case['query'],case['gold']
        if not isinstance(query,str) or not query.strip() or not isinstance(files,dict) or not files:
            raise ValueError('Empty input')
        for name,body in files.items():
            path=Path(name)
            if (not name or name!=str(path) or path.is_absolute() or '..' in path.parts
                    or not path.parts or not isinstance(body,str)):
                raise ValueError('Invalid workspace file')
        if isinstance(gold,str) and gold.strip():
            mode='exact_token'
        elif (isinstance(gold,list) and len(gold)==2 and type(gold[0]) is int
              and isinstance(gold[1],list) and all(isinstance(x,str) for x in gold[1])
              and len(gold[1])==len(set(gold[1]))):
            gold=[gold[0],sorted(gold[1])]
            mode='total_rows'
        else:
            raise ValueError('Expected a nonempty string or [integer, unique row IDs]')
        result[key]=dict(id=key,category=key,files=files,query=query,gold=gold,grade_mode=mode,
                         tools=['fs','fs_search'],permission_mode='read-only')
    if len({digest(t['files']) for t in result.values()})!=4:
        raise ValueError('Use distinct learning and test instances')
    return result


def stage(lab):
    # Same private plugin copy in every arm. Observe IDs, never change ranking or selection.
    bundle=native.stage(lab)
    js=bundle/'autonomous/recall.js'
    source=js.read_text()
    for anchor,fields in [('if (!results.length) return undefined','timing, candidates: results.map(r => r.item.itemId)'),
                          ('if (!chosen) return undefined','timing, selected: chosen?.itemId ?? null')]:
        if source.count(anchor)!=1:
            raise ValueError('Incompatible PEM telemetry adapter')
        source=source.replace(anchor,"console.error('pem-eval ' + JSON.stringify({"+fields+"}))\n  "+anchor)
    js.write_text(source)
    return bundle


def observations(folder,raw,task):
    events=[]
    for line in (folder/'events.jsonl').read_text().splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    calls={e['callId']:e for e in events if e['type']=='tool_call'}
    def fingerprint(call):
        value=call.get('input')
        if call.get('tool')=='appworld' and isinstance(value,dict):
            value=dict(value)
            raw_args=value.get('arguments_json','')
            if not isinstance(raw_args,str):
                raw_args=json.dumps(raw_args,sort_keys=True,ensure_ascii=False)
            args=re.sub(r'ref:[0-9a-f]{12}:', 'ref:', raw_args)
            try:
                value['arguments_json']=json.loads(args)
            except ValueError:
                value['arguments_json']=args
        return digest(value)
    failures=Counter()
    for event in events:
        if event['type']!='tool_result':
            continue
        output=str(event.get('result',''))
        if event.get('status')=='error' or re.search(r'\[exit code:\s*[1-9]\d*\]',output):
            call=calls.get(event.get('callId'),{})
            failures[digest([call.get('tool'),call.get('input'),output.strip()])]+=1
    trace=[json.loads(s) for s in re.findall(r'pem-eval (\{[^\n]+\})',(folder/'headless.log').read_text())]
    hint=raw['payload']['hint_chars']>0
    supplied=raw['supplied']
    searches=[x for x in trace if 'candidates' in x]
    selected=[x['selected'] for x in trace if x.get('selected')]
    memory=dict(searches=searches,selected=selected,session_messages=supplied,request_hint=hint,
                injected=hint if hint==bool(supplied) else None,adopted=None,relevance=None)
    checks=dict(exact=raw['correct'])
    if task['grade_mode']=='total_rows':
        answer=next(e.get('text') or '' for e in reversed(events) if e.get('type')=='final')
        checks=benefit.grade(answer,task['gold'])
        checks.pop('correct')
    quality=sum(checks.values())/len(checks)
    if 'state_score' in raw:
        checks=raw['state_score']
        quality=checks['passed']/checks['total']
    return dict(memory=memory,checks=checks,quality=quality,repeated_errors=sum(n-1 for n in failures.values()),
                tool_sequence=[dict(tool=c['tool'],input_hash=fingerprint(c)) for c in calls.values()])


def run_case(lab,name,task,provider,bundle,workspace=None,memory=None,*,hide_manual_tools=False):
    folder=lab/name
    arm='PEM_LEARN' if name=='A' else 'PEM_OFF' if name.endswith('OFF') else 'PEM_RECALL'
    proxy=bm.MeteringProxy(provider['DEEPSEEK_BASE_URL'],max_requests=task.get('limit',LIMIT))
    proxy.start()
    row=dict(name=name,input_hash=digest([task['query'],task['files'],task['tools'],task['permission_mode'],task.get('initial_state')]),
             status='error',correct=None,quality=None,issues=[])
    try:
        raw=bm.run_single_case(lab,name,task,arm,proxy,provider,bundle=bundle,
            seed_workspace=workspace,seed_pem=memory if arm=='PEM_RECALL' else None,is_learn=name=='A')
        detail=observations(folder,raw,task)
        row.update(status='completed',correct=raw['correct'],session=raw['session_id'],steps=raw['steps'],tool_calls=raw['tool_calls'],
                   tool_errors=raw['tool_errors'],elapsed_ms=raw['timing_ms']['turn_wall_ms'],
                   manual_calls=raw['manual_pem_tool_calls'],items_before=raw['items_before'],
                   items_added=raw['items_added'],signals=raw['signals'],pem_skipped=raw['pem_skipped'],
                   sidecar=raw['sidecar'],**detail)
        if 'trace' in raw['pem_skipped']:
            row['issues'].append('plugin_trace_error')
        if hide_manual_tools:
            if raw['payload']['pem_tools_count']!=0:
                row['issues'].append('manual_tools_exposed')
        elif raw['payload']['pem_tools_count']==0:
            row['issues'].append('plugin_absent')
        if row['manual_calls']:
            row['issues'].append('manual_memory_call')
        if arm=='PEM_OFF' and (row['memory']['searches'] or row['memory']['injected'] is not False or raw['sidecar']['rerank_calls']):
            row['issues'].append('off_contaminated')
        if arm=='PEM_RECALL' and not row['memory']['searches']:
            row['issues'].append('no_search_trace')
        if name!='A' and (raw['sidecar']['extraction_calls'] or raw['items_added']):
            row['issues'].append('test_write')
        if row['memory']['injected'] is None:
            row['issues'].append('injection_mismatch')
        if raw['sidecar']['http_errors']:
            row['issues'].append('provider_error')
    except Exception as exc:
        # Never put arbitrary provider output, credentials or a traceback in the report.
        row['issues'].append(type(exc).__name__)
    finally:
        proxy.close()
    calls=proxy.snapshot()
    usage=bm.summarize_proxy_calls(calls)
    row.update(requests=proxy.forwarded,tokens=usage['all_total_tokens'] if calls and len(calls)==proxy.forwarded else None,
               known_tokens=sum(c['usage'].get('total_tokens') or 0 for c in calls),
               token_breakdown={k:usage[k]['total_tokens'] for k in ('main','extraction','rerank')})
    if calls and not (folder/'proxy_calls.json').exists():
        bm.save_json(folder/'proxy_calls.json',calls)
    if proxy.limit_hit:
        row['issues'].append('request_limit')
    if row['tokens'] is None:
        row['issues'].append('usage_unknown')
    return row


def freeze(lab,learning):
    storage=lab/'A/home/storages'
    ws,pem=storage/'workspace.json',storage/'pem.json'
    workspace=lab/'frozen_workspace.json'
    memory=lab/'frozen_pem.json'
    if ws.exists():
        shutil.copyfile(ws,workspace)
    try:
        items=native.items(lab/'A/home')
    except (ValueError,KeyError,TypeError):
        learning['issues'].append('unreadable_memory')
        items={}
        pem=None
    if pem and pem.exists():
        shutil.copyfile(pem,memory)
    # An absent table is a valid empty store. Do not fabricate an active item.
    frozen={path.name:sha256(path.read_bytes()).hexdigest() for path in (workspace,memory) if path.exists()}
    info=dict(empty_store=not items,files=frozen,count=len(items),active=sum(i.get('trustLevel')=='active' for i in items.values()),
              items=[{k:i.get(k) for k in ('itemId','title','kind','trustLevel','evidenceIds')} for i in items.values()],
              extraction_calls=learning.get('sidecar',{}).get('extraction_calls'),
              written=bool(items) if learning['status']=='completed' else None,
              quality=None,value=None,transferability=None)
    return workspace if workspace.exists() else None,memory if memory.exists() else None,info


def compare(rows,*,integrity=True,targets='BCD'):
    pairs={}
    for task in targets:
        off,on=[rows[task+'_'+arm] for arm in ('OFF','ON')]
        valid=(integrity and off['status']==on['status']=='completed' and off['input_hash']==on['input_hash']
               and off['session']!=on['session'] and not any(
                   set(r['issues']) & {'off_contaminated','manual_memory_call','manual_tools_exposed','test_write','seed_mismatch','plugin_absent'}
                   for r in (off,on)))
        delta={k:round(on[k]-off[k],3) if valid and off.get(k) is not None and on.get(k) is not None
               else None for k in COLUMNS}
        outcome='unknown'
        if valid:
            outcome=('win' if on['correct'] and not off['correct'] else
                     'loss' if off['correct'] and not on['correct'] else
                     'both_pass' if on['correct'] else 'both_fail')
        pairs[task]=dict(valid=valid,outcome=outcome,delta=delta,
            sequence_changed=off['tool_sequence']!=on['tool_sequence'] if valid else None,
            regression=delta['quality']<0 if valid else None,negative_transfer=None)
    valid=[key for key,pair in pairs.items() if pair['valid']]
    scores={}
    for arm in ('OFF','ON'):
        cases=[rows[k+'_'+arm] for k in valid]
        scores[arm]=dict(successes=sum(r['correct'] for r in cases),
                         success_rate=sum(r['correct'] for r in cases)/len(cases) if cases else None,
                         **{k:sum(r[k] for r in cases)/len(cases) if cases and all(r[k] is not None for r in cases)
                            else None for k in COLUMNS})
    return dict(planned=len(targets),valid=len(valid),pairs=pairs,means=scores,
                ceiling=len(valid)==len(targets) and all(p['outcome']=='both_pass' for p in pairs.values()))


def render(report):
    labels=dict(win='ON 独对',loss='OFF 独对',both_pass='均正确',both_fail='均失败',unknown='不可比较')
    def show(x):
        if x is None: return '未知'
        if isinstance(x,bool): return '是' if x else '否'
        return str(round(x,2)) if isinstance(x,(int,float)) else str(x)
    score=report['comparison']
    frozen=report['frozen']
    rows=report['cases']
    lines=['# PEM 自主记忆评估','',
           '真实 DSH + 本地脚本模型，仅验证流程。' if report['mode']=='mock' else '真实 DSH + 项目模型，单组探索性对照。',
           '',f"模型 {report['model']} · 插件 {report['version']} · 可比 {score['valid']}/{score['planned']} 对 · {report['status']}",
           '',f"学习 A 提取请求 {show(frozen['extraction_calls'])} 次，冻结 {frozen['count']} 条，active {frozen['active']} 条。"]
    primary=score['pairs']['B']
    lines.append(f"\n主要迁移任务 B 为{labels[primary['outcome']]}，质量差 {show(primary['delta']['quality'])}。")
    lines.extend('- '+str(i['title']).replace('\n',' ')+'（'+str(i['trustLevel'])+'）' for i in frozen['items'])
    for arm,r in score['means'].items():
        lines.append(f"\n{arm} 正确 {r['successes']}/{score['valid']}，成功率 {show(r['success_rate'])}，平均质量 {show(r['quality'])}。")
    lines += ['', '## 配对结果', '', '差值均为 ON 减 OFF。质量满分 1，耗时单位为毫秒。',
              '', '| 任务 | 结果 | 质量差 | 工具差 | 重复错误差 | Token 差 | 耗时差 |',
              '|---|---|---:|---:|---:|---:|---:|']
    for k in score['pairs']:
        label={'B':'同类','C':'无关','D':'例外'}[k]
        p=score['pairs'][k]
        lines.append(f"| {k} {label} | {labels[p['outcome']]} | "+' | '.join(show(p['delta'][x])
                     for x in ('quality','tool_calls','repeated_errors','tokens','elapsed_ms'))+' |')
    if score['ceiling']:
        lines.append('\n全部答对，正确率出现天花板。')
    lines+=['','## 逐会话证据','','| 会话 | 正确 | 质量 | 步数 | 工具 | 错误 | 重复 | 检索次数 | 候选次数 | 选中次数 | 注入 | Token | 耗时 | 异常 |',
            '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for key,r in rows.items():
        m=r.get('memory')
        vals=[key,*[r.get(k) for k in ('correct','quality','steps','tool_calls','tool_errors','repeated_errors')],
              len(m['searches']) if m else None,sum(len(x['candidates']) for x in m['searches']) if m else None,
              len(m['selected']) if m else None,m and m['injected'],r['tokens'],r.get('elapsed_ms'),', '.join(r['issues'])]
        lines.append('| '+' | '.join(map(show,vals))+' |')
    if report.get('environment')=='AppWorld':
        lines+=['','## AppWorld 状态检查','','正确要求全部检查通过。质量为检查通过比例，包含未误改对象等保护性检查。']
        if report['mode']=='mock':
            lines.append('脚本指定工具操作，Token 为模拟值，不用于估算实付费用或判断记忆收益。')
        for key,r in rows.items():
            c=r.get('checks',{})
            if 'total' in c:
                lines.append(f"- {key} · {c['task_id']} · {c['passed']}/{c['total']} 通过，{c['calls']} 次环境调用")
    if report['anomalies']:
        lines+=['', '异常记录 '+json.dumps(report['anomalies'],ensure_ascii=False)]
    lines+=['',f"共 {report['requests']} 次模型请求，已知 {report['known_tokens']} Token，缺用量会话 {report['missing_usage']} 个。学习费用单列，不计入配对。",
            '', '候选、选中和注入分别观测。采用、经验质量、漏召回与相关性尚未评审。ON 退化是风险信号，单次对照不能证明记忆造成负迁移。']
    return '\n'.join(lines)+'\n'


def execute(data,provider,mode,*,judge=None,adapter=None,lab=None):
    runtime.verify_runtime()
    cases=adapter.tasks(data) if adapter else tasks(data)
    order=('A','B_OFF','B_ON') if adapter else ORDER
    prefix=adapter.name.lower() if adapter else 'eval'
    hide_manual=bool(getattr(adapter,'hide_manual_tools',False))
    if mode not in ('live','mock'):
        raise ValueError('Unknown execution mode')
    if lab is None:
        lab=runtime.BASE/'runs'/datetime.now(timezone.utc).strftime(f'{prefix}-{mode}-%Y%m%dT%H%M%S%fZ')
    else:
        lab=Path(lab)
    lab.mkdir(mode=0o700,parents=True,exist_ok=True)
    print(lab,flush=True)
    bundle=stage(lab)
    if adapter:
        adapter.install(bundle)
    rows={}
    report=dict(mode=mode,status='running',model=provider['DEEPSEEK_MODEL'],dsh=runtime.VERSION,
                version=read(bundle/'package.json')['version'],schedule=order,cases=rows,environment=adapter.name if adapter else "files",
                suite_hash=digest(data),request_limit_per_session=adapter.limit if adapter else LIMIT,
                plugin_hash=digest({str(p.relative_to(bundle)):sha256(p.read_bytes()).hexdigest()
                                    for p in bundle.rglob('*') if p.is_file()}))
    started=time.monotonic()
    ws=pem=None
    for name in order:
        print(name,flush=True)
        case=cases[name[0]]
        with (adapter.open(lab,name,case) if adapter else nullcontext(case)) as task:
            row=run_case(lab,name,task,provider,bundle,ws,pem,hide_manual_tools=hide_manual)
            if adapter:
                row.update(task_id=case,initial_state=task['initial_state'])
        rows[name]=row
        if name=='A':
            ws,pem,report['frozen']=freeze(lab,row)
        else:
            expected=report['frozen']['count'] if name.endswith('ON') else 0
            if row.get('items_before')!=expected:
                row['issues'].append('seed_mismatch')
        bm.save_json(lab/'summary.json',report)
    bm.save_json(lab/'tasks.json',data)
    report['requests']=sum(r['requests'] for r in rows.values())
    report['known_tokens']=sum(r['known_tokens'] for r in rows.values())
    report['missing_usage']=sum(r['tokens'] is None for r in rows.values())
    report['paid_requests']=0 if mode=='mock' else report['requests']
    report['elapsed_seconds']=round(time.monotonic()-started,3)
    report['anomalies']={k:r['issues'] for k,r in rows.items() if r['issues']}
    if not all(sha256((lab/file).read_bytes()).hexdigest()==h for file,h in report['frozen']['files'].items()):
        report['anomalies']['snapshot']=['snapshot_changed']
    sessions=[r['session'] for r in rows.values() if 'session' in r]
    if len(set(sessions))!=len(sessions):
        report['anomalies']['sessions']=['reused_session']
    if report['frozen']['count'] and not ws:
        report['anomalies']['workspace']=['missing_workspace']
    integrity=not (set(report['anomalies']) & {'snapshot','sessions','workspace'}
                   or set(rows['A']['issues']) & {'manual_memory_call','manual_tools_exposed','unreadable_memory','plugin_absent'})
    if adapter and rows['B_OFF']['initial_state']!=rows['B_ON']['initial_state']:
        report['anomalies']['environment']=['initial_state_mismatch']
        integrity=False
    report['comparison']=compare(rows,integrity=integrity,targets='B' if adapter else 'BCD')
    report['status']='complete_with_anomalies' if report['anomalies'] else 'complete'
    bm.save_json(lab/'summary.json',report)
    (lab/'report.md').write_text(render(report))
    if judge:
        bm.save_json(lab/'semantic_review.json',judge(lab,report))
    return lab,report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite',type=Path,default=DEFAULT)
    parser.add_argument('--live',action='store_true',help='paid gateway, never enabled by default')
    args=parser.parse_args()
    data=read(args.suite)
    if args.live:
        lab,report=execute(data,runtime.provider(),'live')
    else:
        from .tests.eval_mock import offline
        lab,report=offline(data)
    print(report['status'],lab/'report.md')
    if report.get('environment')=='AppWorld':
        lines+=['','## AppWorld 状态检查','','正确要求全部检查通过。质量为检查通过比例，包含未误改对象等保护性检查。']
        for key,r in rows.items():
            c=r.get('checks',{})
            if 'total' in c:
                lines.append(f"- {key} · {c['task_id']} · {c['passed']}/{c['total']} 通过，{c['calls']} 次环境调用")
    if report['anomalies']:
        print(report['anomalies'])


if __name__=='__main__':
    main()
