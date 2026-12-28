import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experiments.extraction import pilot
from experiments.common import trace_io


def lines(*rows):
    return "\n".join(map(json.dumps, rows)).encode()


def claude(node, parent, part):
    return dict(uuid=node, parentUuid=parent,
                message=dict(role="user" if part["type"] == "tool_result" else "assistant", content=[part]))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.call = claude("c", None, dict(type="tool_use", name="Read", id="x", input={"path":"sample"}))
        self.result = claude("r", "c", dict(type="tool_result", tool_use_id="x", content="output"))

    def test_reversed_and_unknown_status(self):
        events = trace_io.normalize(lines(self.result, self.call), "claude_code")["events"]
        self.assertEqual(events[0]["call"], "L2.1")
        self.assertEqual(events[0]["status"], "unknown")
        self.assertEqual(events[1]["result"], "L1.1")

    def test_wrong_branch_or_duplicate_id(self):
        for rows in [(self.call, dict(self.result,parentUuid=None)),
                     (self.call, self.result, dict(self.call,uuid="dup")),
                     (dict(self.call,uuid=None), dict(self.result,parentUuid=None))]:
            events = trace_io.normalize(lines(*rows), "claude_code")["events"]
            self.assertTrue(all(e["link"] == "unpaired" for e in events))

    def test_rejection(self):
        self.result["message"]["content"][0].update(is_error=True, content="User rejected this action")
        events = trace_io.normalize(lines(self.call,self.result), "claude_code")["events"]
        self.assertEqual(events[1]["status"], "rejected")

    def test_cursor_missing_results(self):
        row = {"role":"assistant", "message":{"content":[{"type":"tool_use","name":"Read","input":{}},
            {"type":"thinking","text":"omit"}, {"type":"text","text":"ok"}]}}
        events = trace_io.normalize(lines(row), "cursor")["events"]
        self.assertEqual([e["role"] for e in events], ["call","assistant"])
        self.assertEqual(events[0]["link"],"unpaired")

    def test_opencode_embedded_pair(self):
        part = dict(type="tool", tool="search", callID="test", state=dict(status="error",input={},error="failed"))
        raw = json.dumps({"messages":[{"info":{"role":"assistant"}, "parts":[part]}]}).encode()
        events = trace_io.normalize(raw, "opencode")["events"]
        self.assertEqual(events[1]["call"],events[0]["id"])
        self.assertEqual(events[1]["status"],"error")

    def test_pi_pair_uses_ids(self):
        a = dict(type="toolCall",name="read",id="1",arguments={"path":"abc"})
        r = dict(role="toolResult",toolName="read",toolCallId="1",isError=False,content=[{"type":"text","text":"ok"}])
        data = lines(dict(id="n",message=dict(role="assistant",content=[a,dict(a,id="2")])),
                     dict(id="m",parentId="n",message=r))
        events = trace_io.normalize(data, "pi")["events"]
        self.assertEqual(events[2]["call"],"L1.1")
        self.assertEqual(events[1]["link"],"unpaired")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        name = json.loads((pilot.BASE/"datasets/pilot03/cases.json").read_bytes())["cases"][0]["file"]
        self.sample = json.loads((pilot.BASE/"datasets/pilot03"/name).read_bytes())
        self.previous = json.loads((pilot.BASE/"datasets/pilot02"/name).read_bytes())
        self.record = dict(kind="strategy",title="test",when="test",preconditions=[],unless=[],
                           content=["test"],checks=["test"],expectedEffect="test")

    def reply(self, ids):
        return json.dumps({"candidates":[{"record":self.record,"evidence_ids":ids}]})

    def test_unchanged_input(self):
        self.assertEqual(pilot.task_text("", self.sample), pilot.task_text("", self.previous))

    def test_result_ids_only(self):
        result = pilot.validate(self.reply(["L15.1","L17.1"]),self.sample["events"],version="v4")
        self.assertEqual([x["call"] for x in result["candidates"][0]["links_from_trace"]],["L14.2","L16.2"])
        for ids in [[],["L14.2"],["L17.1","L17.1"],["L5.1"],["unknown"],[{}]]:
            with self.assertRaises(ValueError):
                pilot.validate(self.reply(ids),self.sample["events"],version="v4")
        with self.assertRaises(ValueError):
            pilot.validate(self.reply(["L15.1"]), self.sample["events"],version="v3")

    def test_no_guessing(self):
        for changes in [{"call":"L16.2"},{"key":"bad"},{"text":""},{"link":"unpaired"},{"status":"bad"}]:
            events = [dict(e,**changes) if e["id"]=="L15.1" else e for e in self.sample["events"]]
            with self.assertRaises(ValueError):
                pilot.validate(self.reply(["L15.1"]), events, version="v4")

    def test_truncated_flag(self):
        result = pilot.validate(self.reply(["L7.1"]), self.sample["events"], version="v4")
        self.assertTrue(result["candidates"][0]["links_from_trace"][0]["truncated"])
        call_trunc = [dict(e, truncated=True) if e["id"] == "L14.2" else e for e in self.sample["events"]]
        result2 = pilot.validate(self.reply(["L15.1"]), call_trunc, version="v4")
        self.assertTrue(result2["candidates"][0]["links_from_trace"][0]["truncated"])

    def test_offline_v4_batch(self):
        stream = json.dumps({"type":"final","text":self.reply(["L17.1"]),"reason":{"kind":"completed"}})
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ("datasets", "common", "extraction"):
                (root/name).symlink_to(pilot.BASE/name)
            with patch.object(pilot,"BASE",root), patch.object(subprocess,"run") as mock, \
                    patch.object(pilot,"headless_env",return_value={"DEEPSEEK_MODEL":"test"}):
                mock.return_value = subprocess.CompletedProcess([],0,stream,"")
                pilot.batch(version="v4",offline=True)
                mock.assert_not_called()
                pilot.batch(version="v4")
                pilot.batch(version="v4")
                mock.assert_called_once()
                self.assertIn("evidence_ids",mock.call_args.kwargs["input"])
            folder, = (root/"runs").iterdir()
            saved = json.loads((folder/"candidates.json").read_bytes())
            self.assertEqual(saved["candidates"][0]["links_from_trace"][0]["call"],"L16.2")
            self.assertNotIn("links_from_trace",(folder/"response.json").read_text())
