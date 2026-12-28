import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from experiments.extraction import batch_v4 as batch
from experiments.extraction import pilot


def output(text='{"candidates":[]}'):
    logs = [dict(phase="step_end", type="step", usage={"totalTokens": 41}),
            dict(type="final", text=text, reason=dict(kind="completed"))]
    return subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, logs)), "")


class FrozenPilotTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.stdout = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=pilot.BASE)))
        for name in ("common", "extraction"):
            (self.root / name).symlink_to(pilot.BASE / name)
        (self.root / "datasets").mkdir()
        (self.root / "datasets/pilot01").symlink_to(pilot.BASE / "datasets/pilot01")
        shutil.copytree(pilot.BASE / "datasets" / batch.GROUP, self.root / "datasets" / batch.GROUP)
        stack.enter_context(patch.object(pilot, "BASE", self.root))
        env = {"DEEPSEEK_MODEL": batch.MODEL, "DEEPSEEK_API_KEY": "fake"}
        stack.enter_context(patch.object(pilot, "headless_env", return_value=env))
        self.cli = stack.enter_context(patch.object(subprocess, "run", return_value=output()))

    def test_preflight_and_controls(self):
        batch.batch()
        self.cli.assert_not_called()
        self.assertFalse((self.root / "runs").exists())
        plan = batch.read(self.root / "datasets" / batch.GROUP / "cases.json")
        prompt, samples = batch.load_batch(plan)
        self.assertEqual(len(samples), 10)
        self.assertEqual(len({case["harness"] for case in plan["cases"]}), 4)
        for case in plan["cases"]:
            sample = json.loads(samples[case["session"]])
            task = pilot.task_text(prompt, sample)
            self.assertNotIn('"expect_empty"', task)
            self.assertNotIn('"links_from_trace"', task)
            self.assertEqual(len(task), case["input_chars"])
            self.assertEqual(case["expect_empty"], not case["visible_results"])

    def test_no_resubmission_or_shared_workspaces(self):
        batch.batch(True)
        batch.batch(True)
        self.assertEqual(self.cli.call_count, 10)
        self.assertEqual(len({c.kwargs["cwd"] for c in self.cli.call_args_list}), 10)
        self.assertIn("410 Token", self.stdout.getvalue())
        self.assertIn("通过且为空 2/2", self.stdout.getvalue())

    def test_tamper_last_case_detected_before_first_call(self):
        (self.root / "datasets" / batch.GROUP / "inputs/10.json").write_text("{}")
        with self.assertRaises(ValueError):
            batch.batch(True)
        self.cli.assert_not_called()

    def test_invalid_answer_kept_once_and_rest_continue(self):
        self.cli.side_effect = [output("bad json")] + [output()] * 9
        for _ in range(2):
            with self.assertRaisesRegex(SystemExit, "部分样本"):
                batch.batch(True)
        self.assertEqual(self.cli.call_count, 10)
        self.assertEqual(len(list(self.root.glob("runs/*/response.json"))), 10)
        self.assertEqual(len(list(self.root.glob("runs/*/candidates.json"))), 9)

    def test_transport_failure_stops_batch(self):
        self.cli.side_effect = [output(), subprocess.TimeoutExpired(["dsh"], 180)]
        with self.assertRaises(SystemExit):
            batch.batch(True)
        self.assertEqual(self.cli.call_count, 2)
        self.assertEqual(len(list(batch.history())), 2)

    def test_interruption_resume_skips_started_session(self):
        self.cli.side_effect = [output(), KeyboardInterrupt()] + [output()] * 8
        with self.assertRaises(KeyboardInterrupt):
            batch.batch(True)
        with self.assertRaisesRegex(SystemExit, "部分样本"):
            batch.batch(True)
        self.assertEqual(len({c.kwargs["input"] for c in self.cli.call_args_list}), 10)
        self.assertEqual(self.cli.call_count, 10)

    def test_concurrent_launch_blocked(self):
        with (self.root / "datasets" / batch.GROUP / "cases.json").open("rb") as handle:
            batch.fcntl.flock(handle, batch.fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                batch.batch(True)
        self.cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()
