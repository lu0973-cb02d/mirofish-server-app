"""One platform's run and the entry script, with OASIS's environment replaced by a stand-in.

Importing ``platform_run`` loads OASIS and torch (a few seconds); no model is loaded or called.
"""

import asyncio
import json
import os
import sqlite3
import sys
import types
from contextlib import closing
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import recsys_model  # noqa: E402
import run_parallel_simulation  # noqa: E402
from action_logger import PlatformActionLogger  # noqa: E402
from model_calls import CallBudget  # noqa: E402


@pytest.fixture(scope="module")
def platform_run(tmp_path_factory):
    before = os.getcwd()
    os.chdir(tmp_path_factory.mktemp("oasis"))  # OASIS writes ./log on import
    try:
        return pytest.importorskip("platform_run")
    finally:
        os.chdir(before)


class Agent:
    def __init__(self, agent_id):
        self.social_agent_id = agent_id
        storage = types.SimpleNamespace(memory_list=["系统提示"])
        self.memory = types.SimpleNamespace(_chat_history_block=types.SimpleNamespace(storage=storage))

    @property
    def history(self):
        return self.memory._chat_history_block.storage.memory_list


class Env:
    """``answer(agent)`` plays the model: an exception object for a failed call, as OASIS returns it."""

    def __init__(self, module, db_path, answer):
        self.module, self.db_path, self.answer = module, db_path, answer
        self.agents = {i: Agent(i) for i in range(4)}
        self.agent_graph = types.SimpleNamespace(get_agent=self.agents.get)
        self.platform = types.SimpleNamespace(recsys_type=None)
        with closing(sqlite3.connect(db_path)) as database, database:
            database.execute("CREATE TABLE trace (user_id, created_at, action, info)")

    async def _perform_llm_action(self, agent):
        agent.history.append("看到的内容")
        result = self.answer(agent)
        if asyncio.iscoroutine(result):
            result = await result
        if not isinstance(result, Exception):
            with closing(sqlite3.connect(self.db_path)) as database, database:
                database.execute("INSERT INTO trace VALUES (?, 0, 'do_nothing', '{}')", (agent.social_agent_id,))
        return result

    async def _perform_interview_action(self, agent, prompt):
        if agent.social_agent_id == 1:
            raise RuntimeError("Error code: 401 - bad key")
        return {"content": f"答：{prompt}"}

    async def step(self, actions):
        await asyncio.gather(*(
            self._perform_llm_action(agent) if isinstance(action, self.module.LLMAction)
            else self._perform_interview_action(agent, action.action_args["prompt"])
            for agent, action in actions.items()))


CONFIG = {"time_config": {"total_simulation_hours": 3, "minutes_per_round": 60,
                          "agents_per_hour_min": 4, "agents_per_hour_max": 4},
          "agent_configs": [{"agent_id": i, "activity_level": 1.0} for i in range(4)]}


def run_platform(module, directory, answer, *, limit=None, stop=None):
    stop = stop or asyncio.Event()
    journal = PlatformActionLogger("reddit", str(directory))
    run = module.PlatformRun("reddit", CONFIG, str(directory), journal=journal, stop=stop, budget=CallBudget(limit))

    async def fake_open():
        run.env = Env(module, run.db_path, answer)
        run._names = {i: f"角色{i}" for i in range(4)}
        run._watch_model_calls()

    run._open = fake_open

    asyncio.run(run.run())
    lines = [json.loads(line) for line in Path(journal.log_path).read_text(encoding="utf-8").splitlines()]
    events = {line["event_type"]: line for line in lines if "event_type" in line}
    notices = {line["key"]: line["message"] for line in lines if line.get("event_type") == "notice"}
    return run, events["simulation_end"], notices, [line for line in lines if "action_type" in line]


def test_a_healthy_run_completes(platform_run, tmp_path):
    run, end, notices, actions = run_platform(platform_run, tmp_path, lambda agent: "ok")
    assert (end["outcome"], end["reason"], end["total_rounds"], end["llm_requests"]) == ("completed", None, 3, 12)
    assert end["total_actions"] == len(actions) == 12 and actions[0]["agent_name"].startswith("角色")
    assert not notices


def test_a_dead_key_fails_after_one_round_and_leaves_no_memory_behind(platform_run, tmp_path):
    run, end, _, actions = run_platform(platform_run, tmp_path, lambda agent: Exception("Error code: 401 - no"))
    assert (end["outcome"], end["llm_requests"], end["llm_failures"], end["total_rounds"]) == ("failed", 4, 4, 0)
    assert "密钥" in end["reason"] and "401" in end["detail"] and not actions
    assert all(agent.history == ["系统提示"] for agent in run.env.agents.values())


def test_some_failures_are_reported_but_the_run_completes(platform_run, tmp_path):
    def answer(agent):
        return Exception("Error code: 401 - no") if agent.social_agent_id == 0 else "ok"

    _, end, notices, _ = run_platform(platform_run, tmp_path, answer)
    assert end["outcome"] == "completed" and "3 次" in notices["failures"]


def test_the_call_limit_ends_the_run_cleanly(platform_run, tmp_path):
    _, end, notices, _ = run_platform(platform_run, tmp_path, lambda agent: "ok", limit=10)
    assert (end["outcome"], end["total_rounds"], end["llm_requests"]) == ("completed", 2, 8)
    assert "10 次" in notices["limit"]


def test_stopping_drops_the_round_in_progress(platform_run, tmp_path):
    stop = asyncio.Event()

    def answer(agent):
        if len(agent.history) == 2:
            return "ok"
        stop.set()
        return asyncio.sleep(30)

    _, end, _, _ = run_platform(platform_run, tmp_path, answer, stop=stop)
    assert (end["outcome"], end["total_rounds"], end["total_actions"]) == ("stopped", 1, 4)


def test_a_user_stop_is_not_reported_as_a_model_failure(platform_run, tmp_path):
    stop = asyncio.Event()

    calls = []

    async def later(result):
        await asyncio.sleep(0.01)
        return result

    def answer(agent):
        calls.append(agent)
        if len(calls) <= 4:  # round 1: one answer, then three refusals
            return "ok" if len(calls) == 1 else later(Exception("Error code: 401 - no"))
        stop.set()
        return asyncio.sleep(30)

    _, end, _, _ = run_platform(platform_run, tmp_path, answer, stop=stop)
    assert end["reason"] is None


def test_a_crash_is_reported_and_not_raised(platform_run, tmp_path):
    def answer(agent):
        raise KeyError("username")

    _, end, _, _ = run_platform(platform_run, tmp_path, answer)
    assert end["outcome"] == "failed" and end["reason"].startswith("推演过程出错") and "KeyError" in end["detail"]


def test_interviews_keep_the_answers_of_those_who_succeeded(platform_run, tmp_path):
    run, *_ = run_platform(platform_run, tmp_path, lambda agent: "ok")
    answers = asyncio.run(run.ask({0: "问", 1: "问", 9: "问"}))
    assert answers[0]["response"] == "答：问"
    assert "密钥" in answers[1]["error"] and answers[1]["response"] is None
    assert answers[9]["error"] == "没有这个角色"


@pytest.mark.parametrize("outcome, interviewed", [("completed", True), ("failed", False), ("stopped", False)])
def test_interviews_open_only_after_a_completed_run(tmp_path, monkeypatch, outcome, interviewed):
    closed = []

    class Run:
        def __init__(self, name, *args, **kwargs):
            self.name, self.env, self.outcome = name, object(), ""

        async def run(self):
            self.outcome = outcome

        def answer_with_chat_models(self):
            pass

        async def ask(self, questions):
            return {}

        async def close(self):
            closed.append(self.name)

    monkeypatch.setitem(sys.modules, "platform_run", types.SimpleNamespace(PlatformRun=Run))
    monkeypatch.setenv("MIROFISH_INTERVIEW_IDLE_MINUTES", "0.0001")
    config = tmp_path / "simulation_config.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["run", "--config", str(config), "--reddit-only"])
    asyncio.run(run_parallel_simulation.main(run_parallel_simulation.parse_args()))
    assert closed == ["reddit"]
    assert (tmp_path / "env_status.json").exists() == interviewed
    assert not (tmp_path / "twitter").exists()


@pytest.mark.parametrize("files, found", [
    (("config.json", "tokenizer.json", "model.safetensors"), True),
    (("config.json", "tokenizer.json", "pytorch_model.bin"), True),
    (("config.json", "tokenizer.json"), False),
    (("config.json", "model.safetensors"), False),
])
def test_only_a_complete_download_counts(tmp_path, monkeypatch, files, found):
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    monkeypatch.delenv("HUGGINGFACE_HUB_CACHE", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    assert recsys_model.local_copy() is None
    revision = tmp_path / "hub" / "models--Twitter--twhin-bert-base" / "snapshots" / "abc"
    revision.mkdir(parents=True)
    for name in files:
        (revision / name).write_text("x")
    assert recsys_model.local_copy() == (revision if found else None)


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_broken_link_into_blobs_does_not_count(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    revision = tmp_path / "models--Twitter--twhin-bert-base" / "snapshots" / "abc"
    revision.mkdir(parents=True)
    (revision / "config.json").write_text("{}")
    (revision / "tokenizer.json").write_text("{}")
    (revision / "model.safetensors").symlink_to(tmp_path / "blobs" / "missing")
    assert recsys_model.local_copy() is None


def test_a_finished_run_no_longer_says_it_is_about_to_retry(platform_run, tmp_path, monkeypatch):
    original = platform_run.ModelCalls
    monkeypatch.setattr(platform_run, "ModelCalls", lambda notify: original(notify, delays=(0.001,)))
    _, end, notices, _ = run_platform(platform_run, tmp_path, lambda agent: Exception("Error code: 429 - slow down"))
    assert end["outcome"] == "failed" and notices["model"] == ""


def test_stopping_during_a_wait_takes_the_retry_notice_back(platform_run, tmp_path, monkeypatch):
    stop = asyncio.Event()

    async def wait(seconds):
        stop.set()
        await asyncio.sleep(30)

    original = platform_run.ModelCalls
    monkeypatch.setattr(platform_run, "ModelCalls", lambda notify: original(notify, sleep=wait))
    _, end, notices, _ = run_platform(platform_run, tmp_path, lambda agent: Exception("Error code: 429 - slow down"),
                                      stop=stop)
    assert end["outcome"] != "completed" and notices["model"] == ""
