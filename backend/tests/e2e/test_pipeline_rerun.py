"""Running the same simulation again, on one platform, with a limit, and with a graph that lags behind."""

import json
import time

import pytest
from zep_cloud.core.api_error import ApiError

from app.services.simulation_runner import SimulationRunner
from app.services.zep_graph_memory_updater import ZepGraphMemoryUpdater

REFUSED = ApiError(status_code=403, headers={}, body="no access")


def finished(status):
    return status["runner_status"] in ("completed", "stopped", "failed")


@pytest.fixture
def ready(pipeline, monkeypatch):
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.01")
    monkeypatch.setattr(SimulationRunner, "POLL_SECONDS", 0.05)
    for name in ("SEND_INTERVAL", "LOOKUP_DELAY"):
        monkeypatch.setattr(ZepGraphMemoryUpdater, name, 0)
    return pipeline.prepared_simulation()


def _run(pipeline, sid, **options):
    started = pipeline.start(sid, **{"max_rounds": 2, **options})
    return started, pipeline.wait_run(sid, until=finished)


def test_a_rerun_needs_a_word_and_keeps_the_old_records(pipeline, ready):
    sid = ready["simulation_id"]
    _run(pipeline, sid, enable_graph_memory_update=True)
    before = pipeline.zep.call_names().count("graph.add")
    old_report = pipeline.generate_report(sid)["report_id"]

    refused = pipeline.client.post("/api/simulation/start", json={"simulation_id": sid})
    assert refused.status_code == 400 and refused.get_json()["already_run"] is True
    assert "存档" in refused.get_json()["error"]
    assert pipeline.run_status(sid)["total_actions_count"] == 8

    started, status = _run(pipeline, sid, max_rounds=1, force=True, enable_graph_memory_update=True)
    assert (started["archived"], started["stale_reports"], started["force_restarted"]) == (True, 1, True)
    assert status["total_actions_count"] == 4
    assert pipeline.get(f"/api/simulation/{sid}/actions", limit=100)["count"] == 4
    # The previous run's actions left the graph; the documents did not.
    in_graph = [item for item in pipeline.zep.episodes.values() if item["metadata"].get("simulation_id") == sid]
    assert sum(item["data"].count("第1轮") for item in in_graph) == 4
    assert "第2轮" not in "".join(item["data"] for item in in_graph)
    assert pipeline.zep.call_names().count("episode.delete") == before

    # The old report can still be opened, but it is not this run's report any more.
    assert pipeline.get(f"/api/report/{old_report}")["stale"] is True
    assert pipeline.client.get(f"/api/report/by-simulation/{sid}").status_code == 404
    new = pipeline.generate_report(sid)
    assert new["report_id"] != old_report
    assert pipeline.get(f"/api/report/by-simulation/{sid}")["report_id"] == new["report_id"]
    archive = next((pipeline.uploads / "simulations" / sid / "archive").iterdir())
    assert json.loads((archive / "run_state.json").read_text(encoding="utf-8"))["total_actions_count"] == 8


def test_a_failed_run_starts_again_without_a_word(pipeline, ready, monkeypatch, tmp_path):
    sid, scripts = ready["simulation_id"], SimulationRunner.SCRIPTS_DIR
    broken = tmp_path / "scripts"
    broken.mkdir()
    (broken / "run_parallel_simulation.py").write_text("raise SystemExit(5)\n", encoding="utf-8")
    monkeypatch.setattr(SimulationRunner, "SCRIPTS_DIR", str(broken))
    assert _run(pipeline, sid)[1]["runner_status"] == "failed"
    monkeypatch.setattr(SimulationRunner, "SCRIPTS_DIR", scripts)
    assert _run(pipeline, sid)[1]["runner_status"] == "completed"


def test_one_platform_needs_only_its_own_personas(pipeline, ready):
    sid = ready["simulation_id"]
    (pipeline.uploads / "simulations" / sid / "twitter_profiles.csv").unlink()
    refused = pipeline.client.post("/api/simulation/start", json={"simulation_id": sid})
    assert refused.status_code == 400

    _, status = _run(pipeline, sid, platform="reddit")
    assert status["runner_status"] == "completed" and status["platform"] == "reddit"
    actions = pipeline.get(f"/api/simulation/{sid}/actions", limit=100)
    assert {action["platform"] for action in actions["actions"]} == {"reddit"}


@pytest.mark.parametrize("options, message", [
    ({"platform": "weibo"}, "weibo"), ({"max_rounds": 0}, ""), ({"max_rounds": "abc"}, ""), ({"max_rounds": True}, ""),
    ({"max_requests": -5}, "上限"), ({"force": "yes"}, "JSON boolean"), ({"auto_report": 1}, "JSON boolean"),
    ({"enable_graph_memory_update": "false"}, "JSON boolean"),
])
def test_bad_options_are_refused_before_anything_starts(pipeline, ready, options, message):
    response = pipeline.client.post("/api/simulation/start", json={"simulation_id": ready["simulation_id"], **options})
    assert response.status_code == 400 and message in response.get_json()["error"]
    assert pipeline.run_status(ready["simulation_id"])["runner_status"] == "idle"


def test_the_estimate_follows_platforms_and_rounds(pipeline, ready):
    path = f"/api/simulation/{ready['simulation_id']}/estimate"
    both, one, short = pipeline.get(path), pipeline.get(path, platform="twitter"), pipeline.get(path, max_rounds=2)
    assert both["agents"] == 3 and both["rounds"] == 24
    assert 0 < one["low"] <= one["high"] < both["high"]
    assert short["rounds"] == 2 and short["high"] < both["high"]
    assert pipeline.client.get(path, query_string={"max_rounds": "x"}).status_code == 400
    assert pipeline.client.get("/api/simulation/sim_unknown/estimate").status_code == 400


def test_the_run_can_go_straight_into_its_report(pipeline, ready):
    from conftest import install_report_routes
    install_report_routes(pipeline.llm)
    sid = ready["simulation_id"]
    _run(pipeline, sid, auto_report=True)

    deadline = time.time() + 30
    while time.time() < deadline:
        response = pipeline.client.get(f"/api/report/by-simulation/{sid}")
        if response.status_code == 200 and response.get_json()["data"]["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert response.get_json()["data"]["status"] == "completed"


def test_records_missing_from_the_graph_can_be_added_later(pipeline, ready):
    sid = ready["simulation_id"]
    pipeline.zep.add_fails = REFUSED
    _, status = _run(pipeline, sid, enable_graph_memory_update=True)
    assert status["runner_status"] == "completed" and status["graph_missing_count"] == 8
    assert "8 条动作没写进图谱" in status["notice"]
    # The report is not held back by the graph.
    assert pipeline.generate_report(sid)["status"]["status"] == "completed"

    pipeline.zep.add_fails = None
    assert pipeline.post(f"/api/simulation/{sid}/graph/retry")["runner_status"] == "stopping"
    status = pipeline.wait_run(sid, until=finished)
    assert (status["runner_status"], status["graph_missing_count"], status["notice"]) == ("completed", 0, "")
    again = pipeline.client.post(f"/api/simulation/{sid}/graph/retry", json={})
    assert again.status_code == 400 and "都已经在图谱里" in again.get_json()["error"]


def test_a_second_stop_gives_the_graph_up(pipeline, ready, monkeypatch):
    sid = ready["simulation_id"]
    monkeypatch.setattr(ZepGraphMemoryUpdater, "REFUSED_WAITS", (60,))
    monkeypatch.setattr(SimulationRunner, "STOP_WAIT_SECONDS", 1)
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.2")
    pipeline.zep.add_fails = ApiError(status_code=429, headers={"Retry-After": "60"}, body="")
    pipeline.start(sid, max_rounds=20, enable_graph_memory_update=True)
    pipeline.wait_run(sid, until=lambda s: s["current_round"] >= 1)

    first = pipeline.client.post("/api/simulation/stop", json={"simulation_id": sid})
    assert first.status_code == 202 and first.get_json()["pending"] is True
    assert pipeline.run_status(sid)["runner_status"] == "stopping"
    assert pipeline.client.post("/api/simulation/start", json={"simulation_id": sid, "force": True}).status_code == 409

    second = pipeline.post("/api/simulation/stop", {"simulation_id": sid})
    assert second["runner_status"] == "stopped" and second["graph_missing_count"] == second["total_actions_count"]
    assert pipeline.get(f"/api/simulation/{sid}")["status"] == "stopped"


def test_a_run_cannot_start_over_while_its_report_is_written(pipeline, ready, monkeypatch):
    from app.api import simulation as api
    sid = ready["simulation_id"]
    _run(pipeline, sid)
    monkeypatch.setattr(api, "active_report_task", lambda _sid: {"task_id": "t"})
    response = pipeline.client.post("/api/simulation/start", json={"simulation_id": sid, "force": True})
    assert response.status_code == 409 and "正在写报告" in response.get_json()["error"]
    assert pipeline.run_status(sid)["total_actions_count"] == 8


def test_closing_the_interviews_does_not_change_the_result(pipeline, ready, monkeypatch):
    sid = ready["simulation_id"]
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.2")
    pipeline.start(sid, max_rounds=30)
    pipeline.wait_run(sid, until=lambda s: s["current_round"] >= 1)
    pipeline.post("/api/simulation/stop", {"simulation_id": sid})
    pipeline.client.post("/api/simulation/close-env", json={"simulation_id": sid, "timeout": 2})
    assert pipeline.get(f"/api/simulation/{sid}")["status"] == "stopped"
