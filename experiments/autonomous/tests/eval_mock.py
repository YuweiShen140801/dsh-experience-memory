"""Test double for the model only. DSH, plugin, storage, filesystem and proxy are real."""
import json
from .. import benchmark as bm, evaluate
from .mock_server import MockOpenAIServer


def scenario(data,empty=False):
    def reply(value):
        return dict(kind='text',text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False))

    def handle(step,body):
        meta=bm.classify_request(body)
        messages=body['messages']
        if meta['role']=='pem_extraction':
            payload=json.loads(bm.extract_text(messages[-1]['content']))
            refs=[e['id'] for e in payload['evidence'] if e.get('tool')]
            if empty or not refs:
                return reply(dict(action='skip',reason='no new method'))
            return reply(dict(action='add',kind='method',title='核算站点本期应付运费与流水行号',
                refs=refs,when='核算本期应付运费并列出实际计入的流水行号',
                unless=['撤销后回退到以前有效版时'],
                steps=['按发布索引定位本期口径和截止批次','按承运人和运单号取截止批次内最高修订，再排除撤销'],
                checks=['检查跨期记录与负数冲抵'],basis='站点说明与结算明细给出了本地结算口径'))
        if meta['role']=='pem_rerank':
            payload=json.loads(bm.extract_text(messages[-1]['content']))
            return reply(dict(selected=payload['candidates'][0]['id']
                         if data['B']['query'] in payload['query'] else None))
        content='\n'.join(bm.extract_text(m.get('content')) for m in messages if m.get('role')=='user')
        key=next((k for k,t in data.items() if t['query'] in content),None)
        if not key:
            return reply('unknown')
        task=data[key]
        files=list(task['files'])
        done=sum(m.get('role')=='tool' for m in messages)
        if key=='B' and not meta['has_pem_hint'] and not empty:
            files=['missing.txt','missing.txt']+files
        if done<len(files):
            group=files[done:done+1] if files[done]=='missing.txt' else files[done:done+3]
            return dict(kind='tool_calls',calls=[dict(name='read',id=f'c_{done+i}',
                        arguments={'file_path':f}) for i,f in enumerate(group)])
        return reply(task['gold'])
    return handle


def offline(data,empty=False):
    server=MockOpenAIServer()
    server.set_scenario(scenario(data,empty))
    provider=dict(DEEPSEEK_API_KEY='offline-only',DEEPSEEK_BASE_URL=server.start(),DEEPSEEK_MODEL='mock-v4')
    try:
        return evaluate.execute(data,provider,'mock')
    finally:
        server.close()
