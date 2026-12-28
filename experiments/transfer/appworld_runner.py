"""E3-04 AppWorld 完整任务迁移

Reusable AppWorld runner + official evaluator bridge for DSH headless & PEM.

Runs AppWorld tasks inside isolated `DSH_HOME` environments where:
  - Built-in filesystem/bash/web tools are disabled (zero access to ground truth).
  - W and W+P receive the same frozen Weimates context and appworld_execute.
  - Only W+P adds unmodified PEM v0.4.2 tools (no retrieval hint).
  - A/P remain available for isolated diagnostics, outside the primary comparison.
  - Official AppWorld `evaluate_task()` scores database state & collateral damage.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from experiments.common import harness as h

PRIMARY_ARMS = ("W", "W+P")
PEM_TOOLS = {"experience_" + name for name in ("search", "get", "list", "ping", "record", "review", "delete")}

APPWORLD_VENV_PY = h.BASE / ".venv" / "bin" / "python"
APPWORLD_DATA_DIR = h.BASE / "datasets/appworld-data"
APPWORLD_PLUGIN_DIR = h.BASE / "plugins/appworld"
W_PLUGIN_DIR = h.BASE / "plugins/weimates-memory"
APPWORLD_WORKER = h.BASE / "transfer/appworld_worker.py"
# AppWorld 0.1.3 checks `"memory" in db_path` to detect in-memory SQLite.
# Since this repo is named `dsh-experience-memory`, expose `appworld-data`
# through a symlink whose path does not contain the substring "memory".
APPWORLD_SAFE_LINK = Path("/tmp/pem-aw-root")


def ensure_appworld_root() -> Path:
    """Return a path to `experiments/datasets/appworld-data` without 'memory' in its string."""
    if not (APPWORLD_DATA_DIR / "data").is_dir():
        raise FileNotFoundError(f"AppWorld data not found at {APPWORLD_DATA_DIR / 'data'}")
    target = APPWORLD_DATA_DIR.resolve()
    legacy = h.REPO_ROOT / "pem-exec/appworld-data"
    if APPWORLD_SAFE_LINK.is_symlink() and APPWORLD_SAFE_LINK.readlink() == legacy:
        # Migrate only this checkout's own obsolete AppWorld alias.
        APPWORLD_SAFE_LINK.unlink()
    if not APPWORLD_SAFE_LINK.is_symlink() and not APPWORLD_SAFE_LINK.exists():
        APPWORLD_SAFE_LINK.symlink_to(target)
    if not APPWORLD_SAFE_LINK.is_symlink() or APPWORLD_SAFE_LINK.resolve() != target:
        raise FileExistsError(f"Conflicting AppWorld alias: {APPWORLD_SAFE_LINK}")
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


def freeze_w(snapshot: dict, query: str) -> dict:
    """Only the supplied, de-identified learning snapshot is visible to the selector."""
    proc = subprocess.run(
        [sys.executable, "-B", str(W_PLUGIN_DIR / "freeze.py")],
        input=json.dumps({**snapshot, "query": query}), text=True,
        capture_output=True, timeout=45,
    )
    if proc.returncode:
        raise RuntimeError("W preparation failed: " + proc.stderr[-400:])
    return json.loads(proc.stdout)


def build_task_prompt(meta: dict) -> str:
    """The task is identical across arms. W is a separate DSH system section."""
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
    w_context: str | None = None,
    experiment_name: str,
    base_url: str,
    api_key: str,
    model: str,
    max_interactions: int = 35,
    timeout: int = 240,
) -> dict:
    """Execute one AppWorld task via DSH headless and score it objectively."""
    if arm not in (*PRIMARY_ARMS, "A", "P"):
        raise ValueError(f"Unsupported arm: {arm!r}")
    if (arm in PRIMARY_ARMS) != (w_context is not None):
        raise ValueError("Only W and W+P require a frozen Weimates context")
    meta = load_task_meta(task_id)
    prompt = build_task_prompt(meta)
    digest = ""
    if w_context is not None:
        home = h.assert_isolated_dsh_home(dsh_home)
        with (home / "w-context.txt").open("x", encoding="utf-8") as out:
            out.write(w_context)
        digest = sha256(w_context.encode()).hexdigest()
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
        extra_patches=[h.BASE / "transfer/appworld-context.patch.yml"],
        extra_env={
            "PEM_W_SHA256": digest,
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
    audit = h.audit_session(dsh_home, session_id, expected_w=w_context) if session_id else None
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
        "prompt_sha256": sha256(prompt.encode()).hexdigest(),
        "w_sha256": sha256(w_context.encode()).hexdigest() if w_context else None,
        "experiment_name": experiment_name,
        "returncode": run_out["returncode"],
        "elapsed_ms": run_out["elapsed_ms"],
        "stderr_tail": run_out["stderr_tail"],
        "evaluation": evaluation,
        "audit": audit,
    }


def _arm_metrics(result: dict) -> dict:
    arm, audit, ev = result["arm"], result["audit"], result["evaluation"]
    if result["returncode"] or not audit or not audit["completed"] or not audit.get("w_verified"):
        raise ValueError(f"{arm}: incomplete execution")
    expected = {"appworld_execute"} | (PEM_TOOLS if arm == "W+P" else set())
    if set(audit["all_tools"]) != expected or not set(audit["tool_counts"]) <= expected:
        raise ValueError(f"{arm}: unexpected tool exposure")
    # A completed answer without executing the task is a task failure.
    if ev.get("error") and audit["tool_counts"].get("appworld_execute"):
        raise ValueError(f"{arm}: missing execution state after tool use")
    return {
        "success": ev["success"],
        # One response per model step with retries and session titles disabled.
        "model_requests": audit["assistant_messages"],
        "total_tokens": audit["usage"].get("totalTokens"),
        "elapsed_ms": result["elapsed_ms"],
        "api_calls": ev["api_call_count"],
        "steps": audit["steps"],
        "pem_searches": audit["tool_counts"].get("experience_search", 0),
    }


def compare_pair(w: dict, wp: dict) -> dict:
    """Validate the paired intervention before reporting W+P minus W."""
    if (w["arm"], wp["arm"]) != PRIMARY_ARMS:
        raise ValueError("Expected W and W+P in that order")
    for key in ("task_id", "prompt_sha256", "w_sha256"):
        if not w.get(key) or w[key] != wp.get(key):
            raise ValueError(f"Missing or mismatched {key}")
    if w["experiment_name"] == wp["experiment_name"]:
        raise ValueError("AppWorld outputs must be independent")
    metrics = {result["arm"]: _arm_metrics(result) for result in (w, wp)}
    for key in ("models", "providers"):
        if w["audit"][key] != wp["audit"][key]:
            raise ValueError(f"Mismatched {key}")
    delta = int(metrics["W+P"]["success"]) - int(metrics["W"]["success"])
    return {
        "comparison": "W+P vs W",
        "task_id": w["task_id"],
        "w_sha256": w["w_sha256"],
        "prompt_sha256": w["prompt_sha256"],
        "arms": metrics,
        "success_delta": delta,
        "outcome": {-1: "regressed", 0: "unchanged", 1: "improved"}[delta],
    }


def run_pair(
    task_id: str, *, w_snapshot: dict, experiences: list[dict], source_id: str,
    base_url: str, api_key: str, model: str, max_interactions: int = 35,
    timeout: int = 240, mock: bool = False,
) -> dict:
    """Run one primary pair from the same frozen learning history in fresh stores."""
    if (not isinstance(w_snapshot, dict) or not source_id.strip()
            or set(w_snapshot) - {"profile", "memory", "soul", "budget_tokens"}
            or not all(isinstance(w_snapshot.get(k), str) for k in ("profile", "memory"))
            or not isinstance(w_snapshot.get("soul", ""), str)
            or not (w_snapshot["profile"].strip() or w_snapshot["memory"].strip())):
        raise ValueError("Provide a non-empty W snapshot and its learning source")
    budget = w_snapshot.get("budget_tokens", 16384)
    if type(budget) is not int or budget <= 0:
        raise ValueError("Invalid W token budget")
    if source_id.strip() == task_id.strip():
        raise ValueError("The target cannot be the learning source")
    for spec in experiences:
        h.build_experience_item(spec, "preflight", state=spec.get("state", "probation"))
    selection = freeze_w(w_snapshot, load_task_meta(task_id)["instruction"])
    w_context = selection["text"]
    run_id = datetime.now(timezone.utc).strftime("aw-pair-%Y%m%dT%H%M%S%fZ")
    run_dir = h.BASE / "runs/appworld" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)

    def save(name, value):
        (run_dir / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    save("inputs.json", {
        "task_id": task_id, "source_id": source_id, "w_snapshot": w_snapshot, "w_selection": selection,
        "experiences": experiences, "model": model, "max_interactions": max_interactions,
        "timeout": timeout, "mock": mock, "order": PRIMARY_ARMS,
    })
    results = {}
    try:
        for arm in PRIMARY_ARMS:
            enable_pem = arm == "W+P"
            home, workspace = run_dir / arm / "home", run_dir / arm / "workspace"
            workspace.mkdir(parents=True)
            h.init_isolated_dsh_home(home, enable_pem=enable_pem,
                                     extra_bundles=[APPWORLD_PLUGIN_DIR, W_PLUGIN_DIR], disable_retry=True)
            h.register_workspaces(home, [workspace])
            if enable_pem:
                h.seed_experiences(home, workspace, experiences)
            result = run_task(
                home, workspace, task_id, arm=arm, w_context=w_context,
                experiment_name=f"_{run_id}_{'WP' if enable_pem else 'W'}",
                base_url=base_url, api_key=api_key, model=model,
                max_interactions=max_interactions, timeout=timeout,
            )
            save(f"{arm}.json", result)
            results[arm] = result
            _arm_metrics(result)  # Stop before the next call on an invalid setup.
        summary = compare_pair(results["W"], results["W+P"])
        summary.update(run_id=run_id, source_id=source_id, mock=mock, w_mode="plugin-v1",
                       tokenizer=selection["tokenizer"], budget_tokens=selection["budget_tokens"])
        save("comparison.json", summary)
        return summary
    except Exception as exc:
        save("anomalies.json", {"arm": arm, "error": type(exc).__name__, "results": list(results)})
        raise


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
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
