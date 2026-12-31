"""Offline unit and native DSH regression tests for AppWorld harness & batch evaluation."""
import json
import os
import re
import subprocess
import unittest

from .. import appworld_eval as aw, appworld_worker as worker, evaluate as ev, replay_extract as rex
from .appworld_mock import offline, offline_batch

SENSITIVE_RE = re.compile(
    r'(?:\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b["\']?\s*[:=]|'
    r'(?:密码|密钥|令牌)\s*[:：=是]|\bBearer\s+|\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|'
    r'-----BEGIN .*PRIVATE KEY|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b1[3-9]\d{9}\b)',
    re.I,
)


class AppWorldUnit(unittest.TestCase):
    def test_protect_doc_and_runtime_roundtrip(self):
        bridge = object.__new__(worker.Bridge)
        bridge.refs = {}
        bridge.prefix = 'ref:0123456789ab:'

        doc = {
            'app_name': 'phone',
            'api_name': 'login',
            'parameters': [
                {'name': 'username', 'type': 'string', 'description': 'Use user@example.com or phone'},
                {'name': 'password', 'type': 'string', 'description': 'Your password'},
            ],
            'response_schemas': {
                'success': {'access_token': 'string', 'token_type': 'string', 'email': 'user@example.com'},
                'failure': {'message': 'Bearer secret_tok'},
            },
        }
        cleaned_doc = bridge.protect_doc(doc)
        self.assertEqual([p['name'] for p in cleaned_doc['parameters']], ['username', 'password'])
        self.assertIn('session_ref', cleaned_doc['response_schemas']['success'])
        self.assertNotIn('access_token', cleaned_doc['response_schemas']['success'])
        self.assertIsNone(SENSITIVE_RE.search(json.dumps(cleaned_doc, ensure_ascii=False)))

        runtime_out = {
            'account_name': 'gmail',
            'password': 'pw-123',
            'sender': 'alice@company.org',
            'recipients': ['bob@company.org'],
            'body': 'Reach out to carol@company.org with Bearer xyz999',
        }
        protected = bridge.protect(runtime_out)
        self.assertNotIn('password', protected)
        self.assertIn('account_ref', protected)
        self.assertIsNone(SENSITIVE_RE.search(json.dumps(protected, ensure_ascii=False)))

        restored = bridge.resolve({
            'password': protected['account_ref'],
            'to_email_addresses': protected['recipients'],
            'note': f"From {protected['sender']}",
        })
        self.assertEqual(restored['password'], 'pw-123')
        self.assertEqual(restored['to_email_addresses'], ['bob@company.org'])
        self.assertEqual(restored['note'], 'From alice@company.org')

    def test_all_appworld_api_docs_clean_of_sensitive_regex(self):
        script = """
import json, os, re, sys
sys.path.insert(0, %r)
import appworld_worker as worker
os.chdir(%r)
os.environ['APPWORLD_ROOT'] = '.'
from appworld import AppWorld
sensitive = re.compile(%r, re.I)
bridge = object.__new__(worker.Bridge)
bridge.refs = {}
bridge.prefix = 'ref:0123456789ab:'
hits = []
with AppWorld(task_id='302c169_1', experiment_name='pem_doc_check') as w:
    for app in [a['name'] for a in w.apis.api_docs.show_app_descriptions()]:
        for api in w.apis.api_docs.show_api_descriptions(app_name=app):
            doc = bridge.protect_doc(w.apis.api_docs.show_api_doc(app_name=app, api_name=api['name']))
            s = json.dumps(doc, ensure_ascii=False)
            m = sensitive.search(s)
            if m:
                hits.append((app, api['name'], m.group(0)))
print(json.dumps(hits))
""" % (str(aw.runtime.BASE), str(aw.SETUP), SENSITIVE_RE.pattern)
        out = subprocess.check_output([str(aw.SETUP / '.venv/bin/python'), '-B', '-c', script], text=True)
        # Clean up temporary experiment output folder created by AppWorld.
        tmp = aw.SETUP / 'experiments/outputs/pem_doc_check'
        if tmp.exists():
            import shutil
            shutil.rmtree(tmp)
        self.assertEqual(json.loads(out), [])

    def test_discover_pairs_counts_and_stratification(self):
        self.assertEqual(len(aw.discover_pairs('train')), 30)
        self.assertEqual(len(aw.discover_pairs('dev')), 19)
        self.assertEqual(len(aw.discover_pairs('train_dev')), 49)
        self.assertEqual(len(aw.discover_pairs('test_normal')), 56)
        self.assertEqual(len(aw.discover_pairs('test_challenge')), 139)
        self.assertEqual(len(aw.discover_pairs('all')), 244)
        top10 = aw.discover_pairs('train', order='stratified', limit=10)
        self.assertEqual(len(top10), 10)
        self.assertEqual(len({p['pair_id'] for p in top10}), 10)
        self.assertGreaterEqual(len({p['difficulty'] for p in top10}), 3)

    def test_aggregate_handles_none_token_breakdown_and_dict_arguments(self):
        manifest = dict(
            mode='live',
            model='test-model',
            split='train',
            pairs=[dict(pair_id='p1', split='train', A='a1', B='b1', difficulty=1, apps=['phone'], ref_calls=10)],
        )
        rep = dict(
            status='complete_with_anomalies',
            requests=5,
            paid_requests=5,
            known_tokens=100,
            missing_usage=1,
            elapsed_seconds=1.2,
            anomalies={'B_ON': ['usage_unknown']},
            frozen=dict(count=1, active=1, extraction_calls=1, items=[]),
            comparison=dict(pairs={'B': dict(valid=True, outcome='both_pass', delta={k: None for k in ev.COLUMNS})}),
            cases=dict(
                A=dict(status='completed', correct=True, requests=2, known_tokens=40, token_breakdown={'main': None, 'extraction': None}),
                B_OFF=dict(status='completed', correct=True, requests=1, known_tokens=30),
                B_ON=dict(status='completed', correct=True, requests=2, known_tokens=30, token_breakdown={'main': None, 'rerank': None}, memory={'searches': [], 'selected': [], 'injected': False}),
            ),
        )
        summary = aw.aggregate_batch(manifest, {'p1': rep}, {})
        self.assertEqual(summary['test_cost']['ON']['main_tokens'], 0)
        self.assertEqual(summary['learning_cost']['main_tokens'], 0)
        self.assertIn('p1', aw.render_batch(summary))

        # Verify evaluate.observations handles dict arguments_json without TypeError.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            folder = aw.Path(tmp)
            (folder / 'events.jsonl').write_text(json.dumps({
                'type': 'tool_call',
                'callId': 'c1',
                'tool': 'appworld',
                'input': {'action': 'phone.login', 'arguments_json': {'username': 'ref:0123456789ab:1'}},
            }) + '\n')
            (folder / 'headless.log').write_text('')
            raw = dict(correct=True, payload={'hint_chars': 0}, supplied=[], state_score={'passed': 1, 'total': 1})
            obs = ev.observations(folder, raw, {'grade_mode': 'appworld'})
            self.assertEqual(len(obs['tool_sequence']), 1)

    def test_v071_compound_tokenization_and_long_trace_replay(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            b1 = rex.stage_variant(aw.Path(tmp), 'v071')
            # Verify 80 tool calls (>64 v070 cap) do NOT trigger trace_error in v071
            # and that late core actions are preserved over repetitive api_docs reads.
            events = []
            for i in range(1, 81):
                cid = f'c{i}'
                if i <= 15:
                    action = 'api_docs.show_api_doc'
                    args = {'app_name': 'phone', 'api_name': f'api_{i}'}
                    status = 'completed'
                elif i == 16:
                    action = 'phone.login'
                    args = {'username': 'bad'}
                    status = 'error'
                elif i == 17:
                    action = 'phone.login'
                    args = {'username': 'good'}
                    status = 'completed'
                elif i < 80:
                    action = 'phone.update_alarm'
                    args = {'alarm_id': i}
                    status = 'completed'
                else:
                    action = 'supervisor.complete_task'
                    args = {'status': 'success'}
                    status = 'completed'
                events.append({'type': 'thinking'})
                events.append({'type': 'tool_call', 'callId': cid, 'tool': 'appworld', 'input': {'action': action, 'arguments_json': json.dumps(args)}})
                events.append({'type': 'tool_result', 'callId': cid, 'status': status, 'result': 'ok' if status == 'completed' else 'Error 401'})
            plan = rex.call_bridge(dict(cmd='plan', bundleDir=str(b1), events=events, query='Move phone alarm', answer='Done'))
            self.assertIsNone(plan['traceError'])
            self.assertEqual(plan['route'], 'tools')
            self.assertEqual(plan['totalToolCallsSeen'], 80)
            self.assertIn('phone.login', plan['evidenceNonDocOkActions'])
            self.assertIn('phone.update_alarm', plan['evidenceNonDocOkActions'])
            self.assertIn('supervisor.complete_task', plan['evidenceNonDocOkActions'])

            # Verify compound-identifier BM25 matching (file_system / show_account_passwords) on English query.
            raw_resp = json.dumps({
                'action': 'add',
                'kind': 'method',
                'title': 'Compress photos via file_system and show_account_passwords',
                'refs': [plan['evidenceIds'][0]['id'], plan['evidenceIds'][-4]['id']],
                'when': 'Organize and compress directory files in file_system app',
                'unless': [],
                'steps': ['Call supervisor.show_account_passwords then file_system.login'],
                'checks': ['Verify compressed directory exists'],
                'basis': 'Observed login and update calls.',
            })
            val = rex.call_bridge(dict(
                cmd='validate_and_recall',
                bundleDir=str(b1),
                packet=plan['packet'],
                rawText=raw_resp,
                bQuery='Compress a directory in my file system using account passwords',
                bErrors=['appworld\nUnknown endpoint show_account_password'],
            ))
            self.assertTrue(val['validated'])
            self.assertEqual(val['origin'], 'tool_method')
            self.assertTrue(val['preTask'])
            self.assertIn('file', val['preTask'][0]['matchedTokens'])
            self.assertIn('system', val['preTask'][0]['matchedTokens'])
            self.assertEqual(val['onErrorHits'], 1)


class AppWorldNative(unittest.TestCase):
    def test_single_pair_with_api_docs_and_hidden_manual_tools(self):
        for variant in ('v070', 'v071'):
            with self.subTest(variant=variant):
                data = ev.read(aw.CONFIG)['pilot']
                adapter = aw.AppWorldAdapter(variant=variant)
                lab, report = offline(data, adapter)
                self.assertEqual(report['status'], 'complete')
                self.assertEqual(report['anomalies'], {})
                self.assertEqual(report['paid_requests'], 0)
                self.assertEqual(report['comparison']['valid'], 1)
                self.assertEqual(report['frozen']['count'], 1)
                self.assertEqual(report['frozen']['active'], 1)
                self.assertEqual(report['cases']['A']['sidecar']['extraction_calls'], 1)
                self.assertTrue(report['cases']['B_ON']['memory']['injected'])
                self.assertFalse(report['cases']['B_OFF']['memory']['injected'])
                for name, row in report['cases'].items():
                    self.assertTrue(row['correct'], f'{variant} {name} failed official checks')
                    self.assertEqual(row['manual_calls'], [])
                    calls = ev.read(lab / name / 'proxy_calls.json')
                    self.assertTrue(all(c['pem_tools_count'] == 0 for c in calls))

    def test_batch_and_resume_zero_duplicate_requests(self):
        pairs = [
            dict(pair_id='302c169', split='train', A='302c169_1', B='302c169_3', difficulty=1, apps=['phone'], ref_calls=20),
            dict(pair_id='302c169_alt', split='train', A='302c169_2', B='302c169_3', difficulty=1, apps=['phone'], ref_calls=20),
        ]
        batch_dir, summary = offline_batch(pairs, split='train', workers=2)
        self.assertEqual(summary['status'], 'complete')
        self.assertEqual(summary['completed'], 2)
        self.assertEqual(summary['valid'], 2)
        self.assertEqual(summary['funnel']['a_active_pairs'], 2)
        self.assertEqual(summary['funnel']['b_on_injected_pairs'], 2)
        self.assertEqual(summary['paid_requests'], 0)
        self.assertTrue((batch_dir / 'manifest.json').exists())
        self.assertTrue((batch_dir / 'summary.json').exists())
        self.assertTrue((batch_dir / 'report.md').exists())

        # Resume on already-completed batch must reuse everything and make zero new requests.
        _, resumed = offline_batch([], split='train', resume_dir=batch_dir)
        self.assertEqual(resumed['completed'], 2)
        self.assertEqual(resumed['requests'], summary['requests'])
        self.assertEqual(resumed['valid'], 2)


if __name__ == '__main__':
    unittest.main()
