"""Reusable AppWorld runner + official evaluator bridge for DSH headless & PEM.

Runs AppWorld tasks inside isolated `DSH_HOME` environments where:
  - Built-in filesystem/bash/web tools are disabled (zero access to ground truth).
  - Arm A exposes only `appworld_execute`.
  - Arm P exposes `appworld_execute` + unmodified PEM v0.4.2 tools (no prompt hint).
  - Official AppWorld `evaluate_task()` scores database state & collateral damage.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess

import harness as h

APPWORLD_VENV_PY = h.BASE / ".venv" / "bin" / "python"
APPWORLD_DATA_DIR = h.BASE / "appworld-data"
APPWORLD_PLUGIN_DIR = h.BASE / "appworld-plugin"
APPWORLD_WORKER = h.BASE / "appworld_worker.py"
# AppWorld 0.1.3 checks `"memory" in db_path` to detect in-memory SQLite.
# Since this repo is named `dsh-experience-memory`, expose `appworld-data`
# through a symlink whose path does not contain the substring "memory".
APPWORLD_SAFE_LINK = Path("/tmp/pem-aw-root")


def ensure_appworld_root() -> Path:
    """Return a path to `pem-exec/appworld-data` without 'memory' in its string."""
    if not (APPWORLD_DATA_DIR / "data").is_dir():
        raise FileNotFoundError(f"AppWorld data not found at {APPWORLD_DATA_DIR / 'data'}")
    if APPWORLD_SAFE_LINK.is_symlink() or APPWORLD_SAFE_LINK.exists():
        if APPWORLD_SAFE_LINK.resolve() != APPWORLD_DATA_DIR.resolve():
            APPWORLD_SAFE_LINK.unlink()
            APPWORLD_SAFE_LINK.symlink_to(APPWORLD_DATA_DIR.resolve())
    else:
        APPWORLD_SAFE_LINK.symlink_to(APPWORLD_DATA_DIR.resolve())
    return APPWORLD_SAFE_LINK


def appworld_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    root = ensure_appworld_root()
    cache = root / "cache"
    ipython_dir = cache / "ipython"
    ipython_dir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "APPWORLD_ROOT": str(root),
        "APPWORLD_CACHE": str(cache),
        "IPYTHONDIR": str(ipython_dir),
    }
    if extra:
        env.update(extra)
    return env


def _run_appworld_py(code: str) -> dict:
    proc = subprocess.run(
        [str(APPWORLD_VENV_PY), "-c", code],
        env=appworld_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"AppWorld helper failed:\nstdout={proc.stdout[-800:]}\nstderr={proc.stderr[-800:]}")
    return json.loads(proc.stdout)


def load_task_meta(task_id: str) -> dict:
    """Load public task prompt metadata (`load_ground_truth=False`)."""
    code = (
        "import json; from appworld.task import Task; "
        f"t = Task.load({task_id!r}, load_ground_truth=False); "
        "s = t.supervisor; "
        "print(json.dumps({"
        "'task_id': t.id, "
        "'instruction': t.instruction, "
        "'datetime': str(t.datetime), "
        "'allowed_apps': list(t.allowed_apps), "
        "'supervisor': {"
        "'first_name': s.first_name, 'last_name': s.last_name, "
        "'email': s.email, 'phone_number': s.phone_number"
        "}"
        "}, ensure_ascii=False))"
    )
    return _run_appworld_py(code)


def list_scenarios(split: str) -> list[dict]:
    """List scenario groups and their 3 task variants for a split (offline)."""
    code = f"""
import json
from collections import defaultdict
from appworld.task import Task, load_task_ids, task_id_to_generator_id

ids = load_task_ids({split!r})
groups = defaultdict(list)
for tid in ids:
    groups[task_id_to_generator_id(tid)].append(tid)
out = []
for gid, tids in groups.items():
    t = Task.load(tids[0], load_ground_truth=True)
    meta = (t.ground_truth.metadata or {{}}) if t.ground_truth else {{}}
    out.append({{
        "scenario_id": gid,
        "task_ids": tids,
        "difficulty": meta.get("difficulty"),
        "num_apps": meta.get("num_apps"),
        "sample_instruction": t.instruction,
    }})
print(json.dumps({{"split": {split!r}, "scenarios": out}}, ensure_ascii=False))
"""
    return _run_appworld_py(code)["scenarios"]


def build_task_prompt(meta: dict) -> str:
    """Build an unbiased AppWorld task prompt (never mentions PEM or experience tools)."""
    sup = meta["supervisor"]
    return (
        "You are acting on behalf of the supervisor below inside the AppWorld environment.\n"
        f"Supervisor: {sup['first_name']} {sup['last_name']}\n"
        f"Email: {sup['email']}\n"
        f"Phone: {sup['phone_number']}\n"
        f"Current time: {meta['datetime']}\n\n"
        f"Task instruction:\n{meta['instruction']}\n\n"
        "Use the `appworld_execute` tool to run Python code in the AppWorld sandbox.\n"
        "- Inspect available apps and API docs with `apis.api_docs.show_app_descriptions()`, "
        "`apis.api_docs.show_api_descriptions(app_name=...)`, and `apis.api_docs.show_api_doc(app_name=..., api_name=...)`.\n"
        "- Call app APIs via `apis.<app_name>.<api_name>(...)` and obtain credentials from "
        "`apis.supervisor.show_account_passwords()` when login is required.\n"
        "- Check pagination (e.g., `page_index` / `page_limit`) whenever listing items so nothing is missed.\n"
        "- When the task is fully solved, call `apis.supervisor.complete_task(answer=...)` "
        "(pass `answer` if the task asks for a value, or `status='success'` if no answer string is requested) "
        "and then summarize your result concisely."
    )


def evaluate_appworld_task(task_id: str, experiment_name: str) -> dict:
    """Run AppWorld's official deterministic evaluator for one completed task."""
    code = (
        "import json, os; "
        "from appworld.evaluator import evaluate_task; "
        "from appworld.common.path_store import path_store; "
        f"ev = evaluate_task(task_id={task_id!r}, experiment_name={experiment_name!r}, suppress_errors=True); "
        f"log_path = os.path.join(path_store.experiment_outputs, {experiment_name!r}, 'tasks', {task_id!r}, 'logs', 'api_calls.jsonl'); "
        "api_calls = sum(1 for ln in open(log_path) if ln.strip()) if os.path.isfile(log_path) else 0; "
        "print(json.dumps({"
        "'success': bool(ev.success), "
        "'pass_count': int(ev.pass_count), "
        "'fail_count': int(ev.fail_count), "
        "'difficulty': ev.difficulty, "
        "'api_call_count': api_calls, "
        "'passes': ev.passes, "
        "'failures': ev.failures"
        "}, ensure_ascii=False))"
    )
    return _run_appworld_py(code)


def run_task(
    dsh_home: Path,
    workspace_dir: Path,
    task_id: str,
    *,
    arm: str,
    experiment_name: str,
    base_url: str,
    api_key: str,
    model: str,
    max_interactions: int = 35,
    timeout: int = 240,
) -> dict:
    """Execute one AppWorld task via DSH headless and score it objectively."""
    if arm not in ("A", "P"):
        raise ValueError(f"Unsupported arm: {arm!r}")
    meta = load_task_meta(task_id)
    prompt = build_task_prompt(meta)
    root = ensure_appworld_root()
    cache = root / "cache"
    ipython_dir = cache / "ipython"
    ipython_dir.mkdir(parents=True, exist_ok=True)

    run_out = h.run_headless_task(
        dsh_home,
        workspace_dir,
        prompt,
        base_url=base_url,
        api_key=api_key,
        model=model,
        permission_mode="read-only",
        approval_policy="never",
        disable_builtin_tools=True,
        extra_env={
            "APPWORLD_ROOT": str(root),
            "APPWORLD_CACHE": str(cache),
            "IPYTHONDIR": str(ipython_dir),
            "APPWORLD_PYTHON": str(APPWORLD_VENV_PY.absolute()),
            "APPWORLD_WORKER_SCRIPT": str(APPWORLD_WORKER.resolve()),
            "APPWORLD_TASK_ID": task_id,
            "APPWORLD_EXPERIMENT_NAME": experiment_name,
            "APPWORLD_MAX_INTERACTIONS": str(max_interactions),
        },
        timeout=timeout,
    )
    session_id = run_out["stream"]["session_id"]
    audit = h.audit_session(dsh_home, session_id) if session_id else None
    dbs_dir = APPWORLD_DATA_DIR / "experiments" / "outputs" / experiment_name / "tasks" / task_id / "dbs"
    if dbs_dir.is_dir():
        evaluation = evaluate_appworld_task(task_id, experiment_name)
    else:
        evaluation = {
            "success": False,
            "pass_count": 0,
            "fail_count": None,
            "difficulty": None,
            "api_call_count": 0,
            "error": "No AppWorld execution state saved (appworld_execute was not called or run aborted)",
        }
    return {
        "task_id": task_id,
        "arm": arm,
        "experiment_name": experiment_name,
        "returncode": run_out["returncode"],
        "elapsed_ms": run_out["elapsed_ms"],
        "stderr_tail": run_out["stderr_tail"],
        "evaluation": evaluation,
        "audit": audit,
    }


def main() -> int:
    cli = argparse.ArgumentParser(description="AppWorld offline scenario inspector for pem-exec.")
    sub = cli.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list-scenarios", help="List AppWorld scenarios for a split (0 LLM calls)")
    p_list.add_argument("--split", choices=("train", "dev", "test_normal", "test_challenge"), default="dev")
    p_list.add_argument("--limit", type=int, default=10)
    args = cli.parse_args()
    if args.cmd == "list-scenarios":
        rows = list_scenarios(args.split)[: args.limit]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
