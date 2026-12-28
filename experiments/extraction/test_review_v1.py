import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from experiments.extraction import pilot
from experiments.extraction import review_v1 as review


def response(job):
    rows = [dict(candidate=c["candidate"], decision="retain", reason="模拟复核",
                 result_ids=c["evidence_ids"], merge_into=None) for c in job["candidates"]]
    return rows


def reply(rows):
    return dict(type="final", text=json.dumps(dict(reviews=rows)))


class Reviews(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.cli = stack.enter_context(patch.object(subprocess, "run"))
        stack.enter_context(patch.object(pilot, "headless_env",
                                          return_value={"DEEPSEEK_MODEL": review.batch.MODEL}))
        self.tasks = review.jobs()
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=pilot.BASE)))
        for name in ["extraction", "reports"]:
            (self.root / name).symlink_to(pilot.BASE / name)
        (self.root / "runs").mkdir()
        stack.enter_context(patch.object(pilot, "BASE", self.root))
        stack.enter_context(patch.object(review, "jobs", return_value=self.tasks))

    def test_blind_preflight(self):
        review.main()
        self.cli.assert_not_called()
        self.assertFalse(list((self.root / "runs").iterdir()))
        self.assertEqual(list(self.tasks), [1, 2, 4, 5, 6, 8, 9, 10])
        reference = review.read(pilot.BASE / "reports/extraction/pilot04-review.json")
        for job in self.tasks.values():
            self.assertNotIn(job["run"], job["task"])
            self.assertNotIn('"expect_empty"', job["task"])
            for ref in reference["decisions"]:
                self.assertNotIn(ref["note"], job["task"])

    def test_coverage_and_evidence(self):
        job = self.tasks[1]
        for change in [dict(candidate=2), dict(candidate=True), dict(decision="guess"),
                       dict(result_ids=["L9.2"]), dict(result_ids=["missing"]),
                       dict(reason="  "), dict(decision="fold", merge_into=1)]:
            rows = response(job)
            rows[0].update(change)
            with self.assertRaises(ValueError):
                review.validate(dict(tools=[], final=[reply(rows)]), job)
        with self.assertRaises(ValueError):
            review.validate(dict(tools=[], final=[reply([])]), job)

    def test_merge_and_cycle(self):
        job = self.tasks[1]
        rows = response(job)
        rows[1].update(decision="fold", merge_into=1)
        self.assertEqual(review.validate(dict(tools=[], final=[reply(rows)]), job), rows)
        rows[0].update(decision="fold", merge_into=2)
        with self.assertRaises(ValueError):
            review.validate(dict(tools=[], final=[reply(rows)]), job)

    def test_full_mock_and_restart(self):
        self.cli.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(reply(response(t))), "")
                                for t in self.tasks.values()]
        review.main(True)
        review.main(True)
        self.assertEqual(self.cli.call_count, 8)
        self.assertEqual(len({c.kwargs["cwd"] for c in self.cli.call_args_list}), 8)
        result = review.read(self.root / "runs" / review.NAME / "comparison.json")
        self.assertEqual(result["matched"], 6)
        self.assertEqual(len(result["rows"]), 14)

    def test_failure_does_not_replay(self):
        self.cli.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(reply([])), ""),
                                subprocess.TimeoutExpired(["dsh"],180)]
        with self.assertRaises(SystemExit):
            review.main(True)
        self.cli.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(reply(response(t))), "")
                                for t in list(self.tasks.values())[2:]]
        with self.assertRaises(SystemExit):
            review.main(True)
        self.assertEqual(self.cli.call_count, 8)
        root = self.root / "runs" / review.NAME
        self.assertEqual(review.read(root / "01/meta.json")["status"], "invalid")
        self.assertEqual(review.read(root / "02/meta.json")["status"], "failed")
        self.assertEqual(len(review.read(root / "comparison.json")["rows"]), 10)

    def test_stop_on_tool_use(self):
        self.cli.return_value = subprocess.CompletedProcess([], 0, '{"type":"tool_call","tool":"bash"}', "")
        with self.assertRaises(SystemExit):
            review.main(True)
        self.cli.assert_called_once()
