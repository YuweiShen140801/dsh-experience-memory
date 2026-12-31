"""Event-level regression. No provider, user files or pre-labelled feedback flags."""
from copy import deepcopy
from dataclasses import replace
import unittest

from ..v080.binding import EvidenceLedger
from ..v080.regression import score
from .v080_cases import DOMAINS, background, checks_only, feedback, fixture, scenarios


class Binding(unittest.TestCase):
    def test_matrix(self):
        cases = list(scenarios())
        self.assertEqual({case[1] for case in cases},set(DOMAINS))
        for case in cases:
            with self.subTest(case=case[:3]):
                row = score(case)
                self.assertTrue(row['passed'],row)

    def test_recovery_chain(self):
        db = EvidenceLedger()
        self.assertEqual(db.consume(*fixture(prior=True))[0],'active')
        record = next(iter(db.items.values())).history[0]
        self.assertEqual(record['verifierType'],'V-Recovery')
        self.assertEqual({r[-1] for r in record['evidenceRefs']},{'r1','r2','r3'})

    def test_delayed_check_then_duplicate_and_refutation(self):
        db = EvidenceLedger()
        task,raw,p = fixture(verify=False)
        self.assertEqual(db.consume(task,raw,p)[0],'observe')
        item = next(iter(db.items.values()))
        check = checks_only(fixture())
        self.assertEqual(db.consume(*check),('active','V-Check'))
        self.assertEqual(db.consume(*check)[0],'duplicate')
        self.assertEqual(db.consume(*feedback(task))[0],'disabled')
        self.assertEqual(db.consume(*background())[0],'abstain')
        self.assertEqual([x['version'] for x in item.history],[1,2])
        self.assertEqual([r[-2:] for r in item.history[0]['evidenceRefs']],[(1,'r1'),(2,'r1')])
        self.assertEqual(item.history[1]['evidenceRefs'][-1][-1],'u1')

    def test_independent_origin_and_verification(self):
        db = EvidenceLedger()
        db.consume(*fixture(verify=False))
        self.assertEqual(db.consume(*background()),('active','V-CrossTask'))
        history = next(iter(db.items.values())).history[0]
        self.assertEqual(history['verifierType'],'V-Check')
        self.assertEqual([(r[1],r[-1]) for r in history['evidenceRefs']],
                         [('one','r1'),('two','r1'),('two','r2')])

    def test_no_future_or_sibling(self):
        db = EvidenceLedger()
        t,r,p = fixture(turn=4,verify=False)
        db.consume(t,r,p)
        self.assertEqual(db.consume(*feedback(t,2))[0],'reject')
        other,raw,_ = checks_only(fixture(),5)
        self.assertEqual(db.consume(replace(other,branch='other'),raw)[0],'abstain')

    def test_no_borrowing_status_or_extra_fields(self):
        t,r,p = fixture()
        for field in ('trusted','completed'):
            self.assertEqual(EvidenceLedger().consume(t,dict(r,**{field:False}),p)[0],'reject')
        for field in ('check','target','attributable','trustLevel'):
            self.assertEqual(EvidenceLedger().consume(t,r,dict(p,**{field:True}))[0],'reject')
        for i in (1,3):
            for status in (None,0,'false',True):
                copy = deepcopy(r)
                copy['events'][i]['error']=status
                self.assertNotEqual(EvidenceLedger().consume(t,copy,p)[0],'active')

    def test_bad_reports(self):
        t,r,p = fixture()
        text = r['events'][-1]['text']
        for output in ('0 passed','OK','12 passed\n1 failed',text+'\nOK',
                       text.replace('"checks":','"checks":{},"checks":'),
                       text.replace('"checks":','"failed":1,"checks":'),
                       text.replace('"pass"','true',1),text.replace('"pass"','"skipped"',1),
                       text.replace('"coverage":"pass",',''),text+' '*12+'x'*2500):
            raw = deepcopy(r)
            raw['events'][-1]['text']=output
            self.assertNotEqual(EvidenceLedger().consume(t,raw,p)[0],'active')

    def test_multiple_changes_and_omitted_failures(self):
        for idx in (0,2):
            t,r,p = fixture()
            extra = deepcopy(r['events'][idx:idx+2])
            for e in extra:
                e.update(step=3,id='other')
            extra[1]['error']=True
            r['events'].extend(extra)
            self.assertNotEqual(EvidenceLedger().consume(t,r,p)[0],'active')

    def test_background_ambiguity_and_unknown_delivery(self):
        db = EvidenceLedger()
        db.consume(*fixture(verify=False))
        db.consume(*fixture(session='other',seed=3,verify=False))
        self.assertEqual(db.consume(*background())[0],'abstain')
        self.assertTrue(all(item.trust=='observe' for item in db.items.values()))
        db = EvidenceLedger()
        db.consume(*fixture(verify=False))
        t,r,_ = background()
        del r['injections']
        self.assertEqual(db.consume(t,r)[0],'abstain')

    def test_precheck_not_a_recovery_if_already_passing(self):
        t,r,p = fixture(prior=True)
        r['events'][1]['text']=r['events'][1]['text'].replace('"fail"','"pass"')
        self.assertNotEqual(EvidenceLedger().consume(t,r,p)[0],'active')

    def test_no_success_via_ambiguous_confirmation(self):
        t,r,p = fixture(verify=False)
        for text in ('确认', '已通过','不是说「sql-1」的「版本排序」已通过。',
                     '确认：「sql-1」的「版本排序」已通过？','确认：「sql-1」的「版本排序」方法错误。'):
            db = EvidenceLedger()
            db.consume(t,r,p)
            other,raw,_ = feedback(t)
            self.assertEqual(db.consume(other,dict(raw,query=text))[0],'abstain')
