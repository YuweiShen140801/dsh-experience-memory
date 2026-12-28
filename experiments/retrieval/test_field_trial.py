import unittest
from subprocess import CalledProcessError
from experiments.retrieval.field_trial import rank, evaluate


class Fields(unittest.TestCase):
    def setUp(self):
        self.records = {i:dict(itemId=i, workspaceId='transfer01', state='probation',
                               updatedAt='1', title='abc') for i in 'dcba'}
        self.records['e'] = dict(self.records['a'],itemId='e',title='',content='abc')
        self.texts = {'q1':'abc xyz'}
        self.row = dict(target=1, start='2', ids=list(self.records),
                        original=[[i,.125] for i in 'abc'], useful=['e'],risk=[],unclear=False)

    def test_normalization_and_rank(self):
        raw = rank(self.records,self.texts,[self.row])
        comp, table, misses = evaluate([self.row],raw)
        self.assertEqual(len(table),11)
        self.assertEqual(raw['output'][0]['ranks']['only_title'][0],['a',.5])
        self.assertEqual(comp['all']['only_content'][1]['targets'],[1])
        self.assertEqual(comp['all']['drop_content'][0]['hits'],0)
        self.assertEqual(misses[0]['reason'],'outside_top3')
        self.assertEqual(misses[0]['rank'],5)
        self.assertTrue(any(m['reason']=='no_overlap' for m in misses))

    def test_threshold_and_exclusion(self):
        raw = rank(self.records,self.texts,[self.row])
        raw['output'][0]['ranks']['only_content'] = [['e',.019]]
        rows = [self.row,dict(self.row,target=2,unclear=True)]
        raw['output'].append(dict(raw['output'][0],target=2))
        comp, _, misses = evaluate(rows,raw)
        self.assertEqual([x['hits'] for x in comp['all']['only_content']],[1,0])
        self.assertTrue(any(m['reason']=='below_threshold' for m in misses))

    def test_time_guard(self):
        self.records['a']['updatedAt']='2'
        with self.assertRaises(CalledProcessError):
            rank(self.records,self.texts,[self.row])


if __name__=='__main__':
    unittest.main()
