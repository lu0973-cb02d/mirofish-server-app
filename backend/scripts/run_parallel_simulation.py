"""Runs a prepared simulation on one or both platforms, then answers interviews.

    python run_parallel_simulation.py --config <simulation>/simulation_config.json
        [--twitter-only | --reddit-only] [--max-rounds N] [--max-calls N] [--no-wait]

The engine starts one such process per simulation and follows it through the files next to
the configuration:

    twitter/actions.jsonl, reddit/actions.jsonl    actions and progress (see action_logger.py)
    twitter_simulation.db, reddit_simulation.db    the OASIS databases
    env_status.json, ipc_commands, ipc_responses   interviews after the run (see interviews.py)
"""

import os
import sys

if sys.platform == "win32":
    # OASIS opens its files without naming an encoding.
    import builtins

    _open = builtins.open

    def _open_utf8(file, mode="r", buffering=-1, encoding=None, *args, **kwargs):
        return _open(file, mode, buffering, encoding or (None if "b" in mode else "utf-8"), *args, **kwargs)

    builtins.open = _open_utf8
    os.environ.setdefault("PYTHONUTF8", "1")
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")

import argparse
import asyncio
import json
import logging
import shutil
import signal
from pathlib import Path

from dotenv import load_dotenv

import recsys_model
from action_logger import PlatformActionLogger
from interviews import InterviewServer
from model_calls import CallBudget

_BACKEND = Path(__file__).resolve().parents[1]
for _env_file in (_BACKEND.parent / ".env", _BACKEND / ".env"):
    if _env_file.exists():
        load_dotenv(_env_file)
        break


def _minutes(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name) or default))
    except ValueError:
        return default


def install_signal_handlers(stop: asyncio.Event) -> None:
    """The first signal ends the run cleanly, a second one at once."""
    loop = asyncio.get_running_loop()

    def on_signal() -> None:
        if stop.is_set():
            os._exit(1)
        print("收到停止信号，正在收尾…", flush=True)
        stop.set()

    for number in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(number, on_signal)
        except NotImplementedError:  # Windows
            signal.signal(number, lambda *_: loop.call_soon_threadsafe(on_signal))


async def fetch_recsys_model(journal: PlatformActionLogger, stop: asyncio.Event) -> None:
    """Download the recommendation model if this machine does not have it yet.

    OASIS would try that by itself, but it hides a failure, retries every round and shows every
    agent an empty feed.
    """
    limit = _minutes("MIROFISH_RECSYS_DOWNLOAD_MINUTES", 15)
    if not recsys_model.local_copy() and limit and await asyncio.to_thread(recsys_model.is_reachable):
        journal.log_notice("recsys", "第一次推演要下载推荐模型（约 1.1 GB），下载好就开始。")
        print("正在下载推荐模型…", flush=True)
        download = await asyncio.create_subprocess_exec(sys.executable, recsys_model.__file__, "--download")
        stopped = asyncio.ensure_future(stop.wait())
        await asyncio.wait({asyncio.ensure_future(download.wait()), stopped}, timeout=limit * 60,
                           return_when=asyncio.FIRST_COMPLETED)
        stopped.cancel()
        if download.returncode is None:
            download.kill()  # the next run resumes where this one got to
            await download.wait()
        journal.log_notice("recsys", "")


def silence_oasis(directory: str) -> None:
    """OASIS logs every observation of every agent, to files in the working directory."""
    for name in ("social.agent", "social.twitter", "social.rec", "oasis.env", "table"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.CRITICAL)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.propagate = False
    shutil.rmtree(os.path.join(directory, "log"), ignore_errors=True)


async def main(args: argparse.Namespace) -> None:
    stop = asyncio.Event()
    install_signal_handlers(stop)
    directory = os.path.dirname(os.path.abspath(args.config))
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    names = ["twitter"] if args.twitter_only else ["reddit"] if args.reddit_only else ["twitter", "reddit"]
    journals = {name: PlatformActionLogger(name, directory) for name in names}

    if "twitter" in names:
        await fetch_recsys_model(journals["twitter"], stop)
    if stop.is_set():
        return
    from platform_run import PlatformRun  # loads OASIS and torch, which takes a while

    silence_oasis(directory)
    await asyncio.sleep(0)  # a stop signal that came in meanwhile is only noticed now
    if stop.is_set():
        return
    budget = CallBudget(args.max_calls)
    runs = {name: PlatformRun(name, config, directory, journal=journals[name], stop=stop, budget=budget,
                              max_rounds=args.max_rounds) for name in names}
    await asyncio.gather(*(run.run() for run in runs.values()))

    if not args.no_wait and any(run.outcome == "completed" for run in runs.values()):
        for run in runs.values():
            run.answer_with_chat_models()
        await InterviewServer(directory, {name: run.ask for name, run in runs.items() if run.env is not None},
                              _minutes("MIROFISH_INTERVIEW_IDLE_MINUTES", 180)).serve(stop)
    for run in runs.values():
        await run.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, help="simulation_config.json 的路径")
    platform = parser.add_mutually_exclusive_group()
    platform.add_argument("--twitter-only", action="store_true", help="只跑信息流平台")
    platform.add_argument("--reddit-only", action="store_true", help="只跑社区论坛")
    parser.add_argument("--max-rounds", type=int, help="最多跑多少轮")
    parser.add_argument("--max-calls", type=int, help="最多调用多少次模型，到了就正常结束")
    parser.add_argument("--no-wait", action="store_true", help="推演结束后直接退出，不等待采访")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
