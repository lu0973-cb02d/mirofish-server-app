"""The life of a run, with real child processes and the stand-in script from ``e2e/stub_scripts``."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from zep_cloud.core.api_error import ApiError

sys.path.insert(0, str(Path(__file__).parent / "e2e"))
from fake_zep import FakeZep  # noqa: E402

from app.services import zep_graph_memory_updater as graph_module  # noqa: E402
from app.services import simulation_runner as runner_module  # noqa: E402
from app.services.simulation_runner import (  # noqa: E402
    INTERRUPTED,
    RunnerStatus,
    SimulationRunner,
    SimulationRunState,
    SimulationStopPending,
)
from app.services.zep_graph_memory_updater import GraphWrites, ZepGraphMemoryManager, ZepGraphMemoryUpdater  # noqa: E402

SID = "sim-1"
STUBS = Path(__file__).parent / "e2e" / "stub_scripts"
REFUSED = ApiError(status_code=429, headers={"Retry-After": "60"}, body="rate limited")


@pytest.fixture
def engine(monkeypatch, tmp_path):
    zep = FakeZep()
    zep.graph.create(graph_id="graph-1")
    monkeypatch.setattr(graph_module, "get_zep_client", lambda: zep)
    monkeypatch.setattr(ZepGraphMemoryManager, "_updaters", {})
    for name, value in (("SEND_INTERVAL", 0), ("LOOKUP_DELAY", 0)):
        monkeypatch.setattr(ZepGraphMemoryUpdater, name, value)
    for name in ("_run_states", "_processes", "_log_files", "_monitor_threads", "_graph_threads", "_stop_reasons"):
        monkeypatch.setattr(SimulationRunner, name, {})
    for name, value in (("RUN_STATE_DIR", str(tmp_path)), ("SCRIPTS_DIR", str(STUBS)), ("POLL_SECONDS", 0.05),
                        ("_cleanup_done", False)):
        monkeypatch.setattr(SimulationRunner, name, value)
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.02")
    synced = []
    monkeypatch.setattr(SimulationRunner, "_sync_simulation_status",
                        classmethod(lambda _cls, _sid, status, error=None: synced.append(status.value)))
    directory = tmp_path / SID
    directory.mkdir()
    (directory / "simulation_config.json").write_text(json.dumps({
        "time_config": {"total_simulation_hours": 24, "minutes_per_round": 60},
        "agent_configs": [{"agent_id": number, "entity_name": f"角色{number}"} for number in range(3)],
    }), encoding="utf-8")

    def start(**options):
        return SimulationRunner.start_simulation(SID, **{"max_rounds": 3, **options})

    def wait(*statuses, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = SimulationRunner.get_run_state(SID)
            if state.runner_status.value in statuses:
                return state
            time.sleep(0.02)
        raise AssertionError(f"still {state.runner_status.value}: {state.to_dict()}")

    yield SimpleNamespace(zep=zep, directory=directory, synced=synced, start=start, wait=wait,
                          stored=lambda: json.loads((directory / "run_state.json").read_text(encoding="utf-8")))
    zep.add_fails = None
    SimulationRunner._cleanup_done = False
    SimulationRunner.cleanup_all_simulations()


def _restart(engine):
    """A new engine: it knows only what is on disk."""
    for name in ("_run_states", "_processes", "_monitor_threads", "_graph_threads", "_log_files"):
        getattr(SimulationRunner, name).clear()


def _everything_released(timeout=10):
    """The result is out a moment before the thread that followed the run has put its things away."""
    deadline = time.monotonic() + timeout
    while SimulationRunner._monitor_threads and time.monotonic() < deadline:
        time.sleep(0.02)
    return not SimulationRunner._processes and not SimulationRunner._monitor_threads


# ---- running ---------------------------------------------------------------

def test_a_run_completes_and_stays_open_for_interviews(engine):
    engine.start(enable_graph_memory_update=True, graph_id="graph-1")
    state = engine.wait("completed")

    assert (state.current_round, state.total_rounds, state.error, state.notices) == (3, 3, None, {})
    assert state.twitter_actions_count == state.reddit_actions_count == 6
    assert state.to_dict()["llm_requests"] == 12
    assert SimulationRunner.check_env_alive(SID)
    # Everything was in the graph before the run was called complete.
    assert engine.synced == ["running", "stopping", "completed"]
    assert sum(text["data"].count("第") for text in engine.zep.episodes.values()) == 12
    assert ZepGraphMemoryManager.get_simulation_ids() == []


@pytest.mark.parametrize("platform", ["twitter", "reddit"])
def test_a_single_platform_run_leaves_the_other_one_alone(engine, platform):
    engine.start(platform=platform)
    data = engine.wait("completed").to_dict()
    other = "reddit" if platform == "twitter" else "twitter"
    assert data["platform"] == platform and data[f"{platform}_completed"]
    assert data[f"{platform}_actions_count"] == data["total_actions_count"] == 6
    assert not data[f"{other}_running"] and not data[f"{other}_completed"]
    assert not (engine.directory / other).exists()


def test_a_request_limit_ends_the_run_normally(engine):
    engine.start(max_requests=4, max_rounds=20)
    state = engine.wait("completed")
    assert state.current_round < 3 and state.error is None
    assert "上限" in state.to_dict()["notice"]


def test_the_run_is_not_complete_until_interviews_can_start(engine):
    state = SimulationRunState(SID, RunnerStatus.RUNNING, outcomes={"twitter": {}, "reddit": {}})
    assert not SimulationRunner._ready_for_interviews(state)
    (engine.directory / "env_status.json").write_text('{"status": "alive"}', encoding="utf-8")
    assert SimulationRunner._ready_for_interviews(state)
    state.outcomes.pop("reddit")
    assert not SimulationRunner._ready_for_interviews(state)


def test_the_child_writes_no_database_into_the_installation(engine, monkeypatch):
    seen = {}

    def popen(command, **options):
        seen.update(options)
        raise OSError("not today")

    monkeypatch.setenv("OASIS_DB_PATH", "/read-only/oasis/data/social_media.db")
    monkeypatch.setattr(runner_module.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        engine.start()
    path = Path(seen["env"]["OASIS_DB_PATH"])
    assert path.is_absolute() and path.parent == engine.directory
    assert path.name not in {"twitter_simulation.db", "reddit_simulation.db"}


def test_a_failed_start_leaves_nothing_behind(engine, monkeypatch):
    real, spawned = subprocess.Popen, []

    def popen(*args, **options):
        spawned.append(real(*args, **options))
        return spawned[-1]

    monkeypatch.setattr(runner_module.subprocess, "Popen", popen)
    monkeypatch.setattr(SimulationRunner, "_publish", classmethod(
        lambda cls, state, status, publish=SimulationRunner._publish: publish(state, status)
        if status == RunnerStatus.FAILED else (_ for _ in ()).throw(RuntimeError("disk full"))))
    with pytest.raises(RuntimeError):
        engine.start(enable_graph_memory_update=True, graph_id="graph-1")
    assert spawned[0].wait(5) is not None
    state = SimulationRunner.get_run_state(SID)
    assert state.runner_status == RunnerStatus.FAILED and "disk full" in state.error
    assert not SimulationRunner._processes and not SimulationRunner._monitor_threads
    assert ZepGraphMemoryManager.get_simulation_ids() == []


def test_a_second_start_is_refused(engine, monkeypatch):
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.5")
    pid = engine.start(max_rounds=20).process_pid
    with pytest.raises(ValueError, match="正在进行"):
        engine.start()
    assert engine.stored()["process_pid"] == pid


# ---- reading the action log ------------------------------------------------

def test_half_a_line_waits_for_the_rest(tmp_path):
    log, state = tmp_path / "actions.jsonl", SimulationRunState(SID)
    line = json.dumps({"round": 1, "agent_id": 1, "agent_name": "林岚", "action_type": "CREATE_POST"},
                      ensure_ascii=False).encode() + b"\n"
    log.write_bytes(line + line[:40])  # cut inside a Chinese character's neighbourhood
    position = SimulationRunner._read_action_log(str(log), 0, state, "reddit")
    assert (position, state.reddit_actions_count) == (len(line), 1)
    log.write_bytes(line + line)
    SimulationRunner._read_action_log(str(log), position, state, "reddit")
    assert state.reddit_actions_count == 2


def test_a_notice_is_replaced_and_cleared_by_its_key(tmp_path):
    state = SimulationRunState(SID)

    def notice(platform, key, message):
        SimulationRunner._apply_event(state, platform, {"event_type": "notice", "key": key, "message": message})

    notice("twitter", "model", "限流，等待中")
    notice("reddit", "model", "也在等")
    notice("twitter", "model", "还在等")
    assert state.to_dict()["notice"] == "也在等\n还在等"
    notice("twitter", "model", "")
    assert state.to_dict()["notice"] == "也在等"


# ---- how a run ends --------------------------------------------------------

DONE = {"outcome": "completed", "reason": "", "detail": ""}
CUT = {"outcome": "stopped", "reason": "额度用完了", "detail": "HTTP 402"}
NOTHING = {"outcome": "failed", "reason": "密钥不对", "detail": "HTTP 401"}
HALTED = {"outcome": "stopped", "reason": "", "detail": ""}


@pytest.mark.parametrize("twitter, reddit, stopped_because, status, error", [
    (DONE, DONE, None, "completed", None),
    (DONE, DONE, "", "completed", None),               # stopped a moment after the last round
    (DONE, NOTHING, None, "completed", None),          # one whole platform is a result
    (CUT, CUT, None, "stopped", "额度用完了"),
    (CUT, NOTHING, None, "stopped", "额度用完了"),
    (NOTHING, NOTHING, None, "failed", "密钥不对"),
    (HALTED, HALTED, "", "stopped", None),             # the user's own stop is not an error
    (HALTED, NOTHING, "", "stopped", None),
    (None, None, "", "stopped", None),                 # killed before it could say anything
    (DONE, HALTED, INTERRUPTED, "stopped", "推演在服务重启时中断，停在第 4/9 轮。"),
    (None, None, INTERRUPTED, "failed", "推演刚开始就被服务重启打断"),
])
def test_conclusions(engine, twitter, reddit, stopped_because, status, error):
    state = SimulationRunState(SID, RunnerStatus.RUNNING, current_round=4, total_rounds=9)
    state.outcomes = {name: value for name, value in (("twitter", twitter), ("reddit", reddit)) if value}
    result = SimulationRunner._conclude(state, stopped_because, 0, None)
    assert result[0].value == status
    assert (result[1] or "").startswith(error or "") and bool(result[1]) == bool(error)
    if reddit is NOTHING and status != "failed" and twitter is not CUT:
        assert state.notices == {"reddit.end": "社区论坛没有跑完：密钥不对"}


def test_one_platform_giving_up_does_not_spoil_the_other(engine, monkeypatch):
    monkeypatch.setenv("STUB_FAIL_PLATFORM", "twitter")
    engine.start()
    data = engine.wait("completed").to_dict()
    assert data["error"] is None
    assert data["notice"] == "信息流平台没有跑完：模型接口不接受当前的密钥。"
    assert (data["twitter_current_round"], data["reddit_current_round"]) == (1, 3)


def test_a_crash_keeps_the_finished_rounds_and_explains_itself(engine, monkeypatch):
    monkeypatch.setenv("STUB_CRASH_AT_ROUND", "2")
    engine.start(max_rounds=9)
    state = engine.wait("stopped")
    assert state.current_round == 2 and "退出码 3" in state.error
    assert "stub crashing on request" in state.error_detail
    assert _everything_released()


def test_a_crash_before_the_first_round_is_a_failure(engine, monkeypatch, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "run_parallel_simulation.py").write_text("import oasis_is_not_installed\n", encoding="utf-8")
    monkeypatch.setattr(SimulationRunner, "SCRIPTS_DIR", str(scripts))
    engine.start()
    state = engine.wait("failed")
    assert state.error == "推演组件不完整。请重新安装或更新服务端。"
    assert "ModuleNotFoundError" in state.error_detail


def test_an_error_while_following_the_run_does_not_leave_it_spending(engine, monkeypatch):
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.5")
    broken = []

    def read(*_args):
        broken.append(True)
        raise RuntimeError("unreadable")

    monkeypatch.setattr(SimulationRunner, "_read_action_log", read)
    process = engine.start(max_rounds=50) and SimulationRunner._processes[SID]
    state = engine.wait("failed")
    assert process.poll() is not None and "unreadable" in state.error and len(broken) == 1


# ---- stopping --------------------------------------------------------------

def test_stop_keeps_what_there_is(engine, monkeypatch):
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.3")
    engine.start(max_rounds=50, enable_graph_memory_update=True, graph_id="graph-1")
    while SimulationRunner.get_run_state(SID).current_round < 1:
        time.sleep(0.02)
    process = SimulationRunner._processes[SID]
    state = SimulationRunner.stop_simulation(SID)

    assert state.runner_status == RunnerStatus.STOPPED and state.error is None
    assert 1 <= state.current_round < 50
    assert process.poll() is not None and not SimulationRunner._processes
    logged = sum(1 for platform in ("twitter", "reddit")
                 for _ in graph_module.logged_activities(str(engine.directory), platform))
    assert sum(text["data"].count("第") for text in engine.zep.episodes.values()) == logged > 0


def test_stopping_a_finished_run_only_closes_its_interviews(engine):
    engine.start()
    engine.wait("completed")
    process = SimulationRunner._processes[SID]
    engine.synced.clear()
    state = SimulationRunner.stop_simulation(SID)
    assert state.runner_status == RunnerStatus.COMPLETED and engine.synced == []
    assert process.poll() is not None and not SimulationRunner.check_env_alive(SID)
    assert json.loads((engine.directory / "env_status.json").read_text(encoding="utf-8"))["status"] == "stopped"


def test_the_graph_can_be_given_up_and_completed_later(engine):
    """Zep refuses everything: the run still counts, and nobody has to wait for Zep."""
    engine.zep.add_fails = REFUSED
    engine.start(enable_graph_memory_update=True, graph_id="graph-1")
    state = engine.wait("stopping")
    assert ZepGraphMemoryManager.get_simulation_ids_for_graph("graph-1") == [SID]

    state = SimulationRunner.stop_simulation(SID)  # "do not wait for the graph"

    assert state.runner_status == RunnerStatus.COMPLETED and state.error is None
    assert SimulationRunner.check_env_alive(SID), "interviews have nothing to do with the graph"
    assert engine.stored()["graph_missing_count"] == 12
    assert "有 12 条动作没写进图谱（Zep 限流或额度用完了）" in state.to_dict()["notice"]

    engine.zep.add_fails = None
    assert SimulationRunner.retry_graph(SID, "graph-1").runner_status == RunnerStatus.STOPPING
    state = engine.wait("completed")
    assert (state.graph_missing_count, state.to_dict()["notice"], state.status_after_graph) == (0, "", None)
    assert sum(text["data"].count("第") for text in engine.zep.episodes.values()) == 12
    assert SimulationRunner.check_env_alive(SID)


def test_stop_answers_even_if_the_graph_needs_longer(engine, monkeypatch):
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.3")
    engine.zep.add_fails = REFUSED
    engine.start(max_rounds=50, enable_graph_memory_update=True, graph_id="graph-1")
    while SimulationRunner.get_run_state(SID).current_round < 1:
        time.sleep(0.02)
    with pytest.raises(SimulationStopPending):
        SimulationRunner.stop_simulation(SID, wait=1)
    assert SimulationRunner.get_run_state(SID).runner_status == RunnerStatus.STOPPING
    assert SimulationRunner.stop_simulation(SID).runner_status == RunnerStatus.STOPPED


@pytest.mark.parametrize("change, message", [
    ({"runner_status": RunnerStatus.FAILED}, "结束以后"),
    ({"graph_missing_count": 0}, "都已经在图谱里"),
    ({"graph": "graph-2"}, "重建过"),
])
def test_retrying_the_graph_needs_something_to_retry(engine, change, message):
    state = SimulationRunState(SID, change.get("runner_status", RunnerStatus.COMPLETED),
                               graph_missing_count=change.get("graph_missing_count", 3))
    SimulationRunner._save_run_state(state)
    GraphWrites(str(engine.directory), "graph-1").save()
    with pytest.raises(ValueError, match=message):
        SimulationRunner.retry_graph(SID, change.get("graph", "graph-1"))


# ---- the engine goes away and comes back -----------------------------------

def test_shutdown_ends_the_run_quickly_and_says_why(engine, monkeypatch):
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.3")
    engine.zep.add_fails = REFUSED
    engine.start(max_rounds=50, enable_graph_memory_update=True, graph_id="graph-1")
    while SimulationRunner.get_run_state(SID).current_round < 1:
        time.sleep(0.02)
    process = SimulationRunner._processes[SID]
    started = time.monotonic()
    SimulationRunner.cleanup_all_simulations()

    assert time.monotonic() - started < 5 and process.poll() is not None
    stored = engine.stored()
    assert stored["runner_status"] == "stopped" and "服务重启时中断" in stored["error"]
    assert stored["graph_missing_count"] == stored["total_actions_count"] > 0


def test_shutdown_leaves_a_finished_result_alone(engine):
    engine.start()
    engine.wait("completed")
    process = SimulationRunner._processes[SID]
    SimulationRunner.cleanup_all_simulations()
    assert process.poll() is not None
    assert engine.stored()["runner_status"] == "completed" and engine.stored()["error"] is None


def _crashed_engine(engine, monkeypatch, **changes):
    """A run whose engine was killed: its process goes on, and the graph has the first batches."""
    monkeypatch.setenv("STUB_ROUND_DELAY", "0.2")
    process = subprocess.Popen(
        [sys.executable, str(STUBS / "run_parallel_simulation.py"),
         "--config", str(engine.directory / "simulation_config.json"), "--max-rounds", "500"],
        cwd=engine.directory, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log = engine.directory / "reddit" / "actions.jsonl"
    while not log.exists() or log.read_text(encoding="utf-8").count("round_end") < 3:
        time.sleep(0.02)
    state = SimulationRunState(SID, RunnerStatus.RUNNING, current_round=1, total_rounds=500,
                               twitter_running=True, reddit_running=True, process_pid=process.pid)
    for name, value in changes.items():
        setattr(state, name, value)
    SimulationRunner._save_run_state(state)
    writes = GraphWrites(str(engine.directory), "graph-1")
    writes.handled = {"twitter": 2}
    writes.save()
    _restart(engine)
    return process


def test_a_new_engine_ends_the_orphan_and_counts_what_it_did(engine, monkeypatch):
    orphan = _crashed_engine(engine, monkeypatch)
    assert SimulationRunner.recover_after_restart() == [SID]

    assert orphan.wait(5) is not None
    state = SimulationRunner.get_run_state(SID)
    assert state.runner_status == RunnerStatus.STOPPED
    assert state.current_round >= 3 and f"第 {state.current_round}/500 轮" in state.error
    assert state.twitter_actions_count == state.current_round * 2
    assert state.graph_missing_count == state.twitter_actions_count + state.reddit_actions_count - 2
    assert "没来得及写进图谱" in state.to_dict()["notice"]
    assert SimulationRunner.recover_after_restart() == []  # nothing left to do


def test_a_graph_retry_cut_short_goes_back_to_the_finished_result(engine, monkeypatch):
    orphan = _crashed_engine(engine, monkeypatch, runner_status=RunnerStatus.STOPPING, status_after_graph="completed")
    SimulationRunner.recover_after_restart()
    state = SimulationRunner.get_run_state(SID)
    assert state.runner_status == RunnerStatus.COMPLETED and state.graph_missing_count > 0
    assert orphan.wait(5) is not None


def test_a_forgotten_interview_process_is_ended(engine):
    engine.start()
    engine.wait("completed")
    process = SimulationRunner._processes[SID]
    _restart(engine)
    assert SimulationRunner.recover_after_restart() == [SID]
    assert process.wait(5) is not None
    assert SimulationRunner.get_run_state(SID).runner_status == RunnerStatus.COMPLETED
    assert json.loads((engine.directory / "env_status.json").read_text(encoding="utf-8"))["status"] == "stopped"


def test_someone_elses_process_with_the_same_number_is_left_alone(engine):
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        SimulationRunner._save_run_state(SimulationRunState(SID, RunnerStatus.COMPLETED, process_pid=bystander.pid))
        _restart(engine)
        assert SimulationRunner.recover_after_restart() == []
        time.sleep(0.2)
        assert bystander.poll() is None
    finally:
        bystander.kill()


# ---- running again ---------------------------------------------------------

def test_the_previous_run_moves_to_the_archive_and_out_of_the_graph(engine):
    engine.start(enable_graph_memory_update=True, graph_id="graph-1")
    engine.wait("completed")
    old = set(engine.zep.episodes)
    SimulationRunner.stop_simulation(SID)

    archive = Path(SimulationRunner.archive_run(SID))
    assert archive.parent == engine.directory / "archive"
    assert {"run_state.json", "twitter", "reddit", "simulation.log", "graph_writes.json"} <= set(os.listdir(archive))
    assert sorted(os.listdir(engine.directory)) == ["archive", "simulation_config.json"]
    assert SimulationRunner.get_run_state(SID) is None

    engine.start(max_rounds=1, enable_graph_memory_update=True, graph_id="graph-1",
                 graph_options={"clean_up": True, "replaces": GraphWrites.load(str(archive))})
    state = engine.wait("completed")
    assert state.twitter_actions_count == 2
    assert not old & set(engine.zep.episodes)
    assert sum(text["data"].count("第") for text in engine.zep.episodes.values()) == 4


def test_nothing_to_archive(engine):
    assert SimulationRunner.archive_run(SID) is None


def test_an_archive_that_cannot_be_completed_is_undone(engine, monkeypatch):
    engine.start()
    engine.wait("completed")
    SimulationRunner.stop_simulation(SID)
    before = sorted(os.listdir(engine.directory))
    replace = os.replace

    def busy(source, target):
        if os.path.basename(source) == "reddit" and "archive" in str(target):
            raise PermissionError("in use")
        replace(source, target)

    monkeypatch.setattr(runner_module.os, "replace", busy)
    with pytest.raises(PermissionError):
        SimulationRunner.archive_run(SID)
    assert sorted(name for name in os.listdir(engine.directory) if name != "archive") == before


def test_a_line_cut_inside_a_character_does_not_break_reading_the_run(engine):
    engine.start(enable_graph_memory_update=True, graph_id="graph-1")
    engine.wait("completed")
    SimulationRunner.stop_simulation(SID)
    with open(engine.directory / "twitter" / "actions.jsonl", "ab") as log:
        log.write('{"agent_id": 1, "action_args": {"content": "中'.encode()[:-1])
    assert SimulationRunner.get_all_actions(SID)
    assert graph_module.count_missing(str(engine.directory)) == 0


def test_a_start_failing_on_the_disk_is_explained_without_paths(engine, monkeypatch):
    def popen(*args, **options):
        raise OSError(28, "No space left on device", str(engine.directory / "simulation.log"))

    monkeypatch.setattr(runner_module.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        engine.start()
    state = SimulationRunner.get_run_state(SID)
    assert state.error == "推演没能启动：磁盘空间不够了。清理空间后再试。"
    assert "No space left" in state.error_detail


@pytest.mark.parametrize("refused, waited", [(1, 0), (0, 10)])
def test_windows_does_not_wait_for_a_process_that_refuses_to_close(monkeypatch, refused, waited):
    commands, waits = [], []

    def run(command, **_options):
        commands.append("/F" in command)
        return SimpleNamespace(returncode=refused)

    def wait(timeout):
        waits.append(timeout)
        if not commands[-1]:
            raise subprocess.TimeoutExpired("python", timeout)

    monkeypatch.setattr(runner_module, "IS_WINDOWS", True)
    monkeypatch.setattr(runner_module.subprocess, "run", run)
    SimulationRunner._terminate_process(SimpleNamespace(pid=1, wait=wait), SID)
    assert commands == [False, True] and waits[0] == waited
