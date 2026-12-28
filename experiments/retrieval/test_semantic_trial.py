import tempfile
import unittest
from pathlib import Path
import numpy as np
from experiments.retrieval import semantic_trial as s


class SemanticTrial(unittest.TestCase):
    def test_rank(self):
        v = {'q1':np.array([1.,0]), 'a':np.array([.9,.43589]), 'b':np.array([.8,.6]),
             'future':np.array([1.,0])}
        row = dict(target=1, ids=['a','b'], original=[['b',.3]])
        s.rank(row,v)
        self.assertEqual([i for i,_ in row['semantic']],['a','b'])
        self.assertEqual(row['hybrid'][0][0],'b')

    def test_cutoff(self):
        def row(i, value, useful):
            pairs = [['a',value]]
            return dict(target=i, original=pairs, semantic=pairs, hybrid=pairs,
                        useful=useful, risk=[] if useful else ['a'], unclear=False)
        rows = [row(0,.7,['a'])]+[row(i,.3,[]) for i in range(1,40)]+[row(40,.4,['a']),row(41,.8,[])]
        result, anomalies = s.compare(rows)
        tail = result['last20']['C']
        self.assertEqual((tail['threshold'],tail['hits'],tail['false_returns'],tail['risk']),(.7,0,1,1))
        self.assertEqual(result['all']['C']['hits'],1)
        self.assertTrue(any(x['missed'] for x in anomalies))

    def test_encoder(self):
        with tempfile.TemporaryDirectory(dir=s.BASE/'runs') as tmp:
            stats = {}
            v = s.encode({'a':'查询分页结果'*30,'b':'export csv','c':'export csv'},Path(tmp),stats)
            self.assertEqual(stats['split_ids'],['a'])
            self.assertEqual(stats['local_calls'],3)
            self.assertAlmostEqual(float(v['b'] @ v['c']),1.)
            self.assertAlmostEqual(float(v['a'] @ v['a']),1.)


if __name__ == '__main__':
    unittest.main()
