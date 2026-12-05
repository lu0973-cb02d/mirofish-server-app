"""关闭服务和重启引擎时，已完成的推演不能被改成"正在停止"，失效的采访环境要标为关闭。"""

import json
from types import SimpleNamespace

import pytest

from app.services import simulation_runner as runner_module
from app.services.simulation_runner import RunnerStatus, SimulationRunState, SimulationRunner


@pytest.fixture
def sim(monkeypatch, tmp_path):
    monkeypatch.setattr(SimulationRunner, "RUN_STATE_DIR", str(tmp_path))
    for name in ("_run_states", "_processes", "_action_queues", "_monitor_threads",
                 "_stdout_files", "_stderr_files", "_graph_memory_enabled"):
        monkeypatch.setattr(SimulationRunner, name, {})
    monkeypatch.setattr(SimulationRunner, "_cleanup_done", False)
    monkeypatch.setattr(runner_module.ZepGraphMemoryManager, "get_simulation_ids", staticmethod(lambda: []))
    monkeypatch.setattr(runner_module.ZepGraphMemoryManager, "get_updater", staticmethod(lambda _id: None))
    synced = []
    monkeypatch.setattr(SimulationRunner, "_sync_simulation_status",
                        classmethod(lambda cls, sid, status, error=None: synced.append(status)))
    path = tmp_path / "sim-1"
    path.mkdir()
    (path / "env_status.json").write_text(json.dumps({"status": "alive", "twitter_available": True}), encoding="utf-8")

    def env():
        return json.loads((path / "env_status.json").read_text(encoding="utf-8"))["status"]
    return SimpleNamespace(path=path, env=env, synced=synced)


def _save(status, pid=None):
    state = SimulationRunState(simulation_id="sim-1", runner_status=status, process_pid=pid)
    SimulationRunner._save_run_state(state)
    SimulationRunner._run_states.pop("sim-1", None)
    return state


@pytest.mark.parametrize("status", [RunnerStatus.COMPLETED, RunnerStatus.STOPPED])
def test_shutdown_closes_interview_env_without_touching_finished_result(monkeypatch, sim, status):
    _save(status, pid=4321)
    live = SimpleNamespace(pid=4321, poll=lambda: None)
    SimulationRunner._processes["sim-1"] = live
    killed = []
    monkeypatch.setattr(SimulationRunner, "_terminate_process",
                        classmethod(lambda cls, process, sid, timeout=10: killed.append(sid)))
    stops = []
    monkeypatch.setattr(SimulationRunner, "stop_simulation", classmethod(lambda cls, sid: stops.append(sid)))

    SimulationRunner.cleanup_all_simulations()

    assert killed == ["sim-1"] and stops == []           # 只关进程，不走"停止推演"
    assert SimulationRunner.get_run_state("sim-1").runner_status == status
    assert sim.synced == []                               # 推演状态没被改
    assert sim.env() == "stopped"
    assert "sim-1" not in SimulationRunner._processes


def test_shutdown_still_stops_a_running_simulation(monkeypatch, sim):
    _save(RunnerStatus.RUNNING, pid=4321)
    SimulationRunner._processes["sim-1"] = SimpleNamespace(pid=4321, poll=lambda: None)
    stops = []
    monkeypatch.setattr(SimulationRunner, "stop_simulation", classmethod(lambda cls, sid: stops.append(sid)))
    SimulationRunner.cleanup_all_simulations()
    assert stops == ["sim-1"]


def test_startup_marks_env_closed_when_its_process_is_gone(sim):
    _save(RunnerStatus.COMPLETED, pid=987654)
    assert SimulationRunner.reconcile_stale_environments() == ["sim-1"]
    assert sim.env() == "stopped"
    assert SimulationRunner.reconcile_stale_environments() == []      # 再跑一次不会重复改


def test_startup_keeps_env_alive_when_process_still_runs(monkeypatch, sim):
    _save(RunnerStatus.COMPLETED, pid=4321)
    monkeypatch.setattr(SimulationRunner, "_pid_runs_simulation", staticmethod(lambda pid, sid: True))
    assert SimulationRunner.reconcile_stale_environments() == []
    assert sim.env() == "alive"


def test_reused_pid_is_not_mistaken_for_the_simulation():
    import os
    # 当前测试进程的进程号存在，但它不是推演脚本
    assert SimulationRunner._pid_runs_simulation(os.getpid(), "sim-1") is False
