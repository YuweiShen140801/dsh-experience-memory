"""E3-04 AppWorld 完整任务迁移 · W+P vs W 离线桥接自检。

Synthetic shared W context and scripted mock responses exercise both evaluator
outcomes. This checks wiring only and supplies no evidence of PEM benefit.
"""

from __future__ import annotations

import json
import sys
import time

from experiments.transfer import appworld_runner as aw
from experiments.common import harness as h
from experiments.transfer.verify_phase0 import MockOpenAIServer, _check

TASK_ID = "50e1ac9_1"
W_SNAPSHOT = {"profile": "Prefer concise replies.", "memory": "Previously used Spotify in AppWorld."}


def run_bridge_verify() -> dict:
    started = time.monotonic()
    seeded_id = "00000000-0000-4000-8000-000000000001"
    experiences = [
        {
            "itemId": seeded_id,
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
    ]
    mock = MockOpenAIServer()
    base_url = mock.start()
    try:
        # Deliberately test rejection of a wrong answer in W.
        def scenario_w(step: int, body: dict) -> dict:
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
            return {"kind": "text", "text": "ARM_W_BRIDGE_DONE"}

        # --- Arm W+P: search PEM + get experience + real Spotify API pagination -> official evaluator MUST pass ---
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

        def scenario_wp(step: int, body: dict) -> dict:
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
            return {"kind": "text", "text": "ARM_WP_BRIDGE_DONE"}

        requests = {arm: [] for arm in aw.PRIMARY_ARMS}

        def scenario(step, body):
            tools = {t["function"]["name"] for t in body.get("tools", [])}
            arm = "W+P" if "experience_search" in tools else "W"
            requests[arm].append(body)
            handler = scenario_wp if arm == "W+P" else scenario_w
            return handler(len(requests[arm]), body)

        mock.set_scenario(scenario)
        pair = aw.run_pair(
            TASK_ID, w_snapshot=W_SNAPSHOT, experiences=experiences, source_id="synthetic-bridge",
            base_url=base_url, api_key="bridge-mock-key", model="bridge-mock",
            max_interactions=10, mock=True,
        )
    finally:
        mock.close()

    run_dir = h.BASE / "runs/appworld" / pair["run_id"]
    prompts = []
    selected = json.loads((run_dir / "inputs.json").read_text())["w_selection"]["text"]
    for arm in aw.PRIMARY_ARMS:
        _check(requests[arm], f"{arm}: missing requests")
        expected = {"appworld_execute"} | (aw.PEM_TOOLS if arm == "W+P" else set())
        for body in requests[arm]:
            tools = {t["function"]["name"] for t in body["tools"]}
            _check(tools == expected, f"{arm}: unexpected tools on wire")
        user = [m["content"] for m in requests[arm][0]["messages"] if m["role"] == "user"]
        system = [m["content"] for m in requests[arm][0]["messages"] if m["role"] == "system"]
        _check(json.dumps(system).count(json.dumps(selected)[1:-1]) == 1, f"{arm}: missing or duplicate W")
        _check("<weimates_context>" not in json.dumps(user), "W leaked into user task")
        _check("AGENTS.md" not in json.dumps(user), "Repository instructions leaked")
        prompts.append(user)
        _check(pair["arms"][arm]["model_requests"] == len(requests[arm]), f"{arm}: request count mismatch")
    _check(prompts[0] == prompts[1], "Different user messages")
    _check(pair["arms"]["W"]["success"] is False, "Expected scripted wrong answer to fail")
    _check(pair["arms"]["W"]["api_calls"] >= 2, "Expected AppWorld calls")
    _check(pair["arms"]["W+P"]["success"] is True, "Expected scripted correct answer to pass")
    audit = json.loads((run_dir / "W+P.json").read_text())["audit"]
    calls = audit["pem_calls"]
    _check([c["tool"] for c in calls] == ["experience_search", "experience_get"], "Missing PEM calls")
    _check(all(not c["is_error"] and seeded_id in (c["result_text"] or "") for c in calls),
           "Expected the seeded item in both tool results")
    summary = {
        "status": "passed", "run_id": pair["run_id"], "task_id": TASK_ID,
        "comparison": pair["comparison"], "mock": True, "shared_w_verified": True,
        "scripted_outcomes": True, "paid_model_calls": 0, "real_llm_tokens": 0,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "mock_requests": {arm: len(rows) for arm, rows in requests.items()},
        "pem_retrieval_verified": True,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    try:
        out = run_bridge_verify()
    except Exception as exc:
        print(f"APPWORLD_BRIDGE_FAILED: {exc}", file=sys.stderr)
        raise
    print(json.dumps(out, ensure_ascii=False, indent=2))
