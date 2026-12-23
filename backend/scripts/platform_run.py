"""Runs one platform of a simulation in OASIS, from the opening posts to the last round.

Importing this loads OASIS and torch: seconds of work and hundreds of megabytes.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import time
import traceback
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

import oasis
from camel.models import ModelFactory
from camel.types import ModelPlatformType
from oasis import ActionType, LLMAction, ManualAction, generate_reddit_agent_graph, generate_twitter_agent_graph
from oasis.social_platform import recsys
from oasis.social_platform.channel import Channel
from oasis.social_platform.typing import RecsysType
from transformers import AutoModel, AutoTokenizer

import recsys_model
from action_logger import PlatformActionLogger
from activity_schedule import clock, minutes_per_round, pick_active_agents, total_rounds
from briefing import brief
from failure_text import Failure, classify, classify_call
from interviews import until_stopped
from llm_route import route_base_url, switch_model_route
from model_calls import CallBudget, ModelCalls
from trace_reader import read_new_actions

MAX_CONCURRENT_CALLS = 30


@dataclass(frozen=True)
class _Platform:
    label: str
    profiles: str
    load_agents: Callable
    # INTERVIEW is left out on purpose: only the user can start one.
    actions: Tuple[ActionType, ...]
    # The second model account, if there is one, goes to one platform so they do not share a rate limit.
    second_account: bool = False


_PLATFORMS = {
    "twitter": _Platform(
        "信息流平台", "twitter_profiles.csv", generate_twitter_agent_graph,
        (ActionType.CREATE_POST, ActionType.LIKE_POST, ActionType.REPOST, ActionType.FOLLOW,
         ActionType.DO_NOTHING, ActionType.QUOTE_POST)),
    "reddit": _Platform(
        "社区论坛", "reddit_profiles.json", generate_reddit_agent_graph,
        (ActionType.LIKE_POST, ActionType.DISLIKE_POST, ActionType.CREATE_POST, ActionType.CREATE_COMMENT,
         ActionType.LIKE_COMMENT, ActionType.DISLIKE_COMMENT, ActionType.SEARCH_POSTS, ActionType.SEARCH_USER,
         ActionType.TREND, ActionType.REFRESH, ActionType.DO_NOTHING, ActionType.FOLLOW, ActionType.MUTE),
        second_account=True),
}


def create_model(config: Dict[str, Any], second_account: bool):
    env = os.environ.get
    model, key = env("LLM_MODEL_NAME") or config.get("llm_model") or "gpt-4o-mini", env("LLM_API_KEY")
    # Under the Studio, the "simulation" order of its model router.
    url = route_base_url("simulation", env("LLM_BASE_URL", ""))
    if second_account and env("LLM_BOOST_API_KEY"):
        key, url = env("LLM_BOOST_API_KEY"), env("LLM_BOOST_BASE_URL", "")
        model = env("LLM_BOOST_MODEL_NAME") or model
    key = key or env("OPENAI_API_KEY")
    if not key:
        raise ValueError("缺少 API Key，请先在模型设置里填写。")
    return ModelFactory.create(model_platform=ModelPlatformType.OPENAI, model_type=model, api_key=key,
                               url=url or None)


def load_ranking() -> bool:
    """Give OASIS the model that ranks the Twitter feed. False when there is none to load."""
    folder = recsys_model.local_copy()
    if folder is None:
        return False
    try:
        recsys.twhin_tokenizer = AutoTokenizer.from_pretrained(folder, model_max_length=512)
        recsys.twhin_model = AutoModel.from_pretrained(folder).to(recsys.device)
    except Exception:
        traceback.print_exc()
        return False
    return True


class PlatformRun:
    def __init__(self, name: str, config: Dict[str, Any], directory: str, *, journal: PlatformActionLogger,
                 stop: asyncio.Event, budget: CallBudget, max_rounds: Optional[int] = None):
        self.name, self.config, self.directory, self.journal = name, config, directory, journal
        self.label = _PLATFORMS[name].label
        self.db_path = os.path.join(directory, f"{name}_simulation.db")
        self.rounds = total_rounds(config, max_rounds)
        self.outcome = ""  # completed, stopped (kept what it had) or failed (has nothing to show)
        self.env = self.model = None
        self._stop, self._budget = stop, budget
        self._calls = ModelCalls(lambda text: journal.log_notice("model", text and f"{self.label}：{text}"))
        self._names: Dict[int, str] = {}
        self._answers: Dict[int, Dict[str, Any]] = {}
        self._last_rowid = self._total_actions = self._done = 0

    def say(self, message: str) -> None:
        print(f"[{datetime.now():%H:%M:%S}] [{self.label}] {message}", flush=True)

    async def run(self) -> None:
        """Never raises: the other platform's paid work must survive a crash of this one."""
        failure, detail = None, ""
        try:
            await self._open()
            self.journal.log_simulation_start(self.config, total_rounds=self.rounds)
            started = time.monotonic()
            failure = await self._simulate()
            detail = self._calls.last_detail if failure else ""
            self.say(f"结束：{self._done}/{self.rounds} 轮，{self._total_actions} 个动作，"
                     f"{self._calls.requests} 次模型请求（{self._calls.failures} 次没有回应），"
                     f"用时 {time.monotonic() - started:.0f} 秒")
        except Exception as error:
            traceback.print_exc()
            failure, detail = classify(error), traceback.format_exc()[-2000:]
            if failure.kind == "unknown":
                failure = Failure("crash", f"推演过程出错：{str(error)[:200] or type(error).__name__}")
        self._calls.end_wait()
        if failure:
            self.outcome = "stopped" if self._calls.acted else "failed"
            self.say(failure.summary)
        else:
            self.outcome = "stopped" if self._stop.is_set() else "completed"
        if self._calls.failures and not failure:
            self.journal.log_notice("failures", f"{self.label}有 {self._calls.failures} 次模型请求没有得到回应，"
                                                "对应的角色当轮没有行动。")
        self.journal.log_simulation_end(
            self._done, self._total_actions, outcome=self.outcome, reason=failure and failure.summary,
            detail=detail, llm_requests=self._calls.requests, llm_failures=self._calls.failures)

    async def _open(self) -> None:
        spec = _PLATFORMS[self.name]
        self.model = create_model(self.config, spec.second_account)
        graph = await spec.load_agents(profile_path=os.path.join(self.directory, spec.profiles), model=self.model,
                                       available_actions=list(spec.actions))
        self._brief_agents(graph)
        self._names = {agent_id: getattr(agent, "name", None) or f"Agent_{agent_id}"
                       for agent_id, agent in graph.get_agents()}
        # The names from the material read better than the account names OASIS uses.
        self._names.update((agent["agent_id"], agent["entity_name"]) for agent in self.config.get("agent_configs") or []
                           if agent.get("agent_id") is not None and agent.get("entity_name"))
        if os.path.exists(self.db_path):
            os.remove(self.db_path)
        platform = oasis.DefaultPlatformType(self.name)
        if self.name == "twitter" and not load_ranking():
            # The settings OASIS uses for its default Twitter platform, with another ranking.
            platform = oasis.Platform(db_path=self.db_path, channel=Channel(), recsys_type="random",
                                      refresh_rec_post_count=2, max_rec_post_len=2, following_post_count=3)
            self._explain_random_feed()
        self.env = oasis.make(agent_graph=graph, platform=platform, database_path=self.db_path,
                              semaphore=MAX_CONCURRENT_CALLS)
        await self.env.reset()
        self._watch_model_calls()
        self.say(f"环境已启动：{len(self._names)} 个角色，{self.rounds} 轮")

    def _brief_agents(self, graph) -> None:
        topics = (self.config.get("event_config") or {}).get("hot_topics") or []
        configs = {agent.get("agent_id"): agent for agent in self.config.get("agent_configs") or []}
        for agent_id, agent in graph.get_agents():
            message = agent.system_message
            message.content = brief(message.content, configs.get(agent_id) or {}, topics)
            agent.init_messages()  # puts the changed instructions into the memory

    def _watch_model_calls(self) -> None:
        """OASIS drops the outcome of every model call; route them through ``ModelCalls`` instead."""
        act, interview = self.env._perform_llm_action, self.env._perform_interview_action

        async def watched_act(agent):
            history = agent.memory._chat_history_block.storage.memory_list
            length = len(history)
            return await self._calls.perform(lambda: act(agent), undo=lambda: history.__delitem__(slice(length, None)))

        async def watched_interview(agent, prompt):
            try:
                self._answers[agent.social_agent_id] = {"response": (await interview(agent, prompt))["content"]}
            except Exception as error:
                self.say(f"采访没有得到回答：{str(error)[:500]}")
                self._answers[agent.social_agent_id] = {"error": classify_call(error).summary}

        self.env._perform_llm_action, self.env._perform_interview_action = watched_act, watched_interview

    def _explain_random_feed(self) -> None:
        self.journal.log_notice("recsys", "推荐模型不可用，信息流平台这次改用随机推荐：角色能看到帖子，但不是按兴趣排的。"
                                          "国内服务器可以设置 HF_ENDPOINT，从镜像下载模型。")

    def _check_feed(self) -> None:
        """OASIS hides a ranking that fails. Agents would then scroll an empty feed to the end."""
        if self.env.platform.recsys_type != RecsysType.TWHIN:
            return
        with closing(sqlite3.connect(self.db_path)) as database:
            if not database.execute("SELECT EXISTS (SELECT 1 FROM rec)").fetchone()[0]:
                self.env.platform.recsys_type = RecsysType.RANDOM
                self._explain_random_feed()

    async def _simulate(self) -> Optional[Failure]:
        """All rounds. Returns why the run ended early, if it was not the user's choice."""
        self.journal.log_round_start(0, clock(self.config, 0)[1])
        await self._publish_opening_posts()
        opening_posts = self._record(0)
        self.journal.log_round_end(0, opening_posts)
        for index in range(self.rounds):
            if self._stop.is_set():
                return None
            number, (day, hour) = index + 1, clock(self.config, index)
            chosen = pick_active_agents(self.config, hour)
            agents = [self.env.agent_graph.get_agent(agent_id) for agent_id in chosen if agent_id in self._names]
            if not self._budget.take(len(agents)):
                self.journal.log_notice("limit", f"{self.label}在第 {self._done} 轮结束：再跑一轮会超过你设的"
                                                 f" {self._budget.limit} 次模型调用上限。")
                return None
            self.journal.log_round_start(number, hour)
            finished = not agents or await until_stopped(
                self.env.step({agent: LLMAction() for agent in agents}), self._stop)
            if index == 0 and agents and opening_posts:
                self._check_feed()
            count = self._record(number)
            failure = self._calls.verdict() if finished else None  # else the user ended it
            if finished and not failure:
                self._done = number
            self.journal.log_round_end(
                number, count, simulated_hours=number * minutes_per_round(self.config) // 60,
                llm_requests=self._calls.requests, llm_failures=self._calls.failures)
            if failure:
                return failure
            if number % 20 == 0:
                self.say(f"第 {day} 天 {hour:02d}:00，{number}/{self.rounds} 轮")
        return None

    async def _publish_opening_posts(self) -> None:
        posts: Dict[Any, list] = {}
        for post in (self.config.get("event_config") or {}).get("initial_posts") or []:
            if post.get("poster_agent_id", 0) in self._names:
                agent = self.env.agent_graph.get_agent(post.get("poster_agent_id", 0))
                posts.setdefault(agent, []).append(
                    ManualAction(action_type=ActionType.CREATE_POST, action_args={"content": post.get("content", "")}))
        if posts:
            await self.env.step(posts)

    def _record(self, number: int) -> int:
        """Copy what happened since the last call from the database to the action log."""
        try:
            actions, self._last_rowid = read_new_actions(self.db_path, self._last_rowid, self._names)
        except sqlite3.Error as error:
            self.say(f"读取动作记录失败，下一轮再读：{error}")
            return 0
        for action in actions:
            self.journal.log_action(number, action["agent_id"], action["agent_name"], action["action_type"],
                                    action["action_args"])
        self._total_actions += len(actions)
        return len(actions)

    def answer_with_chat_models(self) -> None:
        """Interviews use the "chat" model order from here on."""
        switch_model_route(self.model, "chat")

    async def ask(self, questions: Dict[int, str]) -> Dict[int, Dict[str, Any]]:
        """One question per agent. An agent that fails does not cost the others their answer."""
        self._answers = {}
        await self.env.step({
            self.env.agent_graph.get_agent(agent_id):
                ManualAction(action_type=ActionType.INTERVIEW, action_args={"prompt": prompt})
            for agent_id, prompt in questions.items() if agent_id in self._names})
        now = datetime.now().isoformat()
        return {agent_id: {"agent_id": agent_id, "response": None, "timestamp": now,
                           **self._answers.get(agent_id, {"error": "没有这个角色"})} for agent_id in questions}

    async def close(self) -> None:
        if self.env is not None:
            await self.env.close()
