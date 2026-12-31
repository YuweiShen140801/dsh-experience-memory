"""Adapter invariants. No trajectories or model credentials needed."""
import unittest
from experiments.autonomous.trace_batch import normalize,parse,paths_of,build_turn

q=dict(kind='user',query='task')
def answer(key=2,text='ok'):
    return dict(kind='model',key=key,text=text,calls=[],stop=True)


class Adapter(unittest.TestCase):
    def test_branch_isolation(self):
        nodes={1:q,2:answer(),3:q,4:answer(4),5:q,6:answer(6)}
        turns,paths,errors=normalize(nodes,{1:None,2:1,3:2,4:3,5:2,6:5})
        self.assertEqual(len(turns),3)
        self.assertEqual(paths,[('2','4'),('2','6')])
        self.assertFalse(errors)

    def test_fragment(self):
        hidden=parse(dict(message=dict(role='assistant',id='m',stop_reason='end_turn',
                                      content=[dict(type='thinking',thinking='private')])),False,2)
        turns,paths,errors=normalize({1:q,2:hidden,3:answer('m')},{1:None,2:1,3:2})
        self.assertEqual(paths,[('3',)])
        self.assertEqual(turns['3']['events'],[dict(kind='answer',text='ok',step=1)])
        self.assertFalse(errors)

    def test_missing_or_cross_branch_result(self):
        step=dict(kind='model',key=2,stop=False,text='',calls=[dict(kind='call',tool='Read',id='1',args={})])
        output=dict(kind='returns',returns=[dict(id='1',text='x',error=False,kind='result')])
        nodes={1:q,2:step,3:output,4:answer(4)}
        self.assertEqual(build_turn(nodes,[1,2,4]),'missing_result')
        self.assertEqual(build_turn(nodes,[1,3,4]),'unpaired_result')
        self.assertEqual(build_turn(nodes,[1,2,3,4])['events'][1]['tool'],'read')

    def test_cycle(self):
        with self.assertRaises(ValueError):
            list(paths_of({1:q,2:q},{1:2,2:1}))

    def test_gap(self):
        turns,paths,errors=normalize({1:q,2:q,3:answer(3)},{1:None,2:1,3:2})
        self.assertEqual(paths,[('gap1','3')])
        self.assertFalse(turns['gap1'])
        self.assertEqual(errors['u1'],'no_complete_stop')
