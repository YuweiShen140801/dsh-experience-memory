import unittest

from ..v080.capture import Window, capture, dump, LIMIT
from ..v080.lifecycle import (Feedback, Item, Ledger, legacy, typed_verdict, valid_check)


def turn(*operations, query="compare"):
    events = []
    for n,(name,text,error) in enumerate(operations,1):
        events.extend([dict(id=str(n),kind='call',step=n,tool=name,args={'n':n}),
                       dict(id=str(n),kind='result',step=n,text=text,error=error)])
    return dict(query=query,events=events)


READ = ('read','context',False)
CHANGE = ('edit','ok',False)
VERIFY = ('test','12 passed',False)
FAILURE = ('test','HTTP 403 denied',True)


class Capture(unittest.TestCase):
    def test_long_turn_and_roles(self):
        t = turn(*([READ]*80),FAILURE,CHANGE,VERIFY,*([READ]*20))
        data,signals,_ = capture(t)
        self.assertEqual(data['counts']['total'],103)
        self.assertLessEqual(len(data['evidence']),10)
        self.assertTrue({'r81','r82','r83'} <= {e['id'] for e in data['evidence']})
        self.assertEqual(signals,{'discovery','strategy_gain','friction'})

    def test_no_tool_and_correction(self):
        t = capture(turn(query='以后必须保留原格式'))
        self.assertIn('correction', t[1])
        self.assertEqual(Window().admit('one',t),'high')
        self.assertFalse(capture(turn())[1])

    def test_sensitive_before_eviction_and_probe(self):
        for secret in ('sk-'+'x'*30, 'Authorization: Bearer '+'a'*24, 'do not remember',
                       '-----BEGIN PRIVATE KEY-----','不要记录', '不要提取', '别记住'):
            t=turn(('read','x'*4000+' '+secret,False),*([READ]*25))
            self.assertIsNone(capture(t))
            self.assertEqual(Window().admit('key',capture(t)),'blocked')
        self.assertIsNone(capture(dict(turn(),trusted=False)))

    def test_local_mask(self):
        data,_,_=capture(turn(('read','a@abc.org /Users/secretuser/x 192.168.1.5',False),
                              query='token => call(token)'))
        for target in ('a@abc.org','secretuser','192.168.1.5'):
            self.assertNotIn(target,dump(data))

    def test_bound_includes_json_escapes(self):
        data,_,_=capture(turn(*([('read','"\\'*5000,False)]*12),query='x'*9000))
        self.assertLessEqual(len(dump(data)),LIMIT)
        self.assertTrue(all(e['truncated'] for e in data['evidence']))

    def test_budget_and_duplicates(self):
        w=Window()
        for i in range(6):
            t=capture(turn(READ,CHANGE,query=str(i)))
            self.assertEqual(w.admit(str(i),t),'medium' if i<5 else 'budget')
        self.assertEqual(w.admit('6',t),'duplicate')
        for i in range(3):
            self.assertEqual(w.admit(str(i+7),capture(turn(FAILURE,query=str(i)))),
                             'high' if i<2 else 'budget')

    def test_stable_probe(self):
        t=capture(turn(READ))
        decisions=[Window().admit(str(i),t) for i in range(100)]
        self.assertIn('probe',decisions)
        self.assertEqual(decisions,[Window().admit(str(i),t) for i in range(100)])


class Verification(unittest.TestCase):
    def setUp(self):
        self.action=dict(id='r1',role='change',step=1,target='ledger',ok=True)
        self.check=dict(id='r2',role='check',step=2,target='ledger',output='12 passed',
                        implicit=False,truncated=False,ok=True)

    def test_independent_check(self):
        self.assertTrue(valid_check(self.action,self.check))
        for delta in [dict(step=1),dict(id='r1'),dict(target='other'),dict(role='change'),
                      dict(implicit=True),dict(truncated=True),dict(output='error: bad\n12 passed'),
                      dict(output='12 passed, 3 failed'),dict(ok=False)]:
            self.assertFalse(valid_check(self.action,dict(self.check,**delta)),delta)

    def test_repetition_never_promotes(self):
        for n in (1,2,5):
            self.assertEqual(typed_verdict('strategy',{'action':[self.action]*n})[0],'observe')
        self.assertEqual(typed_verdict('strategy',{'action':[self.action],'verify':[self.check]})[0],'active')

    def test_soft_failure(self):
        e = dict(self.check,output='HTTP 403 denied',failure_status=True)
        for ev,q in [(e,'HTTP 401 denied'),(dict(e,failure_status=False),e['output']),
                     (dict(e,truncated=True),e['output'])]:
            self.assertEqual(typed_verdict('pitfall',{'failure':[ev]},q)[0],'reject')
        self.assertEqual(typed_verdict('pitfall',{'failure':[e]},e['output'])[0],'active')
        self.assertEqual(typed_verdict('pitfall',{'failure':[e]},e['output'],True)[0],'observe')

    def test_user_norm_no_hidden_p1(self):
        rule=dict(id='u1',persistent=True,bounded=True,text='以后统一使用公历')
        self.assertEqual(typed_verdict('preference',{'norm':[rule]})[0],'active')
        self.assertEqual(typed_verdict('preference',{'norm':[dict(rule,bounded=False)]})[0],'observe')

    def test_forged_legacy_refs(self):
        self.assertEqual(legacy({'refs':['x']},{'evidence':[]},{}),('reject','bad_refs'))


class Settlement(unittest.TestCase):
    def setUp(self):
        self.db=Item('db','ws','s',1,'database','configure',trust='active')
        self.ui=Item('ui','ws','s',2,'page','layout',trust='active')
        self.feedback=Feedback('third','ws','s',3,'database','configure',relation='conflict',
                               adopted=True,applicable=True,attributable=True)
        self.ledger=Ledger()
        self.ledger.submit(1,self.db)
        self.ledger.submit(2,self.ui)

    def test_delayed_feedback_and_idempotence(self):
        self.assertEqual(self.ledger.submit(3,self.feedback),'observe')
        self.assertEqual(self.ui.trust,'active')
        self.assertEqual(self.ledger.submit(4,self.feedback),'duplicate')
        self.assertEqual(len(self.db.history),1)
        with self.assertRaises(ValueError):
            self.ledger.submit(6,self.feedback)

    def test_ambiguous(self):
        self.ledger.submit(3,Item('also','ws','s',2,'database','configure'))
        self.assertEqual(self.ledger.submit(4,self.feedback),'abstain')
        self.assertEqual(self.db.trust,'active')

    def test_conflict_requires_all_gates(self):
        for field in ('adopted','applicable','attributable'):
            f=Feedback(**dict(vars(self.feedback),event=field,**{field:False}))
            self.assertEqual(self.ledger.settle(f),'abstain')
        self.assertEqual(self.db.trust,'active')

    def test_confirmation_and_refutation(self):
        self.db.trust='observe'
        f=self.feedback
        f.relation='confirmed'
        f.user_confirmed=True
        self.assertEqual(self.ledger.settle(f),'active')
        f.relation='refuted'
        f.event='fourth'
        self.assertEqual(self.ledger.settle(f),'abstain') # stale version
        f.item_version=2
        f.event='fifth'
        self.assertEqual(self.ledger.settle(f),'disabled')

    def test_independent_cross_task_no_injection(self):
        self.db.trust='observe'
        f=Feedback('v','other','z',1,'database','configure',relation='confirmed',executed=True,check=True)
        self.assertEqual(self.ledger.settle(f),'abstain')
        f.workspace='ws'
        f.check=False
        self.assertEqual(self.ledger.settle(f),'abstain')
        f.check=True
        f.event='v2'
        self.assertEqual(self.ledger.settle(f),'active')


class ReplayControls(unittest.TestCase):
    def test_sequential_alternative(self):
        normal, lean = Window(), Window()
        for i in range(5):
            t = capture(turn(READ,CHANGE,query=str(i)))
            self.assertEqual(normal.admit(str(i),t),'medium')
            self.assertEqual(lean.admit(str(i),t,ordinary_limit=3),'medium' if i<3 else 'budget')
        self.assertEqual(lean.admit('error',capture(turn(FAILURE)),ordinary_limit=3),'high')

    def test_control_does_not_depend_on_old_decisions(self):
        from ..v080.replay import batch_cap
        rows = {str(i):dict(key=str(i),priority='high' if i==2 else 'medium',old=True,new=True)
                for i in range(7)}
        a = batch_cap(rows,3)
        b = batch_cap({k:dict(r,old=False) for k,r in reversed(list(rows.items()))},3)
        self.assertTrue(a['2']['new'])
        self.assertEqual(sum(r['new'] for r in a.values()),3)
        self.assertEqual({k for k in a if a[k]['new']},{k for k in b if b[k]['new']})

    def test_no_legacy_upgrade_from_untyped_fix(self):
        p = dict(action='add',kind='pitfall',refs=['r1'],title='test',when='x',
                 basis='response',steps=['change it'],checks=['check it'])
        ev = dict(id='r1',tool='test',step=1,output='error: bad',ok=False,truncated=False)
        meta = {'r1':dict(ev,implicit=False,role='check')}
        self.assertEqual(legacy(p,{'evidence':[ev]},meta)[0],'observe')
        self.assertEqual(typed_verdict('pitfall',{'failure':[meta['r1']]})[0],'active')
        self.assertEqual(typed_verdict('pitfall',{'failure':[dict(meta['r1'],implicit=True)]})[0],'observe')

    def test_probe_off_keeps_capacity(self):
        t=capture(turn(READ))
        key=next(str(i) for i in range(100) if Window().admit(str(i),t)=='probe')
        w=Window()
        self.assertEqual(w.admit(key,t,1,False),'low')
        self.assertEqual(w.admit('next',capture(turn(READ,CHANGE)),1,False),'medium')
