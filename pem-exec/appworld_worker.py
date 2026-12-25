"""Stateful JSON-lines worker wrapping one AppWorld task environment.

Protocol (stdin -> stdout, one JSON object per line):
  Startup emits: {"ready": true, "task_id": "...", "max_interactions": N}
  Request:       {"op": "execute", "code": "..."}
  Response:      {"ok": true, "output": "...", "task_completed": bool, "interactions": int}
  Request:       {"op": "close"} -> closes world and exits 0.

Runs with `load_ground_truth=False` so live agent execution never loads answers.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys

MAX_OUTPUT_CHARS = 12000


def _emit(payload: dict, out_stream) -> None:
    out_stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    out_stream.flush()


def main() -> int:
    protocol_out = sys.stdout
    # Keep stdout strictly reserved for JSON-lines RPC; redirect library prints to stderr.
    sys.stdout = sys.stderr

    task_id = os.environ.get("APPWORLD_TASK_ID", "").strip()
    experiment_name = os.environ.get("APPWORLD_EXPERIMENT_NAME", "").strip()
    max_interactions = int(os.environ.get("APPWORLD_MAX_INTERACTIONS", "40"))
    if not task_id or not experiment_name:
        _emit({"ready": False, "error": "APPWORLD_TASK_ID and APPWORLD_EXPERIMENT_NAME are required"}, protocol_out)
        return 2

    from appworld import AppWorld

    world = AppWorld(
        task_id=task_id,
        experiment_name=experiment_name,
        load_ground_truth=False,
        max_interactions=max_interactions,
        timeout_seconds=30,
    )
    try:
        _emit(
            {
                "ready": True,
                "task_id": task_id,
                "experiment_name": experiment_name,
                "max_interactions": max_interactions,
            },
            protocol_out,
        )
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                _emit({"ok": False, "error": f"Invalid JSON request: {exc}"}, protocol_out)
                continue
            op = req.get("op")
            if op == "close":
                _emit({"ok": True, "closed": True}, protocol_out)
                break
            if op != "execute":
                _emit({"ok": False, "error": f"Unsupported op: {op!r}"}, protocol_out)
                continue
            code = req.get("code")
            if not isinstance(code, str):
                _emit({"ok": False, "error": "'code' must be a string"}, protocol_out)
                continue
            with contextlib.redirect_stdout(sys.stderr):
                output = world.execute(code)
            truncated = False
            if len(output) > MAX_OUTPUT_CHARS:
                half = MAX_OUTPUT_CHARS // 2
                output = output[:half] + "\n... [output truncated] ...\n" + output[-half:]
                truncated = True
            _emit(
                {
                    "ok": True,
                    "output": output,
                    "truncated": truncated,
                    "task_completed": bool(world.task_completed()),
                    "interactions": int(world.num_interactions),
                },
                protocol_out,
            )
    finally:
        with contextlib.redirect_stdout(sys.stderr):
            world.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
