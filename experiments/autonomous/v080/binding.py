"""P2 offline adapter. Only the host supplies the task and normalized event stream.
A proposal can point to a single exact operation, never assert success or append prose.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re
import shlex

from .capture import capture, project_events
from .lifecycle import Item, transition, unique_candidate


def fingerprint(*parts):
    return sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Task:
    workspace: str
    session: str
    branch: str
    turn: int
    task: str
    source: str  # host fingerprint of independent input (not the prompt or session)
    target: str
    scope: str  # stable object class / environment / applicability
    goal: str
    checker: str
    suite: str
    required: tuple[str, ...]
    runner: tuple[str, ...] = ()  # trusted host argv prefix, never taken from tool output

    @property
    def profile(self):
        return fingerprint(self.scope, self.goal, self.checker, self.suite, sorted(self.required), self.runner)

    @property
    def stream(self):
        return self.workspace, self.session, self.branch

    def valid(self):
        return (type(self.turn) is int and self.turn > 0 and (
                self.checker in ('run_tests','reconcile','validate') or
                (self.checker=='bash' and isinstance(self.runner,tuple) and bool(self.runner)
                 and all(isinstance(v,str) and v for v in self.runner) and self.runner[0].startswith('/')))
                and isinstance(self.required, tuple) and bool(self.required)
                and all(isinstance(v, str) and v.strip() for v in
                        (*self.stream, self.task, self.source, self.target, self.scope, self.goal,
                         self.suite, *self.required)) and len(set(self.required)) == len(self.required))


@dataclass(frozen=True)
class Action:
    ref: str
    method: str
    revision: str
    step: int
    failure: str = ''
    failure_ref: str = ''


@dataclass(frozen=True)
class Proof:
    action: Action | None = None
    check: str = ''
    revision: str = ''
    verifier: str = ''
    refs: tuple = ()
    reason: str = 'insufficient'


def json_object(text):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError('duplicate JSON field')
        return dict(pairs)
    value = json.loads(text, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError('expected object')
    return value


def joined(turn):
    """Validate call identity/order BEFORE projection, then require P1-visible evidence."""
    if turn.get('trusted') is not True or turn.get('completed') is not True:
        raise ValueError('untrusted or incomplete')
    seen, pending, results = set(), {}, []
    step = 0
    for e in turn['events']:
        n = e['step']
        if type(n) is not int or n < 1 or n < step or (pending and n != step):
            raise ValueError('bad step')
        step = n
        if e['kind']=='answer':
            continue
        key = e['id']
        if e['kind']=='call' and isinstance(key,str) and key and key not in seen:
            seen.add(key)
            pending[key] = e
        elif e['kind']=='result' and key in pending:
            call = pending.pop(key)
            if e.get('tool',call['tool']) != call['tool'] or not e['text'].strip():
                raise ValueError('unpaired or empty')
            results.append((call,e))
        else:
            raise ValueError('invalid call id')
    if pending:
        raise ValueError('unfinished')
    selected = capture(turn)
    if not selected:
        raise ValueError('blocked')
    packet = selected[0]
    visible = {e['id']:e for e in packet['evidence']}
    if packet['queryTruncated'] or packet['query'] != turn['query'] or len(results)!=len(visible):
        raise ValueError('incomplete projection')
    rows = []
    for raw,(call,result) in zip(project_events(turn),results,strict=True):
        e = visible[raw['id']]
        # Missing status is unknown even when the historical projection used "not error".
        intact = (not e['truncated'] and result.get('truncated',False) is False
                  and call.get('truncated',False) is False and result.get('implicit',False) is False
                  and type(result.get('error')) is bool
                  and all(raw[k]==e[k] for k in ('tool','args','output')))
        rows.append(dict(e, intact=intact, params=json_object(raw['args'])))
    return rows


def operation(e, task):
    # The full change (including the previous value) defines the method.
    args = e['params']
    if e['tool']=='write':
        # Full-file writes can be bound by independently re-hashing the bytes on disk.
        content = args.get('content')
        if (e['intact'] and e['ok'] and isinstance(content,str) and content.strip()
                and args==dict(path=task.target,content=content)):
            return Action(e['id'],fingerprint('write',content),sha256(content.encode()).hexdigest(),e['step'])
        return None
    if e['tool']=='edit':
        target, fields, old, new = 'path', {'oldText','newText'}, 'oldText','newText'
    elif e['tool']=='update':
        target, fields, old, new = 'resource', {'field','before','after'}, 'before','after'
    else:
        return None
    if (not e['intact'] or not e['ok'] or set(args) != fields|{target}
            or args[target] != task.target or args[old]==args[new]
            or not all(isinstance(args[k],str) and args[k].strip() for k in fields)):
        return None
    receipt = json_object(e['output'])
    rev = receipt.get('revision')
    if not isinstance(rev,str) or not rev.strip() or receipt != dict(target=task.target, revision=rev):
        return None
    method = fingerprint(e['tool'], {k:args[k] for k in fields})
    return Action(e['id'], method, rev, e['step'])


def report(e, task):
    """Closed host contract. A zero exit, log line, arbitrary shell or partial suite is insufficient."""
    args = (dict(command=shlex.join((*task.runner, task.target, task.suite))) if task.checker=='bash'
            else dict(target=task.target,suite=task.suite))
    if not e['intact'] or e['tool']!=task.checker or e['params']!=args:
        return None
    data = json_object(e['output'])
    if (set(data)!={'target','suite','revision','checks'} or data['target']!=task.target
            or data['suite']!=task.suite or not isinstance(data['revision'],str)
            or not data['revision'].strip() or not isinstance(data['checks'],dict)
            or set(data['checks'])!=set(task.required)
            or not all(v in ('pass','fail') for v in data['checks'].values())):
        return None
    failed = sorted(k for k,v in data['checks'].items() if v=='fail')
    if not failed and not e['ok']:
        return None
    return data['revision'], failed


def bind(task, rows, proposal=None):
    """One atomic action per claim. Background mode discovers that action without a proposal."""
    actions = [e for e in rows if e['tool'] in ('edit','update','write')]
    if proposal is not None:
        if (not isinstance(proposal,dict) or set(proposal)!={'kind','actionRefs','verificationRefs','operation'}
                or proposal['kind'] not in ('strategy','workflow')):
            raise ValueError('unsupported claim')
        a,v = proposal['actionRefs'],proposal['verificationRefs']
        if (not isinstance(a,list) or len(a)!=1 or not isinstance(v,list) or len(v)>1
                or not all(isinstance(x,str) for x in a+v) or len(set(a+v))!=len(a+v)
                or not set(a+v).issubset({e['id'] for e in rows})):
            raise ValueError('invalid refs')
        actions = [e for e in actions if e['id']==a[0]]
        if len(actions)!=1 or proposal['operation'] != dict(tool=actions[0]['tool'], **{
                k:x for k,x in actions[0]['params'].items() if k not in ('path','resource')}):
            raise ValueError('operation mismatch')
    if len(actions)>1:
        return Proof(reason='multiple_changes')
    action = operation(actions[0],task) if actions else None
    if actions and not action:
        return Proof(reason='invalid_receipt')
    if any(e['tool']!=task.checker and e not in actions for e in rows):
        return Proof(reason='unbound_operation')
    checks = [e for e in rows if e['tool']==task.checker]
    before = [e for e in checks if action and e['step']<action.step]
    after = [e for e in checks if not action or e['step']>action.step]
    if len(before)+len(after)!=len(checks) or len(after)>1 or len(before)>1:
        return Proof(reason='ambiguous_order')
    if before:
        prior = report(before[0],task)
        if not prior or not prior[1] or prior[0]==action.revision:
            return Proof(reason='invalid_precheck')
        action = replace(action,failure=fingerprint(prior[1]),failure_ref=before[0]['id'])
    if not after:
        return Proof(action,reason='action_only')
    event = after[0]
    if not event['intact']:
        # Keep the valid receipt for a fresh, independent check. Never use this result.
        return Proof(action,reason='incomplete_check')
    check = report(event,task)
    if not check or check[1] or (action and check[0]!=action.revision):
        return Proof(reason='invalid_result')
    if proposal is not None and proposal['verificationRefs'] != [event['id']]:
        return Proof(action,reason='not_cited')
    refs = tuple(e['id'] for e in rows)
    return Proof(action,event['id'],check[0],'V-Recovery' if before else 'V-Check',refs,'verified')


def failure_fact(task, rows, proposal):
    """Only a failed assertion, never free-form steps or a technical fix."""
    if (set(proposal)!={'kind','failureRefs','failureQuote'} or len(rows)!=1
            or proposal['failureRefs']!=[rows[0]['id']]):
        return 'reject','invalid_fact'
    e = rows[0]
    result = report(e,task)
    if not result or not result[1]:
        return 'observe','unverified_failure'
    quote = proposal['failureQuote']
    if (not isinstance(quote,str) or not 8<=len(quote)<=120 or quote not in e['output']
            or not any(quote==json.dumps(k,ensure_ascii=False)+':"fail"' for k in result[1])):
        return 'reject','unverified_quote'
    return 'active','failure_only'


FEEDBACK = re.compile(r'(确认|纠正)[：:]「([^「」\n]+)」的「([^「」\n]+)」(已通过|方法错误)[。.]?')


# Require the whole utterance, a concrete object and an explicit verdict on the method.
PLAIN = re.compile(r'([\w./-]+?)的([\w./-]+?)方法(错了|已验证通过)[。.]?')


def user_signal(query):
    plain = PLAIN.fullmatch(query.strip())
    if plain:
        target,goal,result = plain.groups()
        return ('refuted' if result=='错了' else 'confirmed'),target,goal
    m = FEEDBACK.fullmatch(query.strip())
    if m:
        intent,target,goal,result = m.groups()
        relation = {('确认','已通过'):'confirmed',('纠正','方法错误'):'refuted'}.get((intent,result))
        if relation:
            return relation,target,goal
    return None


class EvidenceLedger:
    """Ordered offline consumer. Each host turn is consumed once, in chronological order."""
    def __init__(self):
        self.items = {}
        self.origins = {}
        self.last = {}
        self.seen = set()
        self.last_change = {}

    def consume(self, task, turn, proposal=None):
        if not isinstance(task,Task) or not task.valid():
            return 'reject','invalid_task'
        identity = (*task.stream,task.turn)
        if identity in self.seen:
            return 'duplicate','consumed'
        if task.turn<=self.last.get(task.stream,0):
            return 'reject','late_event'
        self.seen.add(identity)
        self.last[task.stream] = task.turn
        try:
            rows = joined(turn)
            # Unrecorded edits must not make an old proposal the only apparent cause.
            # For unknown tools assume a possible change to the task object.
            for row in rows:
                if row['tool']==task.checker and (
                        report(row,task) or (task.checker!='bash' and not row['intact'])):
                    continue
                targets = [task.target,row['params'].get('path'),row['params'].get('resource')]
                for target in targets:
                    if isinstance(target,str):
                        self.last_change[task.stream,fingerprint(target)] = task.turn
            if isinstance(proposal,dict) and proposal.get('kind')=='pitfall':
                state,reason = failure_fact(task,rows,proposal)
                if state=='active':
                    key = fingerprint(*identity)
                    item = Item(key,task.workspace,task.session,task.turn,fingerprint(task.target),
                                '',error=fingerprint(task.profile,proposal['failureQuote']))
                    self.items[key] = item
                    transition(item,state,100,reason,key,sourceSession=task.session,sourceTurn=task.turn,
                               branch=task.branch,evidenceRefs=[(*identity,rows[0]['id'])],
                               verifierType='observed_failure')
                return state,reason
            proof = bind(task,rows,proposal)
        except (KeyError,TypeError,ValueError,AttributeError,RecursionError):
            self.last_change[task.stream,fingerprint(task.target)] = task.turn
            return 'reject','invalid_evidence'
        if proposal is None:
            signal = user_signal(turn['query']) if not rows else None
            if proof.action and turn.get('injections') != []:
                return 'abstain','independence_unknown'
            return self._settle(task,proof,signal)
        key = fingerprint(*identity)
        item = Item(key,task.workspace,task.session,task.turn,fingerprint(task.target),
                    proof.action.method if proof.action else '',
                    error=proof.action.failure if proof.action else '')
        self.items[key] = item
        if proof.action:
            self.origins[key] = (task,proof.action)
        if proof.check:
            self._record(item,task,proof,'active',100,proof.verifier)
        return item.trust,proof.reason

    def _record(self,item,task,proof,state,score,reason):
        origin,action = self.origins[item.key]
        def ref(t, eid):
            return (*t.stream,t.turn,eid)
        refs = [ref(origin,r) for r in (action.failure_ref,action.ref) if r]
        refs.extend(ref(task,r) for r in proof.refs if ref(task,r) not in refs)
        transition(item,state,score,reason,fingerprint(*task.stream,task.turn),
                   sourceSession=task.session,sourceTurn=task.turn,branch=task.branch,
                   evidenceRefs=refs,verifierType=proof.verifier)

    def _settle(self,task,proof,signal):
        if not signal and not proof.check:
            return 'abstain',proof.reason
        local,background = [],[]
        for key,(origin,action) in self.origins.items():
            item = self.items[key]
            if item.workspace!=task.workspace or item.trust=='disabled':
                continue
            if origin.stream==task.stream and 0<task.turn-origin.turn<=8:
                local.append((item,origin,action))
            elif (not signal and proof.action and origin.session!=task.session
                  and item.trust=='observe' and origin.source!=task.source
                  and origin.task!=task.task and origin.target!=task.target):
                background.append((item,origin,action))
        candidates = []
        for item,origin,action in local[-12:]+background:
            same = origin.stream==task.stream
            if signal:
                if (origin.target,origin.goal)!=signal[1:]:
                    continue
            else:
                if origin.profile!=task.profile:
                    continue
                if same and (origin.target!=task.target or origin.task!=task.task
                             or origin.source!=task.source or action.revision!=proof.revision):
                    continue
                if proof.action and item.method!=proof.action.method:
                    continue
                if not same and item.error and item.error!=proof.action.failure:
                    continue
            anomaly = bool(proof.action and item.error and item.error==proof.action.failure)
            # Object + task/goal; recency alone cannot break a tie.
            candidates.append((60+30*int(anomaly)+10*int(same and task.turn==item.turn+1),item))
        match = unique_candidate(candidates)
        if not match:
            return 'abstain','no_unique_match'
        score,item = match
        if (task.session==item.session
                and self.last_change.get((task.stream,item.target))!=item.turn):
            return 'abstain','intervening_change'
        if signal:
            reason = 'V-UserConfirm' if signal[0]=='confirmed' else 'user_refuted'
            proof = Proof(verifier=reason,refs=('u1',))
        else:
            reason = 'V-CrossTask' if item.session!=task.session else proof.verifier
        state = 'disabled' if reason=='user_refuted' else 'active'
        if state==item.trust:
            return 'abstain','already_settled'
        self._record(item,task,proof,state,score,reason)
        return state,reason
