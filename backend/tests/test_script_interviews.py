"""The interview window after a run, driven through the engine's own IPC client."""

import asyncio
import json
import os
import sys
from pathlib import Path


from app.services.simulation_ipc import CommandType, SimulationIPCClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import interviews  # noqa: E402
from interviews import InterviewServer  # noqa: E402


def platform(name, failing=()):
    async def ask(questions):
        return {agent: {"error": f"{name}没答上"} if agent in failing else {"response": f"{name}:{prompt}"}
                for agent, prompt in questions.items()}
    return ask


def served(directory, platforms, scenario, idle_minutes=0):
    """Run ``scenario(ask, stop, task)`` against a live server and stop it afterwards."""
    client = SimulationIPCClient(str(directory))

    async def ask(kind, **args):
        return await asyncio.to_thread(client.send_command, CommandType(kind), args, 3, 0.01)

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(InterviewServer(str(directory), platforms, idle_minutes).serve(stop, 0.01))
        try:
            return await scenario(ask, stop, task)
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    return asyncio.run(main())


def status(directory):
    return json.loads((directory / "env_status.json").read_text(encoding="utf-8"))


BOTH = {"twitter": platform("twitter", failing={2}), "reddit": platform("reddit", failing={2, 3})}


def test_single_and_batch_interviews(tmp_path):
    async def scenario(ask, stop, task):
        both = await ask("interview", agent_id=1, prompt="问")
        assert status(tmp_path)["twitter_available"] and status(tmp_path)["reddit_available"]
        assert {name: a["response"] for name, a in both.result["platforms"].items()} == {
            "twitter": "twitter:问", "reddit": "reddit:问"}
        one = await ask("interview", agent_id=1, prompt="问", platform="reddit")
        assert one.result["response"] == "reddit:问"
        half = await ask("interview", agent_id=3, prompt="问")
        assert half.status.value == "completed" and half.result["platforms"]["reddit"]["error"] == "reddit没答上"
        none = await ask("interview", agent_id=2, prompt="问")
        assert (none.status.value, none.error) == ("failed", "twitter没答上")
        batch = await ask("batch_interview", interviews=[
            {"agent_id": 1, "prompt": "甲"}, {"agent_id": 3, "prompt": "乙", "platform": "reddit"},
            {"agent_id": 2, "prompt": "丙"}])
        assert set(batch.result["results"]) == {"twitter_1", "reddit_1"}
        assert set(batch.result["errors"]) == {"reddit_3", "twitter_2", "reddit_2"}
        assert batch.result["interviews_count"] == 2
        all_failed = await ask("batch_interview", interviews=[{"agent_id": 2, "prompt": "丙"}])
        assert all_failed.status.value == "failed" and all_failed.error.endswith("没答上")
        assert set(all_failed.result["errors"]) == {"twitter_2", "reddit_2"} and not all_failed.result["results"]

    served(tmp_path, BOTH, scenario)
    assert status(tmp_path)["status"] == "stopped" and not status(tmp_path)["reddit_available"]
    assert not list((tmp_path / "ipc_commands").iterdir())


def test_bad_commands_and_crashes_do_not_end_the_session(tmp_path):
    async def broken(questions):
        raise RuntimeError("数据库坏了")

    async def scenario(ask, stop, task):
        missing = await ask("interview", agent_id=1, prompt="问", platform="twitter")
        assert missing.error == "这场推演没有包含这个平台"
        assert (await ask("interview", agent_id=1, prompt="问")).error == "数据库坏了"
        command = tmp_path / "ipc_commands" / "c1.json"
        command.write_text(json.dumps({"command_id": "c1", "command_type": "dance"}), encoding="utf-8")
        response = tmp_path / "ipc_responses" / "c1.json"
        while not response.exists():
            await asyncio.sleep(0.01)
        assert "dance" in json.loads(response.read_text(encoding="utf-8"))["error"]
        assert not task.done()

    served(tmp_path, {"reddit": broken}, scenario)


def test_half_written_command_is_answered_once_complete(tmp_path):
    text = json.dumps({"command_id": "c1", "command_type": "interview", "args": {"agent_id": 1, "prompt": "问"}})

    async def scenario(ask, stop, task):
        command, response = tmp_path / "ipc_commands" / "c1.json", tmp_path / "ipc_responses" / "c1.json"
        command.write_text(text[:30], encoding="utf-8")
        await asyncio.sleep(0.05)
        assert not task.done() and not response.exists() and command.exists()
        command.write_text(text, encoding="utf-8")
        while not response.exists():
            await asyncio.sleep(0.01)

    served(tmp_path, BOTH, scenario)


def test_close_command_ends_the_session(tmp_path):
    async def scenario(ask, stop, task):
        assert (await ask("close_env")).status.value == "completed"
        await asyncio.wait_for(asyncio.shield(task), 1)
        assert not stop.is_set() and status(tmp_path)["status"] == "stopped"

    served(tmp_path, BOTH, scenario)


def test_idle_time_counts_from_the_last_interview(tmp_path):
    async def scenario(ask, stop, task):
        for _ in range(2):
            await asyncio.sleep(0.35)
            await ask("interview", agent_id=1, prompt="问")
        await asyncio.sleep(0.2)  # 0.9 s in all, more than the 0.5 s limit
        assert not task.done()
        await asyncio.wait_for(asyncio.shield(task), 2)
        assert status(tmp_path)["status"] == "stopped"

    served(tmp_path, BOTH, scenario, idle_minutes=0.5 / 60)


def test_stop_is_honoured_while_answering(tmp_path):
    async def slow(questions):
        await asyncio.sleep(1)
        return {agent: {"response": "晚了"} for agent in questions}

    async def scenario(ask, stop, task):
        command = {"command_id": "c1", "command_type": "interview", "args": {"agent_id": 1, "prompt": "问"}}
        (tmp_path / "ipc_commands" / "c1.json").write_text(json.dumps(command), encoding="utf-8")
        await asyncio.sleep(0.1)
        stop.set()
        await asyncio.wait_for(asyncio.shield(task), 0.3)

    served(tmp_path, {"reddit": slow}, scenario)


def test_the_engine_never_sees_half_a_file(tmp_path, monkeypatch):
    published, direct = [], []
    real_replace, real_write = os.replace, Path.write_text

    def replace(source, target):
        json.loads(Path(source).read_text(encoding="utf-8"))  # complete before it gets its name
        published.append(Path(target).name)
        real_replace(source, target)

    def write_text(path, *args, **kwargs):
        if path.name == "env_status.json" or path.parent.name == "ipc_responses" and path.suffix == ".json":
            direct.append(path.name)
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(interviews.os, "replace", replace)
    monkeypatch.setattr(Path, "write_text", write_text)

    async def scenario(ask, stop, task):
        await ask("close_env")

    served(tmp_path, BOTH, scenario)
    assert not direct and len(published) == 3  # alive, the answer, stopped
