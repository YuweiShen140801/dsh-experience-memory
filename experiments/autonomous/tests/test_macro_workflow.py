"""Unit tests for domain-agnostic DSH failure-trailer detection and Macro Workflow Skeleton."""
import unittest

from experiments.autonomous.macro_workflow import (
    build_macro_skeleton,
    extract_document_outline,
    is_tool_failure,
    validate_macro_workflow,
)


class MacroWorkflowTest(unittest.TestCase):
    def test_dsh_failure_trailers(self):
        self.assertEqual(is_tool_failure(True, "ok")[0], True)
        self.assertEqual(is_tool_failure(False, "done\n[exit code: 0]")[0], False)
        self.assertEqual(is_tool_failure(False, "ModuleNotFoundError\n[exit code: 1]")[0], True)
        self.assertEqual(is_tool_failure(False, "Fatal error\n[killed by signal: SIGTRAP]")[0], True)
        self.assertEqual(is_tool_failure(False, "job\n[status: failed, exit code: 2]")[0], True)
        self.assertEqual(is_tool_failure(False, "job\n[status: completed, exit code: 0]")[0], False)

    def test_outline_extracts_headings_and_rules_and_scrubs_home(self):
        doc = "\n".join([
            "# Project Guide",
            "Long prose " + "x" * 1800,
            "## Phase 1: Inspect",
            "1. **Check inputs**: verify files under /Users/alice/work",
            "- [ ] Run validation before release",
            "| Stage | Output |",
            "|---|---|",
            "| Build | dist/ |",
        ])
        out = extract_document_outline(doc, max_chars=800)
        self.assertIn("# Project Guide", out)
        self.assertIn("## Phase 1: Inspect", out)
        self.assertIn("/Users/<user>/work", out)
        self.assertNotIn("/Users/alice", out)

    def test_macro_skeleton_privacy_and_validation(self):
        rows = [
            {"type": "user/message", "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "Build release package"}]}},
            {"type": "tool/call", "data": {"turn": 1, "step": 1, "callId": "c1", "name": "read", "arguments": '{"file_path":"docs/GUIDE.md"}'}},
            {"type": "tool/result", "data": {"turn": 1, "step": 1, "message": {"toolCallId": "c1", "isError": False, "content": [{"type": "text", "text": "# Guide\n" + "a" * 400}]}}},
            {"type": "tool/call", "data": {"turn": 1, "step": 2, "callId": "c2", "name": "bash", "arguments": '{"description":"Run build","command":"make build"}'}},
            {"type": "tool/result", "data": {"turn": 1, "step": 2, "message": {"toolCallId": "c2", "isError": False, "content": [{"type": "text", "text": "err\n[exit code: 1]"}]}}},
            {"type": "tool/call", "data": {"turn": 1, "step": 3, "callId": "c3", "name": "read", "arguments": '{"file_path":"secret.txt"}'}},
            {"type": "tool/result", "data": {"turn": 1, "step": 3, "message": {"toolCallId": "c3", "isError": False, "content": [{"type": "text", "text": "owner alice@example.com"}]}}},
            {"type": "tool/call", "data": {"turn": 2, "step": 1, "callId": "c4", "name": "write", "arguments": '{"file_path":"MyBigProjectDir/output/report.md","content":"ok"}'}},
            {"type": "tool/result", "data": {"turn": 2, "step": 1, "message": {"toolCallId": "c4", "isError": False, "content": [{"type": "text", "text": "Created"}]}}},
        ]
        built = build_macro_skeleton(rows)
        self.assertEqual(built["stats"]["trailer_failures_caught"], 1)
        self.assertEqual(built["stats"]["isolated_calls"], 1)
        self.assertFalse(built["stats"]["sensitive_in_payload"])
        self.assertNotIn("alice@example.com", str(built["macro_payload"]))

        # Reference-only workflow must be rejected; reference + executed phase accepted
        mmap = built["milestone_map"]
        ref_id = next(k for k, v in mmap.items() if v["kind"] == "reference")
        ok_phase = next(k for k, v in mmap.items() if v["kind"] == "phase" and v["ok"])
        base = {
            "action": "add", "kind": "workflow", "title": "标准构建发布流程",
            "when": "构建并发布项目包时", "unless": ["单测调试"],
            "steps": ["先读指南", "再产出报告"], "checks": ["核对产物"],
            "basis": "已读取指南并成功写出报告",
            "retrieval": {"zh": ["项目构建发布流程"], "en": ["project build release workflow"]},
        }
        self.assertEqual(validate_macro_workflow({**base, "refs": [ref_id]}, mmap)[0], False)
        ok, reason, rec = validate_macro_workflow({**base, "refs": [ref_id, ok_phase]}, mmap)
        self.assertTrue(ok, reason)
        self.assertEqual(rec["kind"], "workflow")
        self.assertEqual(rec["trustLevel"], "active")


if __name__ == "__main__":
    unittest.main()
