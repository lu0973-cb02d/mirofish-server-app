"""
Zep图谱记忆更新服务
将模拟中的Agent活动动态更新到Zep图谱中
"""

import errno
import itertools
import json
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Iterator, List, Optional

import httpx

from ..utils.atomic_io import write_json_atomic
from ..utils.logger import get_logger
from ..utils.locale import get_locale, set_locale
from ..utils.zep import (
    _retry_after_seconds,
    call_zep_read_with_retry,
    get_zep_client,
    is_retryable_zep_error,
    zep_failure,
    ZEP_HTTP_REQUEST_TIMEOUT_SECONDS,
    ZEP_INGESTION_WAIT_TIMEOUT_SECONDS,
)

logger = get_logger('mirofish.zep_graph_memory_updater')


@dataclass
class AgentActivity:
    """Agent活动记录"""
    platform: str           # twitter / reddit
    agent_id: int
    agent_name: str
    action_type: str        # CREATE_POST, LIKE_POST, etc.
    action_args: Dict[str, Any]
    round_num: int
    timestamp: str

    @classmethod
    def from_record(cls, record: Dict[str, Any], platform: str) -> Optional["AgentActivity"]:
        """actions.jsonl 的一行。事件、没成功的动作和「什么都没做」不进图谱，返回 None。"""
        if "event_type" in record or record.get("success") is False or record.get("action_type") == "DO_NOTHING":
            return None
        return cls(
            platform=platform,
            agent_id=record.get("agent_id", 0),
            agent_name=record.get("agent_name", ""),
            action_type=record.get("action_type", ""),
            action_args=record.get("action_args") or {},
            round_num=record.get("round", 0),
            timestamp=record.get("timestamp") or datetime.now().isoformat(),
        )

    def to_episode_text(self) -> str:
        """
        将活动转换为可以发送给Zep的文本描述
        
        采用自然语言描述格式，让Zep能够从中提取实体和关系
        不添加模拟相关的前缀，避免误导图谱更新
        """
        # 根据不同的动作类型生成不同的描述
        action_descriptions = {
            "CREATE_POST": self._describe_create_post,
            "LIKE_POST": self._describe_like_post,
            "DISLIKE_POST": self._describe_dislike_post,
            "REPOST": self._describe_repost,
            "QUOTE_POST": self._describe_quote_post,
            "FOLLOW": self._describe_follow,
            "CREATE_COMMENT": self._describe_create_comment,
            "LIKE_COMMENT": self._describe_like_comment,
            "DISLIKE_COMMENT": self._describe_dislike_comment,
            "SEARCH_POSTS": self._describe_search,
            "SEARCH_USER": self._describe_search_user,
            "MUTE": self._describe_mute,
        }
        
        describe_func = action_descriptions.get(self.action_type, self._describe_generic)
        description = describe_func()
        
        # Keep the event time in the source text as well as episode metadata so
        # temporal extraction does not collapse a multi-action batch.
        return (
            f"[{self.timestamp}] [{self.platform} round {self.round_num}] "
            f"{self.agent_name}: {description}"
        )
    
    def _describe_create_post(self) -> str:
        content = self.action_args.get("content", "")
        if content:
            return f"发布了一条帖子：「{content}」"
        return "发布了一条帖子"
    
    def _describe_like_post(self) -> str:
        """点赞帖子 - 包含帖子原文和作者信息"""
        post_content = self.action_args.get("post_content", "")
        post_author = self.action_args.get("post_author_name", "")
        
        if post_content and post_author:
            return f"点赞了{post_author}的帖子：「{post_content}」"
        elif post_content:
            return f"点赞了一条帖子：「{post_content}」"
        elif post_author:
            return f"点赞了{post_author}的一条帖子"
        return "点赞了一条帖子"
    
    def _describe_dislike_post(self) -> str:
        """踩帖子 - 包含帖子原文和作者信息"""
        post_content = self.action_args.get("post_content", "")
        post_author = self.action_args.get("post_author_name", "")
        
        if post_content and post_author:
            return f"踩了{post_author}的帖子：「{post_content}」"
        elif post_content:
            return f"踩了一条帖子：「{post_content}」"
        elif post_author:
            return f"踩了{post_author}的一条帖子"
        return "踩了一条帖子"
    
    def _describe_repost(self) -> str:
        """转发帖子 - 包含原帖内容和作者信息"""
        original_content = self.action_args.get("original_content", "")
        original_author = self.action_args.get("original_author_name", "")
        
        if original_content and original_author:
            return f"转发了{original_author}的帖子：「{original_content}」"
        elif original_content:
            return f"转发了一条帖子：「{original_content}」"
        elif original_author:
            return f"转发了{original_author}的一条帖子"
        return "转发了一条帖子"
    
    def _describe_quote_post(self) -> str:
        """引用帖子 - 包含原帖内容、作者信息和引用评论"""
        original_content = self.action_args.get("original_content", "")
        original_author = self.action_args.get("original_author_name", "")
        quote_content = self.action_args.get("quote_content", "") or self.action_args.get("content", "")
        
        base = ""
        if original_content and original_author:
            base = f"引用了{original_author}的帖子「{original_content}」"
        elif original_content:
            base = f"引用了一条帖子「{original_content}」"
        elif original_author:
            base = f"引用了{original_author}的一条帖子"
        else:
            base = "引用了一条帖子"
        
        if quote_content:
            base += f"，并评论道：「{quote_content}」"
        return base
    
    def _describe_follow(self) -> str:
        """关注用户 - 包含被关注用户的名称"""
        target_user_name = self.action_args.get("target_user_name", "")
        
        if target_user_name:
            return f"关注了用户「{target_user_name}」"
        return "关注了一个用户"
    
    def _describe_create_comment(self) -> str:
        """发表评论 - 包含评论内容和所评论的帖子信息"""
        content = self.action_args.get("content", "")
        post_content = self.action_args.get("post_content", "")
        post_author = self.action_args.get("post_author_name", "")
        
        if content:
            if post_content and post_author:
                return f"在{post_author}的帖子「{post_content}」下评论道：「{content}」"
            elif post_content:
                return f"在帖子「{post_content}」下评论道：「{content}」"
            elif post_author:
                return f"在{post_author}的帖子下评论道：「{content}」"
            return f"评论道：「{content}」"
        return "发表了评论"
    
    def _describe_like_comment(self) -> str:
        """点赞评论 - 包含评论内容和作者信息"""
        comment_content = self.action_args.get("comment_content", "")
        comment_author = self.action_args.get("comment_author_name", "")
        
        if comment_content and comment_author:
            return f"点赞了{comment_author}的评论：「{comment_content}」"
        elif comment_content:
            return f"点赞了一条评论：「{comment_content}」"
        elif comment_author:
            return f"点赞了{comment_author}的一条评论"
        return "点赞了一条评论"
    
    def _describe_dislike_comment(self) -> str:
        """踩评论 - 包含评论内容和作者信息"""
        comment_content = self.action_args.get("comment_content", "")
        comment_author = self.action_args.get("comment_author_name", "")
        
        if comment_content and comment_author:
            return f"踩了{comment_author}的评论：「{comment_content}」"
        elif comment_content:
            return f"踩了一条评论：「{comment_content}」"
        elif comment_author:
            return f"踩了{comment_author}的一条评论"
        return "踩了一条评论"
    
    def _describe_search(self) -> str:
        """搜索帖子 - 包含搜索关键词"""
        query = self.action_args.get("query", "") or self.action_args.get("keyword", "")
        return f"搜索了「{query}」" if query else "进行了搜索"
    
    def _describe_search_user(self) -> str:
        """搜索用户 - 包含搜索关键词"""
        query = self.action_args.get("query", "") or self.action_args.get("username", "")
        return f"搜索了用户「{query}」" if query else "搜索了用户"
    
    def _describe_mute(self) -> str:
        """屏蔽用户 - 包含被屏蔽用户的名称"""
        target_user_name = self.action_args.get("target_user_name", "")
        
        if target_user_name:
            return f"屏蔽了用户「{target_user_name}」"
        return "屏蔽了一个用户"
    
    def _describe_generic(self) -> str:
        # 对于未知的动作类型，生成通用描述
        return f"执行了{self.action_type}操作"


PLATFORMS = ("twitter", "reddit")


def action_log(directory: str, platform: str) -> str:
    return os.path.join(directory, platform, "actions.jsonl")


def logged_activities(directory: str, platform: str) -> Iterator[AgentActivity]:
    """Every action of a run that belongs in the graph, in the order it was logged."""
    try:
        # errors="replace": a killed process can leave the last line cut inside a character
        log = open(action_log(directory, platform), encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return
    with log:
        for line in log:
            try:
                activity = AgentActivity.from_record(json.loads(line), platform)
            except ValueError:
                continue  # the last line of a process that was killed while writing
            if activity is not None:
                yield activity


class GraphWrites:
    """``graph_writes.json``: how much of a run has reached its graph.

    It is saved after every batch, so a retry, a re-run and an engine that comes back from a
    crash all know where to carry on, and what to take out again.
    """

    FILE = "graph_writes.json"

    def __init__(self, directory: str, graph_id: str):
        self.path = os.path.join(directory, self.FILE)
        self.graph_id = graph_id
        self.episodes: List[str] = []        # what this run added
        self.handled: Dict[str, int] = {}    # per platform: how many logged activities are dealt with
        self.missing: List[Dict[str, Any]] = []  # batches among those that did not make it
        self.stale: List[str] = []           # what the previous run added and still has to go
        self.search_stale = False            # that run kept no list, and Zep has not said yet what is there

    @classmethod
    def load(cls, directory: str) -> Optional["GraphWrites"]:
        try:
            with open(os.path.join(directory, cls.FILE), encoding="utf-8") as stored:
                data = json.load(stored)
            writes = cls(directory, data["graph_id"])
            for name in ("episodes", "handled", "missing", "stale"):
                setattr(writes, name, data[name])
            writes.search_stale = data.get("search_stale", False)
            return writes
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning("图谱写入进度读不出来: %s, error=%s", directory, error)
            return None

    def save(self) -> None:
        write_json_atomic(self.path, {name: getattr(self, name) for name in
                                      ("graph_id", "episodes", "handled", "missing", "stale", "search_stale")})


def count_missing(directory: str) -> int:
    """How many actions of a run are not in its graph. 0 when the run did not write to a graph."""
    writes = GraphWrites.load(directory)
    if writes is None:
        return 0
    unsent = sum(max(0, sum(1 for _ in logged_activities(directory, platform)) - writes.handled.get(platform, 0))
                 for platform in PLATFORMS)
    return unsent + sum(item["count"] for item in writes.missing)


@dataclass(frozen=True)
class GraphResult:
    missing: int = 0            # actions that are not in the graph
    reason: str = ""            # why
    unprocessed: bool = False   # Zep had not digested everything when we stopped waiting
    stale: bool = False         # the previous run is still in there

    def notice(self) -> str:
        lines = []
        if self.missing:
            because = f"（{self.reason}）" if self.reason else ""
            lines.append(f"有 {self.missing} 条动作没写进图谱{because}，报告可能缺少这部分内容，可以稍后补写。")
        if self.unprocessed:
            lines.append("推演结束时 Zep 还没处理完最后写入的动作，马上写报告可能看不到最后几轮的变化。")
        if self.stale:
            lines.append("上一次推演写进图谱的动作没有清干净，报告可能会引用到上一次的内容。")
        return "\n".join(lines)


def _refused_for_now(error: BaseException) -> bool:
    """Nothing was stored and waiting can help: a rate limit, or no connection in the first place."""
    return getattr(error, "status_code", None) == 429 or isinstance(
        error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError))


def _refused(error: BaseException) -> bool:
    """Zep certainly did not store the batch. After a timeout or a 5xx nobody can tell."""
    status = getattr(error, "status_code", None)
    return _refused_for_now(error) or (isinstance(status, int) and 400 <= status < 500 and status != 408)


def _explain(error: Optional[BaseException]) -> str:
    if error is None:
        return ""
    if getattr(error, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
        return "磁盘空间不够了"
    return zep_failure(error) or "Zep 没有确认收到"


class _OutOfTime(Exception):
    pass


class ZepGraphMemoryUpdater:
    """Writes the actions of one run into its graph while the run goes on.

    ``graph.add`` cannot be repeated blindly: Zep would extract the same facts twice. So what
    happened to a batch decides what comes next:

    * refused (rate limit, no connection): nothing was stored; wait and send it again;
    * accepted: remember its id;
    * no clear answer (timeout, 5xx): look for it among the latest episodes. If it is not
      there it stays on the list of missing batches until the user asks for another try.
    """

    BATCH_SIZE = 5          # actions per episode while keeping up with the run
    CATCH_UP_SIZE = 20      # and once that many are waiting
    MAX_EPISODE_CHARS = 9_500  # Zep recommends fewer than 10,000
    SEND_INTERVAL = 0.5
    REFUSED_WAITS = (10, 30, 60, 120, 300)
    LOOKUP_DELAY = 15       # before asking whether a batch arrived after all
    SEND_SECONDS = 300      # after the run: how long to keep trying to send the rest

    def __init__(self, simulation_id: str, graph_id: str, directory: str, *, resume: bool = False,
                 replaces: Optional["GraphWrites"] = None, clean_up: bool = False):
        """
        resume: carry on with what an earlier updater of the same run left undone.
        clean_up: the simulation ran before; take its old actions out of the graph first.
        replaces: the progress file of that earlier run, if it kept one.
        """
        self.simulation_id, self.graph_id, self.directory = simulation_id, graph_id, directory
        self.client = get_zep_client()
        self.writes = (GraphWrites.load(directory) if resume else None) or GraphWrites(directory, graph_id)
        self._resume = resume
        if clean_up:
            if replaces is None:
                self.writes.search_stale = True
            elif replaces.graph_id == graph_id:
                self.writes.stale = replaces.stale + replaces.episodes
                self.writes.search_stale = replaces.search_stale
        self._waiting: Dict[str, List[AgentActivity]] = {platform: [] for platform in PLATFORMS}
        self._changed = threading.Condition()
        self._open = False
        self._thread: Optional[threading.Thread] = None
        self._deadline: Optional[float] = None
        self._hurry = threading.Event()
        self._known: Dict[str, str] = {}     # text -> id of episodes found in the graph
        self._pending: deque[str] = deque()  # accepted, not yet digested by Zep
        self._last_error: Optional[BaseException] = None

    def start(self) -> None:
        self.writes.save()
        if self._resume:
            for platform, waiting in self._waiting.items():
                waiting.extend(itertools.islice(logged_activities(self.directory, platform),
                                                self.writes.handled.get(platform, 0), None))
        self._open = True
        self._thread = threading.Thread(target=self._work, args=(get_locale(),), daemon=True,
                                        name=f"graph-{self.simulation_id}")
        self._thread.start()

    def add(self, record: Dict[str, Any], platform: str) -> None:
        """Queue one line of the action log. Once stopped it is ignored and counted as missing."""
        activity = AgentActivity.from_record(record, platform)
        if activity is None:
            return
        with self._changed:
            if self._open:
                self._waiting[platform].append(activity)
                self._changed.notify()

    def hurry(self) -> None:
        """Stop waiting for Zep. What is not in the graph by now counts as missing."""
        self._hurry.set()
        with self._changed:
            self._changed.notify_all()

    def stop(self) -> GraphResult:
        """Send the rest, wait until Zep has digested it, and report what is missing. Never raises."""
        with self._changed:
            self._open = False
            self._deadline = time.monotonic() + self.SEND_SECONDS
            self._changed.notify_all()
        if self._thread is not None:
            self._thread.join(self.SEND_SECONDS + 4 * ZEP_HTTP_REQUEST_TIMEOUT_SECONDS)
        digested = self._await_digestion()
        missing = count_missing(self.directory)
        result = GraphResult(missing, _explain(self._last_error) if missing else "", not digested,
                             bool(self.writes.search_stale or self.writes.stale))
        logger.info("图谱写入结束: simulation_id=%s, 写入 %s 批, 缺 %s 条",
                    self.simulation_id, len(self.writes.episodes), missing)
        return result

    # ---- the worker thread ----------------------------------------------

    def _work(self, locale: str) -> None:
        set_locale(locale)
        try:
            self._remove_stale()
            if self._resume:
                self._resend_missing()
            while (batch := self._next_batch()) is not None:
                platform, activities = batch
                for item in self._pack(platform, activities):
                    self.writes.missing.append(item)
                    self.writes.handled[platform] = self.writes.handled.get(platform, 0) + item["count"]
                    self._deliver(item)
                self._hurry.wait(self.SEND_INTERVAL)
        except _OutOfTime:
            pass
        except Exception as error:  # a full disk, say: the run itself must go on
            self._last_error = error
            logger.exception("图谱写入中断: simulation_id=%s", self.simulation_id)

    def _next_batch(self):
        """(platform, activities), or None once the run is over and nothing is left."""
        with self._changed:
            while not self._out_of_time():
                for platform, waiting in self._waiting.items():
                    if len(waiting) >= self.BATCH_SIZE or (waiting and not self._open):
                        size = self.CATCH_UP_SIZE if len(waiting) >= self.CATCH_UP_SIZE else self.BATCH_SIZE
                        batch, self._waiting[platform] = waiting[:size], waiting[size:]
                        return platform, batch
                if not self._open:
                    return None
                self._changed.wait()
        raise _OutOfTime

    def _pack(self, platform: str, activities: List[AgentActivity]) -> List[Dict[str, Any]]:
        """Turn activities into episodes that stay below Zep's size limit."""
        groups: List[List[AgentActivity]] = []
        texts: List[str] = []
        for activity in activities:
            text = activity.to_episode_text()
            if len(text) > self.MAX_EPISODE_CHARS:
                marker = "... [truncated by MiroFish]"
                text = text[:self.MAX_EPISODE_CHARS - len(marker)] + marker
            if texts and len(texts[-1]) + 1 + len(text) <= self.MAX_EPISODE_CHARS:
                texts[-1] += "\n" + text
                groups[-1].append(activity)
            else:
                texts.append(text)
                groups.append([activity])
        return [{
            "text": text,
            "created_at": self._to_rfc3339(group[-1].timestamp),
            "count": len(group),
            "unsure": False,
            "metadata": {
                "source": "mirofish_simulation",
                "simulation_id": self.simulation_id,
                "platform": platform,
                "activity_count": len(group),
                "first_round": min(a.round_num for a in group),
                "last_round": max(a.round_num for a in group),
                "agent_ids": ",".join(str(value) for value in sorted({a.agent_id for a in group})),
                "action_types": ",".join(sorted({a.action_type for a in group if a.action_type})) or "unknown",
            },
        } for text, group in zip(texts, groups)]

    def _deliver(self, item: Dict[str, Any]) -> None:
        """Add one of the missing batches to the graph. It stays missing until its id is known."""
        episode_id = self._known.get(item["text"])
        if not episode_id:
            item["unsure"] = True  # saved before the request: the engine may not live to see the answer
            self.writes.save()
            try:
                episode = self._patiently(lambda: self.client.graph.add(
                    graph_id=self.graph_id, type="text", data=item["text"], created_at=item["created_at"],
                    source_description="MiroFish simulation activity batch", metadata=item["metadata"],
                ), _refused_for_now)
                episode_id = getattr(episode, "uuid_", None) or getattr(episode, "uuid", None)
            except _OutOfTime:
                item["unsure"] = False  # only refusals are repeated, so nothing was stored
                self.writes.save()
                raise
            except Exception as error:
                self._last_error = error
                logger.warning("写入图谱失败: simulation_id=%s, error=%r", self.simulation_id, error)
                item["unsure"] = not _refused(error)
            if not episode_id and item["unsure"]:
                self._hurry.wait(self.LOOKUP_DELAY)
                episode_id = (self._latest(20) or {}).get(item["text"])
        if episode_id:
            self.writes.missing.remove(item)
            self.writes.episodes.append(str(episode_id))
            self._pending.append(str(episode_id))
        self.writes.save()

    def _resend_missing(self) -> None:
        """Another try for what an earlier attempt left out, once it is clear what did arrive."""
        known = self._latest(len(self.writes.episodes) + 50)
        self._known = known or {}
        for item in list(self.writes.missing):
            if known is not None or not item["unsure"]:
                self._deliver(item)

    def _latest(self, count: int) -> Optional[Dict[str, str]]:
        """Text -> id of the latest episodes. None when Zep would not say."""
        episodes = self._list_episodes(count)
        return None if episodes is None else {episode.content: episode.uuid_ for episode in episodes}

    def _list_episodes(self, count: int) -> Optional[List[Any]]:
        try:
            page = self._patiently(
                lambda: self.client.graph.episode.get_by_graph_id(self.graph_id, lastn=count), is_retryable_zep_error)
            return page.episodes or []
        except Exception as error:
            logger.warning("查询图谱片段失败: graph_id=%s, error=%r", self.graph_id, error)
            return None

    def _remove_stale(self) -> None:
        """Take the previous run out of the graph, so a report does not mix the two."""
        if self.writes.search_stale and not self._resume:
            # That run comes from a version that kept no list. Its episodes still carry its name, and so do
            # those of this run. It is only safe to look for them before this run has written any.
            episodes = self._list_episodes(1000)
            self.writes.search_stale = episodes is None
            for episode in episodes or []:
                metadata = getattr(episode, "metadata", None) or {}
                if (metadata.get("source"), metadata.get("simulation_id")) == (
                        "mirofish_simulation", self.simulation_id) and episode.uuid_ not in self.writes.stale:
                    self.writes.stale.append(episode.uuid_)
        for episode_id in list(self.writes.stale):
            try:
                self._patiently(lambda: self.client.graph.episode.delete(uuid_=episode_id), is_retryable_zep_error)
            except _OutOfTime:
                raise
            except Exception as error:
                if getattr(error, "status_code", None) != 404:
                    logger.warning("清理上次的图谱片段失败: uuid=%s, error=%s", episode_id, error)
                    continue
            self.writes.stale.remove(episode_id)
            self.writes.save()

    # ---- patience -------------------------------------------------------

    def _out_of_time(self) -> bool:
        return self._hurry.is_set() or (self._deadline is not None and time.monotonic() >= self._deadline)

    def _patiently(self, operation: Callable[[], Any], worth_waiting: Callable[[BaseException], bool]) -> Any:
        """Repeat an operation for as long as waiting can help and there is time."""
        for wait in itertools.chain(self.REFUSED_WAITS, itertools.repeat(self.REFUSED_WAITS[-1])):
            if self._out_of_time():
                raise _OutOfTime
            try:
                return operation()
            except Exception as error:
                if not worth_waiting(error):
                    raise
                self._last_error = error
                self._hurry.wait(min(_retry_after_seconds(error) or wait, self.REFUSED_WAITS[-1]))

    def _await_digestion(self) -> bool:
        """Zep reads episodes in the background. A report that starts earlier misses the last rounds."""
        end = time.monotonic() + ZEP_INGESTION_WAIT_TIMEOUT_SECONDS
        try:
            while self._pending and not self._hurry.is_set():
                episode_id = self._pending[0]
                episode = call_zep_read_with_retry(
                    lambda: self.client.graph.episode.get(uuid_=episode_id),
                    operation_name=f"poll simulation episode {episode_id}")
                if getattr(episode, "processed", False):
                    self._pending.popleft()
                elif time.monotonic() >= end:
                    break
                else:
                    self._hurry.wait(5)
        except Exception as error:
            logger.warning("查询图谱处理进度失败: simulation_id=%s, error=%s", self.simulation_id, error)
        return not self._pending

    @staticmethod
    def _to_rfc3339(value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (parsed if parsed.tzinfo else parsed.astimezone()).isoformat()
        except (AttributeError, TypeError, ValueError):
            return datetime.now().astimezone().isoformat()


class ZepGraphMemoryManager:
    """The updaters at work. A graph with one is being written to: no report, no deletion."""

    _updaters: Dict[str, ZepGraphMemoryUpdater] = {}
    _lock = threading.Lock()

    @classmethod
    def create_updater(cls, simulation_id: str, graph_id: str, directory: str, **options) -> ZepGraphMemoryUpdater:
        updater = ZepGraphMemoryUpdater(simulation_id, graph_id, directory, **options)
        with cls._lock:
            if simulation_id in cls._updaters:
                raise RuntimeError(f"图谱正在写入: {simulation_id}")
            updater.start()
            cls._updaters[simulation_id] = updater
        return updater

    @classmethod
    def get_updater(cls, simulation_id: str) -> Optional[ZepGraphMemoryUpdater]:
        with cls._lock:
            return cls._updaters.get(simulation_id)

    @classmethod
    def get_simulation_ids_for_graph(cls, graph_id: str) -> List[str]:
        with cls._lock:
            return sorted(name for name, updater in cls._updaters.items() if updater.graph_id == graph_id)

    @classmethod
    def get_simulation_ids(cls) -> List[str]:
        with cls._lock:
            return sorted(cls._updaters)

    @classmethod
    def stop_updater(cls, simulation_id: str) -> GraphResult:
        """Finish writing and let go of the graph. This can take minutes; ``hurry()`` cuts it short."""
        updater = cls.get_updater(simulation_id)
        if updater is None:
            return GraphResult()
        try:
            return updater.stop()
        finally:
            with cls._lock:
                cls._updaters.pop(simulation_id, None)
