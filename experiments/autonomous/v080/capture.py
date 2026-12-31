"""P1. Bounded evidence selection and branch-local admission for normalized turns."""
from collections import Counter, deque
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re

from ..extraction import redact

BLOCK = re.compile(
    r"(?:不要|别)(?:记住|保存|记录|提取)|do not (?:remember|save|store)|don't remember|"
    r"-----BEGIN [^-]*PRIVATE KEY|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{12,}|"
    r"\bAKIA[A-Z0-9]{16}\b|\bbearer\s+[\w.+/~-]{8,}|\bauthorization\s*[:=]|"
    r"\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=](?!>)\s*(?:$|[\[{]|[\"'][^\"'\n]*$)|"
    r"\bexport\s+\w*(?:SECRET|PASSWORD|TOKEN|API_KEY)\w*=", re.I | re.M)
CONTACT = re.compile(r"(?i)\b(?:\d{1,3}\.){3}\d{1,3}\b|[A-Z]:\\Users\\[^\\\s]+")
CORRECTION = re.compile(
    r"还是不|仍然|有误|不对|错了|应该是|不要|以后|必须|改为|请始终|每次都|"
    r"\b(?:still (?:not|fails?|broken)|instead|incorrect|wrong|always|never|must|do not)\b", re.I)
FAIL = re.compile(r"(?im)^\s*(?:HTTP(?:/[\d.]+)?\s+[45]\d\d\b|(?:fatal|error|exception):\s*\S|"
                  r"exit (?:code|status)[: ]+[1-9]|Traceback \(most recent call last\))|\b[1-9]\d* (?:failed|errors?)\b")
PASS = re.compile(r"(?im)^(?:\s*(?:tests?:\s*)?\d+ (?:tests? )?passed\b|\s*(?:PASS|OK|BUILD SUCCESS)\s*$)")
CHECK = re.compile(r"\b(?:test|pytest|validate|verify|check|build|typecheck|lint|unittest|reconcile)\b", re.I)
WRITE = re.compile(r"\b(?:write|edit|patch|update|create|post|put|delete|insert|replace|commit|save|submit)\b", re.I)
READ = re.compile(r"\b(?:read|view|get|search|list|find|fetch|grep|glob|query|lookup|select|open)\b", re.I)
TRANSIENT = re.compile(r"cancelled|canceled|user denied|user rejected|取消操作|拒绝授权", re.I)
LIMIT = 18000
QUOTA = dict(check=2, friction=3, change=3, context=2)


def dump(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'))


def clean(text):
    masked = CONTACT.sub('<REDACTED>', redact(text))
    return re.sub(r'(?i)(\bkey\s*=\s*)(?!>)[^\s,;}]+', r'\1<REDACTED>', masked)


def clip(s, n):
    if len(s) <= n:
        return s
    marker = '[truncated]'
    left = (n - len(marker)) // 2
    return s[:left] + marker + s[-(n - len(marker) - left):]


def role(tool, args):
    """Classify only operation metadata, never infer an action from file content."""
    name = tool.replace('_', ' ')
    if tool in ('bash', 'shell', 'exec', 'execute', 'run', 'terminal', 'exec_command'):
        command = args.get('command', args.get('cmd', '')) if isinstance(args, dict) else args
        name = str(command)[:200]
        if re.search(r'^\s*(cat|ls|rg|grep|head|tail|find|pwd|echo)\b', name):
            return 'read'
    if WRITE.search(name):
        return 'change'
    if CHECK.search(name):
        return 'check'
    return 'read' if READ.search(name) else 'unknown'


def project_events(turn):
    """Join normalized calls in event order. Reject, rather than truncate, excess parallelism."""
    calls = {}
    n = 0
    for e in turn['events']:
        if e['kind'] == 'call':
            if len(calls) >= 128 or e['id'] in calls:
                raise ValueError('invalid or excessive simultaneous calls')
            calls[e['id']] = e
        elif e['kind'] == 'result':
            c = calls.pop(e['id'])
            if c['step'] != e['step']:
                raise ValueError('cross-step call')
            if c['tool'].startswith('experience_') or not e['text'].strip():
                continue
            args = c['args'] if isinstance(c['args'], str) else dump(c['args'])
            if not args:
                continue
            n += 1
            yield dict(id=f'r{n}', tool=c['tool'], args=args, output=e['text'].strip(),
                       step=e['step'], implicit=e.get('implicit', False), ok=not e['error'],
                       role=role(c['tool'], c['args']))
    if calls:
        raise ValueError('missing result')


def retain(pool, entry):
    # A busy partition may borrow unused slots. Evict within an over-quota partition.
    pool.append(entry)
    if len(pool) > 10:
        used = Counter(i['zone'] for i in pool)
        eligible = [i for i in pool if used[i['zone']] > QUOTA[i['zone']]]
        victim = min(eligible, key=lambda i: (i['rank'], i['step']))
        pool.remove(victim)


def packet(query, answer, pool, counts, tools):
    data = dict(query=clip(clean(query), 8000), answer=clip(clean(answer), 4000),
                evidence=[], counts=dict(counts), tools=dict(tools),
                omittedTotal=counts['total'] - len(pool),
                byRole={role: counts[role]-sum(e['role']==role for e in pool)
                        for role in ('check','change','read','unknown')},
                queryTruncated=len(query)>8000, answerTruncated=len(answer)>4000)
    # Preserve every selected event's metadata even when escaped JSON expands.
    for e in pool:
        data['evidence'].append({k: v for k, v in e.items() if k not in ('rank', 'args', 'output')})
    fields = [(data, 'query', data['query']), (data, 'answer', data['answer'])]
    for item, e in zip(data['evidence'], pool):
        fields.extend([(item, 'args', e['args']), (item, 'output', e['output'])])
    for obj, key, _ in fields:
        obj[key] = ''
    remaining = LIMIT - len(dump(data)) - 100
    for idx, (obj, key, text) in enumerate(fields):
        budget = remaining // (len(fields) - idx)
        n = len(text)
        while len(dump(clip(text, n))) - 2 > budget and n > 32:
            n //= 2
        obj[key] = clip(text, n)
        if n < len(text):
            obj[key+'Truncated' if obj is data else 'truncated'] = True
        remaining -= len(dump(obj[key])) - 2
    if len(dump(data)) > LIMIT:
        raise ValueError('cannot fit evidence metadata')
    return data


def blocked(turn):
    if not turn.get('trusted', True) or not turn.get('completed', True):
        return True
    if not turn['query'].strip() or BLOCK.search(turn['query']):
        return True
    for e in turn['events']:
        if BLOCK.search(e.get('text', '')) or BLOCK.search(e.get('tool', '')):
            return True
        if 'args' in e and BLOCK.search(e['args'] if isinstance(e['args'], str) else dump(e['args'])):
            return True
    return False


def capture(turn):
    # Input belongs to the offline adapter. No raw trajectory or text is persisted.
    if blocked(turn):
        return None
    counts, tools, pool = Counter(), Counter(), []
    fingerprint = sha256(turn['query'].strip().encode())
    pending = None
    signals = set()
    if CORRECTION.search(turn['query']):
        signals.add('correction')
    for e in project_events(turn):
        fingerprint.update(dump([e['tool'], e['args'], e['output'], e['ok']]).encode())
        tool = clean(e['tool'][:48])[:48]
        tools[tool if len(tools) < 31 or tool in tools else 'other'] += 1
        r = e['role']
        counts['total'] += 1
        if not e['ok'] and TRANSIENT.search(e['output']):
            counts['cancelled'] += 1
            continue
        if r == 'check' and counts['change']:
            signals.add('strategy_gain')
        if r in ('change', 'check') and counts['read']:
            signals.add('discovery')
        counts[r] += 1
        counts['implicit' if e['implicit'] else 'ok' if e['ok'] else 'failed'] += 1
        zone, rank = ('context' if r in ('read', 'unknown') else r), int(r != 'unknown')
        if not e['ok'] or FAIL.search(e['output']):
            signals.add('friction')
            pending = (e['step'], tool, sha256(e['args'].encode()).digest())
            zone, rank = 'friction', 2
        elif pending and e['step'] > pending[0] and (tool, sha256(e['args'].encode()).digest()) != pending[1:]:
            zone, rank, pending = 'friction', 2, None
        args, output = clean(e['args']), clean(e['output'])
        limit = 2400 - min(len(args), 800)
        retain(pool, dict(e, zone=zone, rank=rank, tool=tool, args=clip(args, 800),
                          output=clip(output, limit), truncated=len(args)>800 or len(output)>limit))
    answer = next((e['text'] for e in reversed(turn['events']) if e['kind']=='answer'), '')
    if counts['read'] >= 2 and len(tools) >= 2 and answer.strip():
        signals.add('discovery')
    data = packet(turn['query'], answer, pool, counts, tools)
    return data, signals, fingerprint.hexdigest()


@dataclass
class Window:
    recent: deque = field(default_factory=lambda: deque(maxlen=12))
    costs: deque = field(default_factory=lambda: deque(maxlen=9))

    def admit(self, key, captured, ordinary_limit=5, probe_enabled=True):
        decision, fp = 'blocked', None
        if captured:
            _, signals, fp = captured
            high = bool(signals & {'friction', 'correction'})
            probe = probe_enabled and int(sha256(key.encode()).hexdigest(), 16) % 100 < 5
            if fp in self.recent:
                decision = 'duplicate'
            elif not signals and not probe:
                decision = 'low'
            elif sum(bool(x) for x in self.costs) >= 7 or (not high and self.costs.count('ordinary') >= ordinary_limit):
                decision = 'budget'
            else:
                decision = 'high' if high else 'medium' if signals else 'probe'
        self.recent.append(fp)
        self.costs.append('high' if decision == 'high' else 'ordinary' if decision in ('medium','probe') else '')
        return decision
