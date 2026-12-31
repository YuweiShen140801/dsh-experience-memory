from collections import Counter
import json
import unittest
from unittest.mock import patch

from .. import review_pilot as pilot


class Pilot(unittest.TestCase):
    def test_blind_then_evidence(self):
        turn = dict(query='核算',events=[
            dict(kind='call',step=1,tool='edit',id='host',args=dict(path='ledger')),
            dict(kind='result',step=1,id='host',error=False,implicit=True,text='proof-here'),
            dict(kind='answer',step=2,text='assistant-conclusion')])
        a,e,_=pilot.views(turn,{})
        self.assertNotIn('proof-here',str(a))
        self.assertNotIn('assistant-conclusion',str(a))
        self.assertNotIn('implicit',str(a))
        self.assertEqual(e['events'][0]['id'],a['actions'][0]['id'])
        self.assertEqual(e['events'][0]['status'],'implicit')
        template=pilot.packets(a,e)['evidence']
        claim=dict(id='c1',kind='method',claim='check',refs=['r1'],test='sum',score=2)
        bound=pilot.bind_claims(template,[claim])
        self.assertNotIn('score',json.loads(bound[1]['content'])['claims'][0])
        self.assertIsNone(json.loads(template[1]['content'])['claims'])
        with self.assertRaises(RuntimeError):
            pilot.bind_claims(bound,[])

    def test_masking(self):
        s=pilot.scrub('password="sensitive" https://private.example/path?x=99 name@abc.xyz /Users/person/dir')
        for value in ('sensitive','private.example','name@','person'):
            self.assertNotIn(value,s)

    def test_price(self):
        bill=pilot.budget(23,542513)['plan']
        self.assertEqual((bill['requests'],bill['total']),(46,636813))
        self.assertEqual(bill['peak_cny'],1.7704)

    def test_calibration_does_not_use_completion_to_price_input(self):
        with patch.object(pilot.b,'submit',side_effect=AssertionError('network')):
            rows={str(i)+'-1':{} for i in range(10)}
            body={'model':pilot.MODEL,'messages':[dict(content='test 核算')]}
            def weights(n):
                result=dict(input_hash=pilot.sha(pilot.dump(body)),usage=dict(prompt_tokens=30,completion_tokens=n))
                with patch.object(pilot.b,'read',side_effect=lambda p:body if p.name=='input.json' else result):
                    return pilot.calibrate(rows)[0].tolist()
            self.assertEqual(weights(10),weights(900))

    def test_holdout(self):
        rows={}
        for src in ['pi-web','agent-traces']:
            for g,quota in pilot.QUOTAS.items():
                n=quota[src=='agent-traces']+(pilot.PI[g] if src=='pi-web' else (4 if g=='proposal' else 0))
                for j in range(n):
                    rows[f'{src[:2]}{g}{j}-1']=(src,g)
        h,p=pilot.split(rows)
        self.assertEqual(pilot.split(dict(reversed(list(rows.items())))),(h,p))
        self.assertEqual(len(set(map(pilot.session,p))),26)
        self.assertFalse(set(map(pilot.session,h)) & set(map(pilot.session,p)))
        self.assertEqual(Counter(rows[k][0] for k in p),{'pi-web':22,'agent-traces':4})
