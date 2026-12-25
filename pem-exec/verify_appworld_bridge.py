"""Zero-cost end-to-end verification of the DSH headless + AppWorld + PEM bridge.

Uses the local MockOpenAIServer (0 paid LLM calls) to run real AppWorld task
`50e1ac9_1` through both Arm A (no PEM) and Arm P (PEM v0.4.2 + seeded probation
experience), proving:
  1. Built-in bash/fs/web tools are disabled (no access to ground truth files).
  2. Arm A exposes ONLY `['appworld_execute']` and an incorrect solution is
     objectively graded `success=False` by AppWorld's official evaluator.
  3. Arm P exposes ONLY `['appworld_execute']` + 7 PEM tools, retrieves the
     seeded probation experience, executes real AppWorld API calls, and a valid
     completion is objectively graded `success=True` by AppWorld's evaluator.
  4. All session logs, tool counts, PEM calls, and token usage are audited cleanly.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import shutil
import sys
import time

import appworld_runner as aw
import harness as h
from verify_phase0 import MockOpenAIServer, _check, _wire_pem_tools

TASK_ID = "50e1ac9_1"
REPORTS_DIR = h.BASE / "reports"
RUNS_DIR = h.BASE / "runs"


def _wire_all_tools(requests: list[dict]) -> list[str]:
    if not requests:
        return []
    return sorted(t.get("function", {}).get("name", "") for t in requests[0].get("tools", []))


def run_bridge_verify() -> dict:
    started = time.monotonic()
    run_id = datetime.now(timezone.utc).strftime("aw-bridge-%Y%m%dT%H%M%S%fZ")
    run_dir = RUNS_DIR / run_id
    dsh_a = run_dir / "dsh-home-A"
    dsh_p = run_dir / "dsh-home-P"
    ws_a = run_dir / "workspaces" / "ws_a"
    ws_p = run_dir / "workspaces" / "ws_p"
    ws_a.mkdir(parents=True, exist_ok=True)
    ws_p.mkdir(parents=True, exist_ok=True)

    # Install appworld-plugin into both A and P; PEM v0.4.2 only into P.
    h.init_isolated_dsh_home(dsh_a, enable_pem=False, extra_bundles=[aw.APPWORLD_PLUGIN_DIR], disable_retry=True)
    h.init_isolated_dsh_home(dsh_p, enable_pem=True, extra_bundles=[aw.APPWORLD_PLUGIN_DIR], disable_retry=True)
    h.register_workspaces(dsh_a, [ws_a])
    h.register_workspaces(dsh_p, [ws_p])

    seeded = h.seed_experiences(
        dsh_p,
        ws_p,
        [
            {
                "kind": "workflow",
                "state": "probation",
                "title": "Query all Spotify libraries with login and pagination",
                "when": "Finding top played songs across Spotify song, album, and playlist libraries",
                "preconditions": ["Spotify API requires access_token login via supervisor passwords"],
                "unless": ["Task only queries a single playlist or does not use Spotify"],
                "content": [
                    "Fetch Spotify account credentials from apis.supervisor.show_account_passwords()",
                    "Log in with apis.spotify.login to obtain access_token",
                    "Paginate through song library, album library, and playlist library until empty pages",
                    "Deduplicate by song id before sorting by play_count",
                ],
                "expectedEffect": "Complete, deduplicated song counts across all three Spotify libraries",
                "checks": ["Verify all pages fetched and top N titles returned comma-separated"],
            }
        ],
    )
    seeded_id = seeded["items"][0]["itemId"]

    exp_a = f"_{run_id}_A"
    exp_p = f"_{run_id}_P"
    mock = MockOpenAIServer()
    base_url = mock.start()

    try:
        # --- Arm A: intentionally wrong answer -> official evaluator MUST fail ---
        def scenario_a(step: int, body: dict) -> dict:
            if step == 1:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {
                            "id": "a_1",
                            "name": "appworld_execute",
                            "arguments": {
                                "code": "apps = [a['name'] for a in apis.api_docs.show_app_descriptions()]\nprint('APPS:', ','.join(apps))"
                            },
                        }
                    ],
                }
            if step == 2:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {
                            "id": "a_2",
                            "name": "appworld_execute",
                            "arguments": {"code": "apis.supervisor.complete_task(answer='Wrong Song')"},
                        }
                    ],
                }
            return {"kind": "text", "text": "ARM_A_BRIDGE_DONE"}

        mock.set_scenario(scenario_a)
        res_a = aw.run_task(
            dsh_a,
            ws_a,
            TASK_ID,
            arm="A",
            experiment_name=exp_a,
            base_url=base_url,
            api_key="bridge-mock-key",
            model="bridge-mock",
            max_interactions=10,
        )
        wire_all_a = _wire_all_tools(mock.requests)
        _check(res_a["returncode"] == 0, f"Arm A bridge failed: {res_a}")
        _check(wire_all_a == ["appworld_execute"], f"Expected only appworld_execute in Arm A, got {wire_all_a}")
        _check(res_a["evaluation"]["success"] is False, f"Expected Arm A wrong answer to fail: {res_a['evaluation']}")
        _check(res_a["evaluation"]["api_call_count"] >= 2, f"Expected AppWorld API calls logged: {res_a['evaluation']}")

        # --- Arm P: search PEM + get experience + real Spotify API pagination -> official evaluator MUST pass ---
        spotify_solve_code = """
profile = apis.supervisor.show_profile()
creds = [c for c in apis.supervisor.show_account_passwords() if c['account_name'] == 'spotify'][0]
token = apis.spotify.login(username=profile['email'], password=creds['password'])['access_token']
song_ids = set()
page = 0
while True:
    batch = apis.spotify.show_song_library(access_token=token, page_index=page, page_limit=20)
    if not batch:
        break
    song_ids.update(s['song_id'] for s in batch)
    page += 1
page = 0
while True:
    albums = apis.spotify.show_album_library(access_token=token, page_index=page, page_limit=20)
    if not albums:
        break
    for alb in albums:
        detail = apis.spotify.show_album(album_id=alb['album_id'])
        song_ids.update(s['id'] for s in detail['songs'])
    page += 1
page = 0
while True:
    pls = apis.spotify.show_playlist_library(access_token=token, page_index=page, page_limit=20)
    if not pls:
        break
    for pl in pls:
        detail = apis.spotify.show_playlist(access_token=token, playlist_id=pl['playlist_id'])
        song_ids.update(s['id'] for s in detail['songs'])
    page += 1
rnb = []
for sid in song_ids:
    s = apis.spotify.show_song(song_id=sid)
    if s['genre'].lower() == 'r&b':
        rnb.append((s['play_count'], s['title']))
rnb.sort(key=lambda x: x[0], reverse=True)
answer = ','.join(title for _, title in rnb[:4])
print('ANSWER:', answer)
apis.supervisor.complete_task(answer=answer)
""".strip()

        def scenario_p(step: int, body: dict) -> dict:
            if step == 1:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {
                            "id": "p_search",
                            "name": "experience_search",
                            "arguments": {"query": "Spotify song album playlist library top played"},
                        }
                    ],
                }
            if step == 2:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {"id": "p_get", "name": "experience_get", "arguments": {"itemId": seeded_id}},
                    ],
                }
            if step == 3:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {"id": "p_exec", "name": "appworld_execute", "arguments": {"code": spotify_solve_code}},
                    ],
                }
            return {"kind": "text", "text": "ARM_P_BRIDGE_DONE"}

        mock.set_scenario(scenario_p)
        res_p = aw.run_task(
            dsh_p,
            ws_p,
            TASK_ID,
            arm="P",
            experiment_name=exp_p,
            base_url=base_url,
            api_key="bridge-mock-key",
            model="bridge-mock",
            max_interactions=10,
        )
        wire_all_p = _wire_all_tools(mock.requests)
        wire_pem_p = _wire_pem_tools(mock.requests)
        _check(res_p["returncode"] == 0, f"Arm P bridge failed: {res_p}")
        _check("appworld_execute" in wire_all_p and len(wire_all_p) == 8, f"Expected 8 tools in Arm P, got {wire_all_p}")
        _check(len(wire_pem_p) == 7, f"Expected 7 PEM tools in Arm P, got {wire_pem_p}")
        _check(res_p["evaluation"]["success"] is True, f"Expected Arm P real Spotify solve to pass: {res_p['evaluation']}")
        _check(len(res_p["audit"]["pem_calls"]) == 2, f"Expected 2 PEM calls audited: {res_p['audit']['pem_calls']}")
    finally:
        mock.close()
        # Clean temporary AppWorld experiment output directories inside appworld-data
        for name in (exp_a, exp_p):
            shutil.rmtree(aw.APPWORLD_DATA_DIR / "experiments" / "outputs" / name, ignore_errors=True)

    summary = {
        "status": "passed",
        "run_id": run_id,
        "task_id": TASK_ID,
        "paid_model_calls": 0,
        "real_llm_tokens": 0,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "arm_a": {
            "tools_exposed": wire_all_a,
            "success": res_a["evaluation"]["success"],
            "pass_count": res_a["evaluation"]["pass_count"],
            "fail_count": res_a["evaluation"]["fail_count"],
            "api_call_count": res_a["evaluation"]["api_call_count"],
            "steps": res_a["audit"]["steps"],
            "tool_counts": res_a["audit"]["tool_counts"],
        },
        "arm_p": {
            "tools_exposed": wire_all_p,
            "success": res_p["evaluation"]["success"],
            "pass_count": res_p["evaluation"]["pass_count"],
            "fail_count": res_p["evaluation"]["fail_count"],
            "api_call_count": res_p["evaluation"]["api_call_count"],
            "steps": res_p["audit"]["steps"],
            "tool_counts": res_p["audit"]["tool_counts"],
            "pem_calls_count": len(res_p["audit"]["pem_calls"]),
        },
    }
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "appworld-bridge-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    try:
        out = run_bridge_verify()
    except Exception as exc:
        print(f"APPWORLD_BRIDGE_FAILED: {exc}", file=sys.stderr)
        raise
    print(json.dumps(out, ensure_ascii=False, indent=2))
