"""推演失败后重试：OASIS 默认库不写安装目录，旧动作记录不混进新推演。"""

import json
import os
from types import SimpleNamespace

import pytest
from flask import Flask

from app.api import simulation as simulation_api
from app.services import simulation_runner as runner_module
from app.services.simulation_manager import SimulationStatus
from app.services.simulation_runner import (
    RunnerStatus,
    SimulationRunState,
    SimulationRunner,
)


@pytest.fixture
def sim_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(SimulationRunner, "RUN_STATE_DIR", str(tmp_path))
    for name in ("_run_states", "_processes", "_action_queues", "_monitor_threads",
                 "_stdout_files", "_stderr_files", "_graph_memory_enabled"):
        monkeypatch.setattr(SimulationRunner, name, {})
    path = tmp_path / "sim-1"
    path.mkdir()
    (path / "simulation_config.json").write_text(
        json.dumps({"time_config": {"total_simulation_hours": 1, "minutes_per_round": 30}}),
        encoding="utf-8",
    )
    return path


def test_child_gets_writable_oasis_path_separate_from_platform_databases(monkeypatch, sim_dir):
    seen = {}

    class FakeProcess:
        pid = 4321

        def poll(self):
            return 0

    def fake_popen(cmd, **kwargs):
        seen.update(kwargs)
        return FakeProcess()

    # 即使外面设了别的路径，也必须改到本次推演的目录
    monkeypatch.setenv("OASIS_DB_PATH", "/read-only/oasis/data/social_media.db")
    monkeypatch.setattr(runner_module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(SimulationRunner, "_monitor_simulation", classmethod(lambda cls, *a: None))
    monkeypatch.setattr(SimulationRunner, "_sync_simulation_status", classmethod(lambda cls, *a: None))

    SimulationRunner.start_simulation("sim-1")
    SimulationRunner._stdout_files["sim-1"].close()

    path = seen["env"]["OASIS_DB_PATH"]
    assert os.path.isabs(path)
    assert os.path.dirname(path) == str(sim_dir)
    assert os.path.basename(path) not in {"twitter_simulation.db", "reddit_simulation.db"}


def _start(monkeypatch, sim_dir, run_status, *, force=True, process=None):
    log = sim_dir / "twitter" / "actions.jsonl"
    log.parent.mkdir()
    log.write_text('{"old": true}\n', encoding="utf-8")
    SimulationRunner._run_states["sim-1"] = SimulationRunState(
        simulation_id="sim-1", runner_status=run_status
    )
    if process is not None:
        SimulationRunner._processes["sim-1"] = process

    simulation = SimpleNamespace(
        simulation_id="sim-1", project_id="proj-1", graph_id="graph-1",
        status=SimulationStatus.READY, error=None,
    )
    monkeypatch.setattr(simulation_api, "SimulationManager", lambda: SimpleNamespace(
        get_simulation=lambda _id: simulation,
        _save_simulation_state=lambda _state: None,
    ))
    existed_at_start = []

    def fake_start(cls, **_kwargs):
        existed_at_start.append(log.exists())
        return SimulationRunState(simulation_id="sim-1", runner_status=RunnerStatus.RUNNING)

    monkeypatch.setattr(SimulationRunner, "start_simulation", classmethod(fake_start))
    with Flask(__name__).test_request_context(
        "/api/simulation/start", method="POST",
        json={"simulation_id": "sim-1", "force": force},
    ):
        simulation_api.start_simulation()
    assert len(existed_at_start) == 1
    return existed_at_start[0]


@pytest.mark.parametrize("status", [RunnerStatus.FAILED, RunnerStatus.STOPPED])
def test_forced_start_after_reprepare_clears_old_actions(monkeypatch, sim_dir, status):
    assert _start(monkeypatch, sim_dir, status) is False
    assert (sim_dir / "simulation_config.json").exists()   # 环境参数要保留


def test_start_without_force_keeps_old_actions(monkeypatch, sim_dir):
    assert _start(monkeypatch, sim_dir, RunnerStatus.FAILED, force=False) is True


def test_forced_start_never_clears_a_live_run(monkeypatch, sim_dir):
    live = SimpleNamespace(poll=lambda: None)
    assert _start(monkeypatch, sim_dir, RunnerStatus.FAILED, process=live) is True


def test_forced_start_never_clears_an_active_run(monkeypatch, sim_dir):
    assert _start(monkeypatch, sim_dir, RunnerStatus.RUNNING) is True
