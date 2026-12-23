"""Answers the engine's interview commands once a run is over.

The engine drops a JSON file into ``ipc_commands`` and waits for one of the same name in
``ipc_responses``. ``env_status.json`` tells it whether anyone is there to answer.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional

# platform -> answers {agent_id: prompt} with {agent_id: {"response": ...} or {"error": ...}}
Ask = Callable[[Dict[int, str]], Awaitable[Dict[int, Dict[str, Any]]]]


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    """The engine polls these files, so it must never see half of one."""
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for _ in range(20):
        try:
            return os.replace(partial, path)
        except PermissionError:  # Windows, while the engine has the old file open
            time.sleep(0.05)
    os.replace(partial, path)


async def until_stopped(work: Awaitable[Any], stop: asyncio.Event) -> bool:
    """Wait for ``work``, or drop it as soon as the user stops the run. False when dropped."""
    task, stopped = asyncio.ensure_future(work), asyncio.ensure_future(stop.wait())
    await asyncio.wait({task, stopped}, return_when=asyncio.FIRST_COMPLETED)
    stopped.cancel()
    if task.done():
        task.result()
        return True
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return False


class InterviewServer:
    def __init__(self, directory: str, platforms: Dict[str, Ask], idle_minutes: float = 0):
        self.platforms = platforms
        self.idle_minutes = idle_minutes
        self._status_file = Path(directory) / "env_status.json"
        self._commands = Path(directory) / "ipc_commands"
        self._responses = Path(directory) / "ipc_responses"
        self._commands.mkdir(parents=True, exist_ok=True)
        self._responses.mkdir(parents=True, exist_ok=True)

    async def serve(self, stop: asyncio.Event, poll_seconds: float = 0.5) -> None:
        """Answer until told to close, stopped, or left alone for ``idle_minutes`` (0: no limit).

        A finished run holds more than a gigabyte of memory, so it must not wait forever.
        """
        clock = asyncio.get_running_loop().time
        last_used = clock()
        self._publish("alive")
        try:
            while not stop.is_set():
                command = self._next_command()
                if command is not None:
                    if command.get("command_type") == "close_env":
                        self._respond(command.get("command_id"), {"message": "环境即将关闭"})
                        return
                    await until_stopped(self._handle(command), stop)
                    last_used = clock()
                elif self.idle_minutes and clock() - last_used > self.idle_minutes * 60:
                    print(f"已有 {self.idle_minutes:g} 分钟没有采访，自动结束并释放内存。", flush=True)
                    return
                else:
                    try:
                        await asyncio.wait_for(stop.wait(), poll_seconds)
                    except asyncio.TimeoutError:
                        pass
        finally:
            self._publish("stopped")

    def _publish(self, status: str) -> None:
        available = self.platforms if status == "alive" else {}
        _write_json(self._status_file, {
            "status": status,
            "twitter_available": "twitter" in available,
            "reddit_available": "reddit" in available,
            "idle_minutes": self.idle_minutes,
            "timestamp": datetime.now().isoformat(),
        })

    def _next_command(self) -> Optional[Dict[str, Any]]:
        """The oldest command that has been written completely."""
        waiting = []
        for path in self._commands.glob("*.json"):
            try:
                waiting.append((path.stat().st_mtime, json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue  # still being written, or withdrawn by the engine
        return min(waiting, key=lambda item: item[0])[1] if waiting else None

    def _respond(self, command_id: str, result: Any = None, error: Optional[str] = None) -> None:
        _write_json(self._responses / f"{command_id}.json", {
            "command_id": command_id,
            "status": "failed" if error else "completed",
            "result": result,
            "error": error,
            "timestamp": datetime.now().isoformat(),
        })
        (self._commands / f"{command_id}.json").unlink(missing_ok=True)

    async def _handle(self, command: Dict[str, Any]) -> None:
        kind, args = command.get("command_type"), command.get("args") or {}
        try:
            if kind == "interview":
                result, error = await self._interview(args)
            elif kind == "batch_interview":
                result, error = await self._batch(args)
            else:
                result, error = None, f"未知命令类型: {kind}"
        except Exception as failure:  # one bad command must not end the session for everyone
            result, error = None, str(failure) or type(failure).__name__
        self._respond(command.get("command_id"), result, error)

    async def _interview(self, args: Dict[str, Any]):
        agent_id, prompt, wanted = args.get("agent_id", 0), args.get("prompt", ""), args.get("platform")
        single = wanted in ("twitter", "reddit")
        platforms = [name for name in ([wanted] if single else self.platforms) if name in self.platforms]
        if not platforms:
            return None, "这场推演没有包含这个平台" if single else "没有可用的模拟环境"
        answers = await asyncio.gather(*(self.platforms[name]({agent_id: prompt}) for name in platforms))
        by_platform = {name: {**answer[agent_id], "platform": name} for name, answer in zip(platforms, answers)}
        errors = [answer["error"] for answer in by_platform.values() if answer.get("error")]
        if len(errors) == len(platforms):
            return None, errors[0]
        if single:
            return by_platform[wanted], None
        return {"agent_id": agent_id, "prompt": prompt, "platforms": by_platform}, None

    async def _batch(self, args: Dict[str, Any]):
        questions: Dict[str, Dict[int, str]] = {}
        for item in args.get("interviews") or []:
            wanted = item.get("platform") or args.get("platform")
            for name in ([wanted] if wanted in ("twitter", "reddit") else self.platforms):
                if name in self.platforms:
                    questions.setdefault(name, {})[item.get("agent_id")] = item.get("prompt", "")
        results, errors = {}, {}
        for name, prompts in questions.items():
            for agent_id, answer in (await self.platforms[name](prompts)).items():
                bucket = errors if answer.get("error") else results
                bucket[f"{name}_{agent_id}"] = {**answer, "platform": name}
        if not results:
            return None, next((answer["error"] for answer in errors.values()), "没有成功的采访")
        return {"interviews_count": len(results), "results": results, "errors": errors}, None
