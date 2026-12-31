"""Isolated AppWorld 0.1.3 worker. Only public JSON API calls from DSH, no evaluated code."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sys

SENSITIVE_KEYS = {
    'password': 'account_ref',
    'passwd': 'account_ref',
    'pwd': 'account_ref',
    'access_token': 'session_ref',
    'refresh_token': 'refresh_ref',
    'api_key': 'key_ref',
    'secret': 'secret_ref',
    'authorization': 'auth_ref',
    'token': 'token_ref',
}
PROTECTED_VALUE_KEYS = set(SENSITIVE_KEYS) | {'email', 'phone_number'}
EMAIL_RE = re.compile(r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}')
BEARER_RE = re.compile(r'\bBearer\s+\S+', re.I)
REF_RE = re.compile(r'ref:[0-9a-f]{12}:\d+')


def state_hash(world):
    # AppWorld serializes the task state as changes against the fixed release database.
    h=sha256()
    paths=sorted(Path(world.output_db_home_path_on_disk).glob('*.jsonl'))
    if not paths:
        raise ValueError('No initial AppWorld state')
    for path in paths:
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()


class Bridge:
    def __init__(self,world):
        self.world=world
        self.refs={}
        self.prefix='ref:'+secrets.token_hex(6)+':'
        self.calls=[]
        self.initial=state_hash(world)

    def handle(self,value):
        if value not in self.refs.values():
            self.refs[self.prefix+str(len(self.refs))]=value
        return next(k for k,v in self.refs.items() if value==v)

    def protect_string(self,text):
        text=EMAIL_RE.sub(lambda m:self.handle(m.group(0)),text)
        return BEARER_RE.sub(lambda m:self.handle(m.group(0)),text)

    def protect(self,obj):
        if isinstance(obj,list):
            return [self.protect(x) for x in obj]
        if isinstance(obj,dict):
            result={}
            for k,v in obj.items():
                low=k.lower()
                if low in PROTECTED_VALUE_KEYS and isinstance(v,str) and v:
                    label=SENSITIVE_KEYS.get(low,k)
                    result[label]=self.handle(v)
                else:
                    label=SENSITIVE_KEYS.get(low,k)
                    result[label]=self.protect(v)
            return result
        if isinstance(obj,str):
            return self.protect_string(obj)
        return obj

    def protect_doc(self,obj,*,rename_keys=False):
        if isinstance(obj,list):
            return [self.protect_doc(x,rename_keys=rename_keys) for x in obj]
        if isinstance(obj,dict):
            result={}
            for k,v in obj.items():
                low=k.lower()
                child_rename=rename_keys or low=='response_schemas'
                label=SENSITIVE_KEYS.get(low,k) if rename_keys else k
                result[label]=self.protect_doc(v,rename_keys=child_rename)
            return result
        if isinstance(obj,str):
            text=EMAIL_RE.sub('email_ref',obj)
            return BEARER_RE.sub('Bearer_ref',text)
        return obj

    def resolve(self,obj):
        if isinstance(obj,list):
            return [self.resolve(x) for x in obj]
        if isinstance(obj,dict):
            return {k:self.resolve(v) for k,v in obj.items()}
        if isinstance(obj,str):
            if obj in self.refs:
                return self.refs[obj]
            return REF_RE.sub(lambda m:self.refs.get(m.group(0),m.group(0)),obj)
        return obj

    def invoke(self,action,args):
        app,method=action.split('.')
        if app not in self.world.task.allowed_apps or method not in self.world.apis[app]:
            raise ValueError('Unknown app or endpoint. Consult api_docs.')
        if not isinstance(args,dict) or any(k.startswith('_') or k=='raise_on_failure' for k in args):
            raise ValueError('Expected public API arguments')
        params=self.resolve(args)
        output=self.world.apis[app][method](**params)
        return self.protect_doc(output) if app=='api_docs' else self.protect(output)

    def tool(self,request):
        action=request.get('action','')
        try:
            value=self.invoke(action,json.loads(request['arguments_json']))
            text=json.dumps(value,ensure_ascii=False,default=str)
            ok=True
        except Exception as exc:
            text=self.protect_string(str(exc)[:1000])
            ok=False
        for key,value in self.refs.items():
            text=text.replace(value,key)
        self.calls.append(dict(action=action,ok=ok))
        return dict(ok=ok,text=text)

    def score(self):
        # Direct world.apis calls modify the in-memory DB. Flush it before official evaluation.
        self.world._save_state(self.world.output_db_home_path_on_disk)
        tracker=self.world.evaluate()
        if not tracker.num_tests:
            raise ValueError('No AppWorld checks')
        score=dict(task_id=self.world.task_id,passed=tracker.pass_count,total=tracker.num_tests,
                   success=tracker.success,calls=len(self.calls),api_errors=sum(not x['ok'] for x in self.calls),
                   initial_state=self.initial,final_state=state_hash(self.world))
        Path('score.json').write_text(json.dumps(dict(score,actions=self.calls),indent=2))
        return score


def serve(bridge):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            size=int(self.headers.get('Content-Length',0))
            if not 0<=size<=1_000_000:
                return self.send_error(413)
            if self.path=='/'+os.environ['WORLD_CALL']:
                response=bridge.tool(json.loads(self.rfile.read(size)))
            elif self.path=='/'+os.environ['WORLD_GRADE']:
                response=bridge.score()
                self.server.done=True
            else:
                return self.send_error(404)
            raw=json.dumps(response).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with HTTPServer(('127.0.0.1',0),Handler) as server:
        server.done=False
        ready=dict(instruction=bridge.world.task.instruction,initial_state=bridge.initial,port=server.server_port)
        Path('ready.tmp').write_text(json.dumps(ready))
        Path('ready.tmp').rename('ready.json')
        while not server.done:
            server.handle_request()


if __name__=='__main__':
    from appworld import AppWorld,load_task_ids
    case=sys.argv[1]
    splits=['train','dev']
    if os.environ.get('APPWORLD_ALLOW_TEST')=='1':
        splits+=['test_normal','test_challenge']
    allowed={tid for split in splits for tid in load_task_ids(split)}
    if case not in allowed:
        raise SystemExit(f'Task {case} not in allowed splits: {splits}')
    with AppWorld(task_id=case,experiment_name='pem',raise_on_extra_parameters=True) as world:
        serve(Bridge(world))
