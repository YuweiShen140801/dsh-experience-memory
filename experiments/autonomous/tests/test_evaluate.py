"""MVP evaluation contract and real DSH with local-only provider."""
import csv
from io import StringIO
import unittest

from .. import evaluate as ev
from .eval_mock import offline


class Objective(unittest.TestCase):
    def test_fixture_answers_by_independent_reduction(self):
        data=ev.read(ev.DEFAULT)
        for key,cut in [('A',6),('B',8),('D',5)]:
            records=[r for name,body in data[key]['files'].items() if name.endswith('.csv')
                     for r in csv.DictReader(StringIO(body)) if int(r['批次'])<=cut]
            latest={}
            for row in sorted(records,key=lambda r:int(r['修订号'])):
                if key=='D' and row['状态']=='撤销':
                    continue
                latest[row['承运人'],row['运单']]=row
            kept=[r for r in latest.values() if r['状态']=='有效']
            self.assertEqual(data[key]['gold'],[sum(int(r['分']) for r in kept),sorted(r['行号'] for r in kept)])
        self.assertIn('周四下午 设计评审 '+data['C']['gold'],data['C']['files']['日程.txt'])

    def test_invalid_inputs_and_grading(self):
        data=ev.read(ev.DEFAULT)
        data['B']['files']['../secret']='bad'
        with self.assertRaises(ValueError):
            ev.tasks(data)
        for answer in ('[9,["A","A"]]','[9,["B"]]','garbage','[9.0,["A"]]'):
            self.assertFalse(ev.bm.grade_answer(answer,[9,['A']],'total_rows'))

    def test_win_loss_and_failed_pair(self):
        rows={name:dict(status='completed',session=name,issues=[],correct=False,input_hash='same',
                        tool_sequence=[],**dict.fromkeys(ev.COLUMNS,0)) for name in ev.ORDER}
        rows['B_ON'].update(correct=True,quality=1,tokens=None)
        rows['D_OFF'].update(correct=True,quality=1)
        rows['C_ON']={'status':'error'}
        comp=ev.compare(rows)
        self.assertEqual(comp['valid'],2)
        self.assertEqual([r['outcome'] for r in comp['pairs'].values()],['win','unknown','loss'])
        self.assertIsNone(comp['pairs']['B']['delta']['tokens'])
        self.assertTrue(comp['pairs']['D']['regression'])
        self.assertIsNone(comp['pairs']['D']['negative_transfer'])
        rows['B_OFF']['issues']=['manual_memory_call']
        self.assertFalse(ev.compare(rows)['pairs']['B']['valid'])
        self.assertIsNone(ev.compare(rows,integrity=False)['means']['ON']['success_rate'])


class Native(unittest.TestCase):
    def check_trial(self,empty):
        data=ev.read(ev.DEFAULT)
        lab,r=offline(data,empty=empty)
        self.assertEqual(r['anomalies'],{})
        self.assertEqual(r['paid_requests'],0)
        self.assertEqual(r['comparison']['valid'],3)
        rows=r['cases']
        self.assertEqual(len({row['session'] for row in rows.values()}),7)
        self.assertEqual(r['frozen']['count'],0 if empty else 1)
        self.assertEqual(r['frozen']['extraction_calls'],1)
        self.assertIn('逐会话证据',(lab/'report.md').read_text())
        self.assertEqual(ev.read(lab/'summary.json')['comparison'],r['comparison'])
        self.assertTrue(all(row['correct'] for row in rows.values()))
        for name,row in rows.items():
            path=lab/name
            self.assertTrue((path/'events.jsonl').stat().st_size)
            calls=ev.read(path/'proxy_calls.json')
            self.assertEqual(row['tokens'],sum(c['usage']['total_tokens'] for c in calls))
            self.assertEqual({p.name:p.read_text() for p in (path/'input').iterdir()},data[name[0]]['files'])
            if name!='A':
                self.assertFalse(row['sidecar']['extraction_calls'])
                self.assertEqual(bool(row['memory']['searches']),name.endswith('ON'))
                self.assertEqual(row['memory']['injected'],not empty and name=='B_ON')
                self.assertIsNone(row['memory']['adopted'])
        self.assertEqual(rows['B_OFF']['repeated_errors'],0 if empty else 1)
        if not empty:
            self.assertTrue(rows['D_ON']['memory']['searches'][0]['candidates'])
            self.assertFalse(rows['D_ON']['memory']['selected'])
            self.assertEqual(r['comparison']['pairs']['B']['delta']['tool_calls'],-2)

    def test_no_learning_still_completes(self):
        self.check_trial(True)

    def test_frozen_transfer(self):
        self.check_trial(False)
