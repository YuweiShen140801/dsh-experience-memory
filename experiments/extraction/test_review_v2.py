import json
import tempfile
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch
from experiments.extraction import review_v2 as r
from experiments.extraction.review_v1 import pilot, read


class CompactTests(unittest.TestCase):
    def setUp(self):
        self.tasks = r.jobs()
        self.old = pilot.BASE / "runs" / r.v.NAME

    def test_payload(self):
        for job in self.tasks.values():
            payload = json.loads(job["task"].splitlines()[-1])
            self.assertEqual(set(payload), {"candidates","user_context","tools"})
            events = {e["id"]: e for e in job["events"]}
            results = {a[0]:a for a in payload["tools"]}
            self.assertEqual(set(results), {e["id"] for e in events.values()
                             if e["role"]=="result" and e["text"].strip()})
            for c in job["candidates"]:
                for eid in c["evidence_ids"]:
                    self.assertEqual(results[eid][4], events[eid]["text"])
                    self.assertEqual(results[eid][2], events[events[eid]["call"]]["text"])

    def test_references(self):
        refs=r.references(self.tasks)
        self.assertEqual(sum(a[1]=="user" for a in refs.values()),2)
        self.assertEqual(refs[1,2][0],"retain")
        old = r.score(self.old, r.v.jobs(), refs, False)
        self.assertEqual((len(old["rows"]),old["matched"],old["total_tokens"]), (13,8,96077))

    def test_mock_batch_with_partial_result(self):
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as tmp:
            base=Path(tmp)
            (base/"runs").mkdir()
            (base/"runs"/r.v.NAME).symlink_to(self.old)
            (base/"reports").symlink_to(pilot.BASE/"reports")
            (base/"extraction").symlink_to(pilot.BASE/"extraction")
            oldjobs=r.v.jobs()
            responses=[]
            for n in self.tasks:
                saved=read(self.old/f"{n:02}"/"response.json")
                responses.append(subprocess.CompletedProcess([],0,json.dumps(saved["final"][0]),""))
            with patch.object(pilot,"BASE",base), patch.object(r.v,"jobs",return_value=oldjobs), \
                    patch.object(pilot,"headless_env",return_value={"DEEPSEEK_MODEL":r.v.batch.MODEL}), \
                    patch.object(subprocess,"run",side_effect=responses) as cli:
                for _ in range(2):
                    with self.assertRaises(SystemExit):
                        r.v.execute(True,r.NAME,r.PROMPT,lambda:self.tasks,r.validate,r.compare)
                self.assertEqual(cli.call_count,8)
            root=base/"runs"/r.NAME
            self.assertEqual(read(root/"08/meta.json")["status"],"partial")
            self.assertEqual(len(read(root/"comparison.json")["rows"]),13)
