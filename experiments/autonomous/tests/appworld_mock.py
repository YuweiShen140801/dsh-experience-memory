"""Scripted model for a real DSH → AppWorld alarm fixture & batch harness tests. No oracle access."""
import json
import re
from .. import appworld_eval as aw, benchmark as bm, evaluate as ev
from .mock_server import MockOpenAIServer


def scenario(step, body):
    messages = body['messages']
    meta = bm.classify_request(body)

    def reply(obj):
        return dict(kind='text', text=json.dumps(obj) if not isinstance(obj, str) else obj)

    if meta['role'] == 'pem_extraction':
        payload = json.loads(bm.extract_text(messages[-1]['content']))
        refs = [e['id'] for e in payload['evidence'] if e.get('tool') == 'appworld']
        if not refs:
            return reply(dict(action='skip', reason='no public evidence'))
        return reply(dict(
            action='add',
            kind='method',
            title='Move a phone alarm and disable the rest',
            when='Move a phone alarm to an earlier or later time and disable the rest',
            unless=['the user requests a new alarm'],
            refs=refs,
            steps=[
                'Read the current alarms with page_limit=20 and match the label before computing the new time.',
                'Update the matching alarm by ID and disable other enabled alarms, then call complete_task without answer.',
            ],
            checks=['Recheck times and enabled flags.'],
            basis='Observed the alarm updates and readback.',
        ))
    if meta['role'] == 'pem_rerank':
        payload = json.loads(bm.extract_text(messages[-1]['content']))
        return reply(dict(selected=payload['candidates'][0]['id'] if 'alarm' in payload['query'] else None))

    user = ' '.join(bm.extract_text(m.get('content')) for m in messages if m.get('role') == 'user')
    outputs = [bm.extract_text(m.get('content')) for m in messages if m.get('role') == 'tool']
    n = len(outputs)

    def call(action, **kw):
        return dict(kind='tool_calls', calls=[dict(
            name='appworld',
            id=f't{len(outputs)}',
            arguments=dict(action=action, arguments_json=json.dumps(kw)),
        )])

    # Exercise the exact api_docs endpoints that previously triggered learn.js skip=boundary.
    if n == 0:
        return call('api_docs.show_api_doc', app_name='supervisor', api_name='show_account_passwords')
    if n == 1:
        return call('api_docs.show_api_doc', app_name='phone', api_name='login')
    if n == 2:
        return call('supervisor.show_profile')
    if n == 3:
        return call('supervisor.show_account_passwords')
    try:
        if n == 4:
            account = next(x for x in json.loads(outputs[3]) if x['account_name'] == 'phone')
            return call('phone.login', username=json.loads(outputs[2])['phone_number'], password=account['account_ref'])
        auth = json.loads(outputs[4])['session_ref']
        if n == 5:
            return call('api_docs.show_api_doc', app_name='phone', api_name='show_alarms')
        if n == 6:
            return call('phone.show_alarms', access_token=auth, page_limit=20)
        alarms = json.loads(outputs[6])

        m = re.search(r'Move my ([\w-]+) phone alarm to (\d+) (hour|minute)s? (earlier|later)', user)
        if not m:
            return call('supervisor.complete_task')
        label, amount, unit, way = m.groups()
        target = next(a for a in alarms if a['label'].lower().replace(' ', '-') == label)
        hour, minute = map(int, target['time'].split(':'))
        delta = int(amount) * (60 if unit == 'hour' else 1) * (1 if way == 'later' else -1)
        h, minute = divmod((hour * 60 + minute + delta) % 1440, 60)
        changes = [dict(alarm_id=target['alarm_id'], time=f'{h:02}:{minute:02}')]
        changes.extend(dict(alarm_id=a['alarm_id'], enabled=False) for a in alarms if a != target and a['enabled'])
        if n - 7 < len(changes):
            return call('phone.update_alarm', access_token=auth, **changes[n - 7])
        if n - 7 == len(changes):
            return call('phone.show_alarms', access_token=auth, page_limit=20)
        if n - 8 == len(changes):
            return call('supervisor.complete_task')
        return reply('Done.')
    except (KeyError, TypeError, ValueError, StopIteration, AttributeError):
        return reply('Cannot interpret observation.')


def offline(data, adapter, lab=None):
    server = MockOpenAIServer()
    server.set_scenario(scenario)
    provider = dict(DEEPSEEK_API_KEY='offline-only', DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL='mock-v4')
    try:
        return ev.execute(data, provider, 'mock', adapter=adapter, lab=lab)
    finally:
        server.close()


def offline_batch(pairs, *, split='train', allow_test=False, workers=1, variant='v070', resume_dir=None):
    server = MockOpenAIServer()
    server.set_scenario(scenario)
    provider = dict(DEEPSEEK_API_KEY='offline-only', DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL='mock-v4')
    try:
        return aw.execute_batch(
            pairs,
            provider,
            'mock',
            split=split,
            allow_test=allow_test,
            workers=workers,
            variant=variant,
            resume_dir=resume_dir,
        )
    finally:
        server.close()
