import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess
from experiments.retrieval import transfer02_review as r


def fake(job,bad=False):
    rows=[dict(source=s,target=job['target'],source_ids=['bad' if bad else next(iter(ids))],
               target_id=job['first'],reason='test',**dict.fromkeys(r.OPTIONS,'unknown'))
          for s,ids in job['refs'].items()]
    stream=[dict(type='final',text=json.dumps(dict(pairs=rows))),
            dict(type='step',phase='step_end',usage=dict(totalTokens=12))]
    return CompletedProcess([],0,'\n'.join(map(json.dumps,stream)),'')


class TestReview(unittest.TestCase):
    def setUp(self):
        self.tasks=r.jobs()
        temp=TemporaryDirectory(dir=r.BASE/'runs')
        self.addCleanup(temp.cleanup)
        self.out=Path(temp.name)/'review'

    @patch('experiments.extraction.review_v1.subprocess.run')
    def test_scope_and_repeat(self,submit):
        submit.side_effect=[fake(j) for j in self.tasks.values()]
        r.run(self.tasks,{},self.out)
        stats=r.read(self.out/'summary.json')
        self.assertEqual((stats['recorded_tokens'],len(stats['pairs'])),(24,3))
        with self.assertRaises(FileExistsError):
            r.run(self.tasks,{},self.out)
        self.assertEqual(submit.call_count,2)

    @patch('experiments.extraction.review_v1.subprocess.run')
    def test_stop_invalid(self,submit):
        submit.return_value=fake(self.tasks[5],True)
        with self.assertRaises(SystemExit):
            r.run(self.tasks,{},self.out)
        self.assertEqual(submit.call_count,1)
        self.assertTrue((self.out/'05/response.json').exists())
        self.assertEqual(r.read(self.out/'summary.json')['status'],'incomplete')

    @patch('experiments.extraction.review_v1.subprocess.run')
    def test_failure(self,submit):
        submit.return_value=CompletedProcess([],1,'','')
        with self.assertRaises(SystemExit):
            r.run(self.tasks,{},self.out)
        self.assertEqual(r.read(self.out/'summary.json')['missing_usage'],[5])
        self.assertEqual(submit.call_count,1)
