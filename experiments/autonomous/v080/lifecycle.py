"""P2. Validate typed observations; replay old untyped proposals without writing items."""
from dataclasses import dataclass, field
import re
from .capture import FAIL, PASS, TRANSIENT, dump

NORM = re.compile(r'以后|今后|一律|始终|每次都|默认|\b(?:from now on|always|never|by default)\b', re.I)


def explicit(e):
    return e.get('ok') is True and not e.get('implicit', True) and not e.get('truncated', True)


def valid_check(action, verify):
    return (bool(action.get('target')) and action['target'] == verify.get('target')
            and verify['step'] > action['step'] and action['id'] != verify['id']
            and action['role'] == 'change' and action.get('ok') is True
            and verify['role'] == 'check' and explicit(verify)
            and PASS.search(verify['output']) is not None and not FAIL.search(verify['output']))


def soft_failure(event, quote):
    if not isinstance(quote, str) or not 8 <= len(quote.strip()) <= 120:
        return False
    fragment = ' '.join(quote.split())
    return (explicit(event) and fragment in ' '.join(event['output'].split())
            and FAIL.search(quote) is not None and event.get('failure_status') is True)


def typed_verdict(kind, refs, quote=None, repair_claim=False):
    if kind in ('strategy','workflow'):
        if not refs.get('action'):
            return 'observe', 'no_action'
        if any(valid_check(a, v) for a in refs['action'] for v in refs.get('verify', [])):
            return 'active', 'independent_check'
        return 'observe', 'no_linked_check'
    if kind == 'pitfall':
        failures = refs.get('failure', [])
        if quote is not None and not any(soft_failure(e, quote) for e in failures):
            return 'reject', 'unverified_quote'
        if repair_claim:
            return 'observe', 'unverified_fix'
        if quote is not None or any(e.get('ok') is False and not e.get('implicit', True)
                                    and not e.get('truncated', True) and not TRANSIENT.search(e['output'])
                                    for e in failures):
            return 'active', 'failure_only'
        return 'observe', 'no_confirmed_failure'
    if kind == 'preference':
        if any(e.get('id') == 'u1' and e.get('bounded') and e.get('persistent')
               and NORM.search(e['text']) for e in refs.get('norm', [])):
            return 'active', 'explicit_rule'
        return 'observe', 'unconfirmed_scope'
    return 'observe', 'hypothesis'


def legacy(proposal, packet, metadata):
    """The old schema has no target binding, soft-failure quote or structured scope.
    Never synthesize them using hindsight. Compare admissibility, not new library state.
    """
    p = proposal
    ids = p.get('refs')
    index = {e['id']:e for e in packet['evidence']}
    if not isinstance(ids, list) or not ids or not all(isinstance(k,str) and k in index for k in ids):
        return 'reject', 'bad_refs'
    if len(set(ids)) != len(ids):
        return 'reject', 'duplicate_ref'
    if p['action'] in ('supersede','merge') and not any(i['id']==p.get('targetId') for i in packet['existing']):
        return 'reject', 'missing_target'
    if not all(isinstance(p.get(f),str) and p[f].strip() for f in ('title','when','basis')):
        return 'reject', 'missing_text'
    if not all(isinstance(p.get(f),list) and p[f] and all(isinstance(s,str) and s.strip() for s in p[f])
               for f in ('checks','steps')) or len(dump(p)) > 2400:
        return 'reject', 'bad_body'
    tools = []
    for key in ids:
        if 'tool' not in index[key]:
            continue
        e, m = index[key], metadata.get(key)
        if not m or any(e[f]!=m[f] for f in ('step','tool','ok')):
            return 'reject', 'source_mismatch'
        tools.append(dict(e, implicit=m['implicit'], role=m['role']))
    kind = p['kind']
    if kind == 'feedback':
        if 'u1' not in ids:
            return 'reject', 'missing_user'
        return typed_verdict('preference', {'norm':[index['u1']]})
    if kind == 'pitfall':
        failures = [e for e in tools if not e['ok'] or FAIL.search(e['output'])]
        if not failures and 'u1' not in ids:
            return 'reject', 'missing_failure'
        # Old steps are not separated into verified warnings vs. suggested fixes.
        if any(not e['ok'] and not e['implicit'] and not e['truncated']
               and not TRANSIENT.search(e['output']) for e in failures):
            return 'observe', 'failure_with_untyped_steps'
        return 'observe', 'failure_needs_verification'
    if kind == 'method':
        if not tools:
            return 'reject', 'missing_action'
        return typed_verdict('strategy', {'action':[e for e in tools if e['role']=='change'],
                                          'verify':[e for e in tools if e['role']=='check']})
    return ('observe','hypothesis') if kind == 'hypothesis' else ('reject','unknown_kind')


@dataclass
class Item:
    key: str
    workspace: str
    session: str
    turn: int
    target: str
    method: str
    error: str = ''
    trust: str = 'observe'
    version: int = 1
    history: list = field(default_factory=list)


@dataclass
class Feedback:
    event: str
    workspace: str
    session: str
    turn: int
    target: str
    method: str
    error: str = ''
    item_version: int = 1
    relation: str = 'unknown'
    user_confirmed: bool = False
    executed: bool = False
    check: bool = False
    adopted: bool = False
    applicable: bool = False
    attributable: bool = False


def unique_candidate(candidates):
    ranked = sorted(candidates, key=lambda pair: -pair[0])
    if not ranked or ranked[0][0] < 60 or (len(ranked)>1 and ranked[0][0]-ranked[1][0]<15):
        return None
    return ranked[0]


def transition(item, state, score, reason, event, **evidence):
    item.history.append(dict(event=event, version=item.version, before=item.trust,
                             after=state, attribution=score/100, reason=reason, **evidence))
    item.trust = state
    item.version += 1
    return state


class Ledger:
    """In-memory transactional reference, not a persistent production worker.
    Feedback fields are typed observations supplied by upstream, never LLM self-reports.
    """
    def __init__(self):
        self.items = {}
        self.processed = set()
        self.order = 0

    def submit(self, seq, event):
        if seq != self.order + 1:
            raise ValueError('out of order')
        if isinstance(event, Item):
            key = event.workspace, event.key
            if key in self.items:
                raise ValueError('item exists')
            self.items[key] = event
            result = 'created'
        else:
            result = self.settle(event)
        self.order = seq
        return result

    def settle(self, f):
        eid = f.workspace, f.session, f.event
        if eid in self.processed:
            return 'duplicate'
        self.processed.add(eid)
        local, background = [], []
        for item in self.items.values():
            if item.workspace != f.workspace or item.trust == 'disabled':
                continue
            if item.session == f.session and 0 < f.turn-item.turn <= 8:
                local.append(item)
            elif item.session != f.session and item.trust == 'observe' and f.executed and f.check:
                background.append(item)
        candidates = []
        for item in sorted(local, key=lambda i:i.turn)[-12:] + background:
            if not f.target or item.target != f.target:
                continue
            score = 40 + 30 * int(bool(f.error) and f.error == item.error)
            score += 20 * int(bool(f.method) and f.method == item.method)
            score += 10 * int(f.session==item.session and f.turn==item.turn+1)
            candidates.append((score, item))
        selected = unique_candidate(candidates)
        if not selected:
            return 'abstain'
        score,item = selected
        if item.version != f.item_version or not f.method or item.method!=f.method:
            return 'abstain'
        if f.relation == 'confirmed' and (f.user_confirmed and f.session == item.session or f.executed and f.check):
            state = 'active'
        elif f.relation == 'refuted' and f.user_confirmed and f.session == item.session:
            state = 'disabled'
        elif f.relation == 'conflict' and f.adopted and f.applicable and f.attributable:
            state = 'observe' if item.trust=='active' else 'disabled'
        elif f.relation == 'exception' and f.attributable:
            return 'review_boundary'
        else:
            return 'abstain'
        return transition(item, state, score, f.relation, f.event)
