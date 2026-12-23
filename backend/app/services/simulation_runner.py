"""
OASIS模拟运行器
在后台运行模拟并记录每个Agent的动作，支持实时状态监控
"""

import copy
import os
import sys
import json
import time
import threading
import subprocess
import signal
import atexit
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field, fields
from datetime import datetime
from enum import Enum

from ..config import Config
from ..utils.atomic_io import write_json_atomic
from ..utils.logger import get_logger
from ..utils.locale import get_locale, set_locale
from ..utils.simulation_scripts import activity_schedule, failure_text
from .zep_graph_memory_updater import PLATFORMS, GraphWrites, ZepGraphMemoryManager, action_log, count_missing
from .simulation_ipc import SimulationIPCClient

logger = get_logger('mirofish.simulation_runner')

# 标记是否已注册清理函数
_cleanup_registered = False

# 平台检测
IS_WINDOWS = sys.platform == 'win32'

PLATFORM_LABELS = {"twitter": "信息流平台", "reddit": "社区论坛"}

# 服务重启打断推演时写给用户的话
INTERRUPTED = "推演在服务重启时中断，停在第 {round}/{total} 轮。已有的记录都保留着，可以直接写报告，也可以重新推演。"


class RunnerStatus(str, Enum):
    """运行器状态"""
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"


ACTIVE_STATUSES = frozenset({
    RunnerStatus.STARTING, RunnerStatus.RUNNING, RunnerStatus.PAUSED, RunnerStatus.STOPPING,
})


class SimulationStopPending(TimeoutError):
    """推演已经停下，图谱还在收尾。不是失败，过一会儿再查状态。"""


@dataclass
class AgentAction:
    """Agent动作记录"""
    round_num: int
    timestamp: str
    platform: str  # twitter / reddit
    agent_id: int
    agent_name: str
    action_type: str  # CREATE_POST, LIKE_POST, etc.
    action_args: Dict[str, Any] = field(default_factory=dict)
    result: Optional[str] = None
    success: bool = True
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "round_num": self.round_num,
            "timestamp": self.timestamp,
            "platform": self.platform,
            "agent_id": self.agent_id,
            "agent_name": self.agent_name,
            "action_type": self.action_type,
            "action_args": self.action_args,
            "result": self.result,
            "success": self.success,
        }


@dataclass
class RoundSummary:
    """每轮摘要"""
    round_num: int
    start_time: str
    end_time: Optional[str] = None
    simulated_hour: int = 0
    twitter_actions: int = 0
    reddit_actions: int = 0
    active_agents: List[int] = field(default_factory=list)
    actions: List[AgentAction] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "round_num": self.round_num,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "simulated_hour": self.simulated_hour,
            "twitter_actions": self.twitter_actions,
            "reddit_actions": self.reddit_actions,
            "active_agents": self.active_agents,
            "actions_count": len(self.actions),
            "actions": [a.to_dict() for a in self.actions],
        }


@dataclass
class SimulationRunState:
    """模拟运行状态（实时）"""
    simulation_id: str
    runner_status: RunnerStatus = RunnerStatus.IDLE

    # 这次推演跑哪些平台：parallel（两个都跑）/ twitter / reddit
    platform: str = "parallel"
    
    # 进度信息
    current_round: int = 0
    total_rounds: int = 0
    simulated_hours: int = 0
    total_simulation_hours: float = 0  # 按实际要跑的轮数算
    start_hour: int = 0  # 第 1 轮是几点。旧版本的推演都从 0 点开始
    
    # 各平台独立轮次和模拟时间（用于双平台并行显示）
    twitter_current_round: int = 0
    reddit_current_round: int = 0
    twitter_simulated_hours: int = 0
    reddit_simulated_hours: int = 0
    
    # 平台状态
    twitter_running: bool = False
    reddit_running: bool = False
    twitter_actions_count: int = 0
    reddit_actions_count: int = 0
    
    # 平台完成状态（通过检测 actions.jsonl 中的 simulation_end 事件）
    twitter_completed: bool = False
    reddit_completed: bool = False

    # 每个平台是怎么结束的：{"outcome": completed / stopped / failed, "reason": 一句话, "detail": 原文}
    outcomes: Dict[str, Dict[str, str]] = field(default_factory=dict)
    # 需要告诉用户、但不影响结果的事。同一个键只留最新一条
    notices: Dict[str, str] = field(default_factory=dict)
    # 每个平台到目前为止的 [模型请求次数, 没得到回应的次数]
    requests: Dict[str, List[int]] = field(default_factory=dict)
    
    # 每轮摘要
    rounds: List[RoundSummary] = field(default_factory=list)
    
    # 最近动作（用于前端实时展示）
    recent_actions: List[AgentAction] = field(default_factory=list)
    max_recent_actions: int = 50
    
    # 时间戳
    started_at: Optional[str] = None
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat())
    completed_at: Optional[str] = None
    
    # 为什么没跑完：error 是给用户看的一句话，error_detail 是原始报错
    error: Optional[str] = None
    error_detail: Optional[str] = None

    # 没能写进图谱的动作条数
    graph_missing_count: int = 0
    # 补写图谱时状态临时是 stopping，这里记着写完要回到的状态
    status_after_graph: Optional[str] = None
    # 开跑时的设置，重新推演时可以沿用：正常跑完后自动写报告；最多调用多少次模型
    auto_report: bool = False
    max_requests: Optional[int] = None
    
    # 进程ID（用于停止）
    process_pid: Optional[int] = None

    @property
    def platforms(self) -> Tuple[str, ...]:
        return PLATFORMS if self.platform == "parallel" else (self.platform,)
    
    def add_action(self, action: AgentAction):
        """添加动作到最近动作列表"""
        self.recent_actions.insert(0, action)
        if len(self.recent_actions) > self.max_recent_actions:
            self.recent_actions = self.recent_actions[:self.max_recent_actions]
        
        if action.platform == "twitter":
            self.twitter_actions_count += 1
        else:
            self.reddit_actions_count += 1
        
        self.updated_at = datetime.now().isoformat()
    
    def to_dict(self) -> Dict[str, Any]:
        requests = list(self.requests.values())  # 监视线程随时可能加进另一个平台
        return {
            "simulation_id": self.simulation_id,
            "runner_status": self.runner_status.value,
            "platform": self.platform,
            "current_round": self.current_round,
            "total_rounds": self.total_rounds,
            "simulated_hours": self.simulated_hours,
            "total_simulation_hours": self.total_simulation_hours,
            "start_hour": self.start_hour,
            "progress_percent": round(self.current_round / max(self.total_rounds, 1) * 100, 1),
            # 各平台独立轮次和时间
            "twitter_current_round": self.twitter_current_round,
            "reddit_current_round": self.reddit_current_round,
            "twitter_simulated_hours": self.twitter_simulated_hours,
            "reddit_simulated_hours": self.reddit_simulated_hours,
            "twitter_running": self.twitter_running,
            "reddit_running": self.reddit_running,
            "twitter_completed": self.twitter_completed,
            "reddit_completed": self.reddit_completed,
            "twitter_actions_count": self.twitter_actions_count,
            "reddit_actions_count": self.reddit_actions_count,
            "total_actions_count": self.twitter_actions_count + self.reddit_actions_count,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
            "error": self.error,
            "error_detail": self.error_detail,
            "notice": "\n".join(self.notices.values()),
            "graph_missing_count": self.graph_missing_count,
            "llm_requests": sum(count for count, _ in requests),
            "llm_failures": sum(count for _, count in requests),
            "auto_report": self.auto_report,
            "max_requests": self.max_requests,
            "process_pid": self.process_pid,
        }
    
    def to_detail_dict(self) -> Dict[str, Any]:
        """包含最近动作的详细信息"""
        result = self.to_dict()
        result["recent_actions"] = [a.to_dict() for a in self.recent_actions]
        result["rounds_count"] = len(self.rounds)
        return result

    # 只在 run_state.json 里保存，不给界面
    _PRIVATE = ("outcomes", "notices", "requests", "status_after_graph")

    def to_stored_dict(self) -> Dict[str, Any]:
        return {**self.to_detail_dict(), **{name: copy.copy(getattr(self, name)) for name in self._PRIVATE}}

    @classmethod
    def from_stored_dict(cls, simulation_id: str, data: Dict[str, Any]) -> "SimulationRunState":
        state = cls(simulation_id=simulation_id, runner_status=RunnerStatus(data.get("runner_status", "idle")))
        for item in fields(cls):
            if item.name in data and item.name not in ("simulation_id", "runner_status", "rounds", "recent_actions"):
                setattr(state, item.name, data[item.name])
        state.recent_actions = [AgentAction(**action) for action in data.get("recent_actions", [])]
        return state


class SimulationRunner:
    """
    模拟运行器

    一场推演的过程：start_simulation 启动子进程 → 监视线程跟着 actions.jsonl 更新状态、
    把动作交给图谱写入 → 平台都跑完后收尾（_finish_run）→ 子进程留着等采访，直到被关掉。
    收尾只由监视线程做；没有监视线程时（引擎重启后）由调用方做。
    """
    
    # 运行状态存储目录
    RUN_STATE_DIR = Config.OASIS_SIMULATION_DATA_DIR
    
    # 脚本目录
    SCRIPTS_DIR = os.path.join(
        os.path.dirname(__file__),
        '../../scripts'
    )
    SCRIPT = "run_parallel_simulation.py"

    # 每隔几秒读一次动作日志
    POLL_SECONDS = 2
    # 停止请求最多等这么久，图谱没收完尾就先返回
    STOP_WAIT_SECONDS = 20
    
    # 内存中的运行状态
    _run_states: Dict[str, SimulationRunState] = {}
    _processes: Dict[str, subprocess.Popen] = {}
    _log_files: Dict[str, Any] = {}
    # 正在跟踪推演的线程，和正在补写图谱的线程
    _monitor_threads: Dict[str, threading.Thread] = {}
    _graph_threads: Dict[str, threading.Thread] = {}
    # 被要求停下的推演：空串是用户点的停止，其他是要告诉用户的原因
    _stop_reasons: Dict[str, str] = {}

    # 保护「检查状态再改状态」，不在等待网络或进程时持有
    _claim_lock = threading.RLock()

    @classmethod
    def _directory(cls, simulation_id: str) -> str:
        return os.path.join(cls.RUN_STATE_DIR, simulation_id)

    # ============== 状态读写 ==============

    @classmethod
    def _sync_simulation_status(
        cls,
        simulation_id: str,
        runner_status: RunnerStatus,
        error: str | None = None,
    ) -> None:
        """Keep persisted simulation metadata aligned with run_state.json."""

        from .simulation_manager import SimulationManager, SimulationStatus

        status_map = {
            RunnerStatus.RUNNING: SimulationStatus.RUNNING,
            RunnerStatus.STOPPING: SimulationStatus.STOPPING,
            RunnerStatus.STOPPED: SimulationStatus.STOPPED,
            RunnerStatus.COMPLETED: SimulationStatus.COMPLETED,
            RunnerStatus.FAILED: SimulationStatus.FAILED,
        }
        status = status_map.get(runner_status)
        if status is None:
            return
        try:
            manager = SimulationManager()
            simulation = manager.get_simulation(simulation_id)
            if simulation is None:
                return
            simulation.status = status
            simulation.error = error
            manager._save_simulation_state(simulation)
        except Exception as sync_error:
            # state.json is a secondary projection. Never let a projection
            # failure skip the authoritative run-state finalization or Zep
            # ingestion drain.
            logger.error(
                "同步模拟状态失败: simulation_id=%s, status=%s, error=%s",
                simulation_id,
                runner_status.value,
                sync_error,
            )
    
    @classmethod
    def get_run_state(cls, simulation_id: str) -> Optional[SimulationRunState]:
        """获取运行状态"""
        with cls._claim_lock:
            state = cls._run_states.get(simulation_id)
            if state is None:
                state = cls._load_run_state(simulation_id)
                if state:
                    if state.runner_status in ACTIVE_STATUSES:
                        cls._recover_interrupted_run(state)
                    cls._run_states[simulation_id] = state
            return state

    @classmethod
    def _load_run_state(cls, simulation_id: str) -> Optional[SimulationRunState]:
        """从文件加载运行状态"""
        try:
            with open(os.path.join(cls._directory(simulation_id), "run_state.json"), encoding='utf-8') as f:
                return SimulationRunState.from_stored_dict(simulation_id, json.load(f))
        except FileNotFoundError:
            return None
        except Exception as e:
            logger.error(f"加载运行状态失败: {simulation_id}, error={e}")
            return None
    
    @classmethod
    def _save_run_state(cls, state: SimulationRunState):
        """保存运行状态到文件"""
        os.makedirs(cls._directory(state.simulation_id), exist_ok=True)
        with cls._claim_lock:
            write_json_atomic(os.path.join(cls._directory(state.simulation_id), "run_state.json"),
                              state.to_stored_dict())
            cls._run_states[state.simulation_id] = state

    @classmethod
    def _publish(cls, state: SimulationRunState, status: RunnerStatus) -> None:
        """改状态并落盘。磁盘写不进去时内存里的状态仍然有效，不能让收尾停在半路。"""
        with cls._claim_lock:
            state.runner_status = status
            try:
                cls._save_run_state(state)
            except OSError as error:
                logger.error(f"保存运行状态失败: {state.simulation_id}, error={error}")
            cls._sync_simulation_status(state.simulation_id, status, state.error)

    # ============== 启动 ==============

    @classmethod
    def start_simulation(
        cls,
        simulation_id: str,
        platform: str = "parallel",
        max_rounds: Optional[int] = None,
        enable_graph_memory_update: bool = False,
        graph_id: Optional[str] = None,
        max_requests: Optional[int] = None,
        auto_report: bool = False,
        graph_options: Optional[Dict[str, Any]] = None,
    ) -> SimulationRunState:
        """
        启动模拟
        
        Args:
            simulation_id: 模拟ID
            platform: 运行平台 (twitter/reddit/parallel)
            max_rounds: 最大模拟轮数（可选，用于截断过长的模拟）
            enable_graph_memory_update: 是否将Agent活动动态更新到Zep图谱
            graph_id: Zep图谱ID（启用图谱更新时必需）
            max_requests: 最多调用多少次模型，到了就正常结束
            auto_report: 正常跑完后自动开始写报告
            graph_options: 重新推演时交给图谱写入的参数，用来先清掉上一次写进去的内容
        """
        sim_dir = cls._directory(simulation_id)
        config_path = os.path.join(sim_dir, "simulation_config.json")
        if not os.path.exists(config_path):
            raise ValueError("推演环境还没准备好，请先准备环境。")
        if enable_graph_memory_update and not graph_id:
            raise ValueError("启用图谱记忆更新时必须提供 graph_id")
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        rounds = activity_schedule.total_rounds(config, max_rounds)
        hours = rounds * activity_schedule.minutes_per_round(config) / 60
        state = SimulationRunState(
            simulation_id=simulation_id,
            runner_status=RunnerStatus.STARTING,
            platform=platform,
            total_rounds=rounds,
            total_simulation_hours=int(hours) if hours == int(hours) else round(hours, 1),
            start_hour=activity_schedule.clock(config, 0)[1],
            started_at=datetime.now().isoformat(),
            auto_report=auto_report,
            max_requests=max_requests,
        )
        state.twitter_running = "twitter" in state.platforms
        state.reddit_running = "reddit" in state.platforms
        
        # 先占住这场推演，再做启动进程这些慢的事，同时来的第二个请求会被拒绝
        with cls._claim_lock:
            existing = cls.get_run_state(simulation_id)
            process = cls._processes.get(simulation_id)
            if (
                (existing and existing.runner_status in ACTIVE_STATUSES)
                or (process is not None and process.poll() is None)
                or simulation_id in cls._monitor_threads
                or ZepGraphMemoryManager.get_updater(simulation_id) is not None
            ):
                raise ValueError("这场推演正在进行或正在收尾，请等它结束。")
            cls._stop_reasons.pop(simulation_id, None)
            cls._save_run_state(state)

        try:
            if enable_graph_memory_update:
                ZepGraphMemoryManager.create_updater(simulation_id, graph_id, sim_dir, **(graph_options or {}))
            cls._launch(state, config_path, max_rounds, max_requests)
        except Exception as error:
            logger.error(f"启动模拟失败: {simulation_id}, error={error}")
            cls._abandon_start(state, error)
            raise
        logger.info(f"模拟启动成功: {simulation_id}, pid={state.process_pid}, platform={platform}")
        return state

    @classmethod
    def _launch(cls, state: SimulationRunState, config_path: str, max_rounds: Optional[int],
                max_requests: Optional[int]) -> None:
        simulation_id, sim_dir = state.simulation_id, cls._directory(state.simulation_id)
        script_path = os.path.join(cls.SCRIPTS_DIR, cls.SCRIPT)
        if not os.path.exists(script_path):
            raise ValueError(f"脚本不存在: {script_path}")
        cmd = [sys.executable, script_path, "--config", config_path]
        if state.platform != "parallel":
            cmd.append(f"--{state.platform}-only")
        if max_rounds:
            cmd.extend(["--max-rounds", str(max_rounds)])
        if max_requests:
            cmd.extend(["--max-calls", str(max_requests)])

        # 设置子进程环境变量，确保 Windows 上使用 UTF-8 编码
        # 这可以修复第三方库（如 OASIS）读取文件时未指定编码的问题
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'  # Python 3.7+ 支持，让所有 open() 默认使用 UTF-8
        env['PYTHONIOENCODING'] = 'utf-8'  # 确保 stdout/stderr 使用 UTF-8
        # OASIS 读取粉丝数时默认会在自己的安装目录里建 data/ 文件夹，
        # 服务器的安装目录只读，会让整个推演退出。改到本次推演的目录。
        # 不指向某个平台的库：两个平台同进程运行，否则会读到对方的数据。
        env['OASIS_DB_PATH'] = os.path.join(os.path.abspath(sim_dir), "oasis_default.db")

        # 输出写到文件而不是管道，避免缓冲区满了卡住推演进程
        cls._log_files[simulation_id] = open(os.path.join(sim_dir, "simulation.log"), 'w', encoding='utf-8')
        process = subprocess.Popen(
            cmd,
            cwd=sim_dir,
            stdout=cls._log_files[simulation_id],
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,  # 单独的进程组，停止时能连同它的子进程一起结束
        )
        monitor = threading.Thread(target=cls._monitor_simulation, args=(simulation_id, get_locale()),
                                   daemon=True, name=f"run-{simulation_id}")
        with cls._claim_lock:
            cls._processes[simulation_id] = process
            cls._monitor_threads[simulation_id] = monitor
            state.process_pid = process.pid
            cls._publish(state, RunnerStatus.RUNNING)
            monitor.start()

    @classmethod
    def _abandon_start(cls, state: SimulationRunState, error: Exception) -> None:
        """启动到一半失败：结束已经起来的部分，写明原因。"""
        simulation_id = state.simulation_id
        process = cls._processes.get(simulation_id)
        if process is not None and process.poll() is None:
            try:
                cls._terminate_process(process, simulation_id)
            except Exception as terminate_error:
                logger.error(f"子进程终止失败: {simulation_id}, error={terminate_error}")
        updater = ZepGraphMemoryManager.get_updater(simulation_id)
        if updater is not None:
            updater.hurry()
            ZepGraphMemoryManager.stop_updater(simulation_id)
        cls._release(simulation_id)
        state.twitter_running = state.reddit_running = False
        state.error = f"推演没能启动：{failure_text.explain(error)}"
        state.error_detail = str(error)
        state.completed_at = datetime.now().isoformat()
        cls._publish(state, RunnerStatus.FAILED)

    @classmethod
    def _release(cls, simulation_id: str) -> None:
        cls._processes.pop(simulation_id, None)
        cls._monitor_threads.pop(simulation_id, None)
        log_file = cls._log_files.pop(simulation_id, None)
        if log_file is not None:
            log_file.close()

    # ============== 跟踪 ==============
    
    @classmethod
    def _monitor_simulation(cls, simulation_id: str, locale: str = 'zh'):
        """跟着动作日志更新状态，直到推演进程退出"""
        set_locale(locale)
        process = cls._processes.get(simulation_id)
        state = cls.get_run_state(simulation_id)
        if not process or not state:
            return

        positions: Dict[str, int] = {}
        problem: Optional[Exception] = None
        try:
            while process.poll() is None:
                cls._follow_logs(state, positions)
                if state.runner_status == RunnerStatus.RUNNING:
                    if cls._ready_for_interviews(state):
                        cls._finish_run(state)
                    else:
                        cls._publish_progress(state)
                time.sleep(cls.POLL_SECONDS)
            cls._follow_logs(state, positions)  # 进程退出前写的最后几行
        except Exception as error:
            logger.exception(f"监控线程异常: {simulation_id}")
            problem = error
            if process.poll() is None:
                cls._terminate_process(process, simulation_id)
        try:
            # 补写图谱时也是 stopping，由补写线程自己收尾
            if state.runner_status in ACTIVE_STATUSES and not state.status_after_graph:
                cls._finish_run(state, exit_code=process.returncode, problem=problem)
        finally:
            cls._mark_env_closed(simulation_id)
            cls._release(simulation_id)

    @classmethod
    def _publish_progress(cls, state: SimulationRunState) -> None:
        try:
            cls._save_run_state(state)
        except OSError as error:  # 磁盘一时写不进去，不该让推演停下
            logger.warning(f"保存推演进度失败: {state.simulation_id}, error={error}")

    @classmethod
    def _follow_logs(cls, state: SimulationRunState, positions: Dict[str, int]) -> None:
        for platform in state.platforms:
            positions[platform] = cls._read_action_log(
                action_log(cls._directory(state.simulation_id), platform),
                positions.get(platform, 0), state, platform)
    
    @classmethod
    def _read_action_log(cls, log_path: str, position: int, state: SimulationRunState, platform: str) -> int:
        """处理日志里新增的完整行，返回读到的位置。写到一半的最后一行留给下次。"""
        try:
            with open(log_path, 'rb') as f:
                f.seek(position)
                chunk = f.read()
        except FileNotFoundError:
            return position
        except OSError as e:
            logger.warning(f"读取动作日志失败: {log_path}, error={e}")
            return position
        end = chunk.rfind(b"\n") + 1
        updater = ZepGraphMemoryManager.get_updater(state.simulation_id)
        for line in chunk[:end].splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if "event_type" in record:
                cls._apply_event(state, platform, record)
                continue
            action = AgentAction(
                round_num=record.get("round", 0),
                timestamp=record.get("timestamp", datetime.now().isoformat()),
                platform=platform,
                agent_id=record.get("agent_id", 0),
                agent_name=record.get("agent_name", ""),
                action_type=record.get("action_type", ""),
                action_args=record.get("action_args", {}),
                result=record.get("result"),
                success=record.get("success", True),
            )
            state.add_action(action)
            state.current_round = max(state.current_round, action.round_num or 0)
            if updater:
                updater.add(record, platform)
        return position + end

    @classmethod
    def _apply_event(cls, state: SimulationRunState, platform: str, event: Dict[str, Any]) -> None:
        kind = event["event_type"]
        if kind == "notice":
            key = f"{platform}.{event.get('key')}"
            state.notices.pop(key, None)
            if event.get("message"):
                state.notices[key] = event["message"]
            return
        if kind not in ("round_end", "simulation_end"):
            return
        if "llm_requests" in event:
            state.requests[platform] = [event["llm_requests"], event.get("llm_failures", 0)]
        if kind == "round_end":
            setattr(state, f"{platform}_current_round",
                    max(getattr(state, f"{platform}_current_round"), event.get("round", 0)))
            setattr(state, f"{platform}_simulated_hours", event.get("simulated_hours", 0))
            state.current_round = max(state.current_round, event.get("round", 0))
            state.simulated_hours = max(state.twitter_simulated_hours, state.reddit_simulated_hours)
            return
        setattr(state, f"{platform}_completed", True)
        setattr(state, f"{platform}_running", False)
        # 旧版本的脚本不写 outcome，它写了结束就是跑完了
        state.outcomes[platform] = {"outcome": event.get("outcome") or "completed",
                                    "reason": event.get("reason") or "", "detail": event.get("detail") or ""}
        if "outcome" in event:
            # 没跑完的那一轮也写了 round_end，以真正完成的轮数为准
            setattr(state, f"{platform}_current_round", event.get("total_rounds", 0))
            if all(name in state.outcomes for name in state.platforms):
                state.current_round = max(getattr(state, f"{name}_current_round") for name in state.platforms)
        logger.info(f"{PLATFORM_LABELS[platform]}已结束: {state.simulation_id}, {state.outcomes[platform]['outcome']}")

    @classmethod
    def _ready_for_interviews(cls, state: SimulationRunState) -> bool:
        """平台都结束了，采访也已经可用。结束事件比采访早一点点，差的这一会儿不能算完成。"""
        return (all(platform in state.outcomes for platform in state.platforms)
                and SimulationIPCClient(cls._directory(state.simulation_id)).check_env_alive())

    # ============== 收尾 ==============

    @classmethod
    def _finish_run(cls, state: SimulationRunState, *, exit_code: Optional[int] = 0,
                    problem: Optional[Exception] = None) -> None:
        """先把图谱写完，再公布结果。在这之前不能写报告，否则报告看不到最后的动作。"""
        simulation_id = state.simulation_id
        status, error, detail = cls._conclude(state, cls._stop_reasons.get(simulation_id), exit_code, problem)
        state.twitter_running = state.reddit_running = False
        if ZepGraphMemoryManager.get_updater(simulation_id) is not None:
            cls._publish(state, RunnerStatus.STOPPING)
            cls._close_graph(state)
        state.error, state.error_detail = error, detail
        state.completed_at = datetime.now().isoformat()
        cls._publish(state, status)
        cls._stop_reasons.pop(simulation_id, None)
        logger.info(f"推演结束: {simulation_id}, {status.value}" + (f", {error}" if error else ""))
        if status == RunnerStatus.COMPLETED and state.auto_report:
            cls._start_report(simulation_id)

    @classmethod
    def _conclude(cls, state: SimulationRunState, stopped_because: Optional[str], exit_code: Optional[int],
                  problem: Optional[Exception]) -> Tuple[RunnerStatus, Optional[str], Optional[str]]:
        """这场推演算什么结果：最终状态、给用户看的一句话、原始报错。

        stopped_because 是 None 表示没有人叫停，空串是用户点的停止，其他是叫停的原因。
        """
        outcomes = dict(state.outcomes)
        unknown = [platform for platform in state.platforms if platform not in outcomes]
        if unknown:
            # 没写结束事件：被叫停时可能来不及写，否则就是进程崩溃了
            how = ({"reason": "", "detail": ""} if stopped_because is not None
                   else cls._explain_crash(state.simulation_id, exit_code, problem))
            for platform in unknown:
                has_rounds = getattr(state, f"{platform}_current_round") > 0
                outcomes[platform] = {"outcome": "stopped" if has_rounds else "failed", **how}

        cut_short = {platform: outcome for platform, outcome in outcomes.items() if outcome["outcome"] != "completed"}
        finished_enough = len(cut_short) < len(outcomes) and stopped_because is None
        if not cut_short or finished_enough or stopped_because == "":
            # 有一个平台完整跑完就算完成。另一个平台自己出的问题作为提示，不当成整场的错误
            for platform, outcome in cut_short.items():
                if outcome["reason"]:
                    state.notices[f"{platform}.end"] = f"{PLATFORM_LABELS[platform]}没有跑完：{outcome['reason']}"
            return RunnerStatus.STOPPED if cut_short and not finished_enough else RunnerStatus.COMPLETED, None, None

        reason = next((outcome["reason"] for outcome in cut_short.values() if outcome["reason"]), stopped_because)
        detail = next((outcome["detail"] for outcome in cut_short.values() if outcome["detail"]), None)
        usable = any(outcome["outcome"] != "failed" for outcome in outcomes.values())
        if reason == INTERRUPTED:
            reason = (INTERRUPTED.format(round=state.current_round, total=state.total_rounds) if usable
                      else "推演刚开始就被服务重启打断，没有留下记录，请重新推演。")
        return RunnerStatus.STOPPED if usable else RunnerStatus.FAILED, reason, detail

    @classmethod
    def _explain_crash(cls, simulation_id: str, exit_code: Optional[int],
                       problem: Optional[Exception]) -> Dict[str, str]:
        if problem is not None:
            return {"reason": f"跟踪推演时出错，已经停下：{failure_text.explain(problem)}", "detail": repr(problem)}
        try:
            with open(os.path.join(cls._directory(simulation_id), "simulation.log"),
                      encoding='utf-8', errors='replace') as f:
                tail = f.read()[-4000:]
        except OSError:
            tail = ""
        return {"reason": failure_text.explain_exit(exit_code, tail).summary, "detail": tail[-2000:]}

    @classmethod
    def _close_graph(cls, state: SimulationRunState) -> None:
        result = ZepGraphMemoryManager.stop_updater(state.simulation_id)
        state.graph_missing_count = result.missing
        cls._set_graph_notice(state, result.notice())

    @staticmethod
    def _set_graph_notice(state: SimulationRunState, text: str) -> None:
        state.notices.pop("graph", None)
        if text:
            state.notices["graph"] = text

    @classmethod
    def _start_report(cls, simulation_id: str) -> None:
        """推演正常跑完后自动开始写报告。没能开始也不影响推演结果，手动的按钮还在。"""
        from .report_jobs import start_report

        def start(locale: str) -> None:
            set_locale(locale)
            try:
                start_report(simulation_id)
            except Exception as error:
                logger.error(f"自动写报告没能开始: {simulation_id}, error={error}")

        # 单独一个线程：start_report 要等图谱的锁，而重新推演会拿着那把锁等这个跟踪线程退出
        threading.Thread(target=start, args=(get_locale(),), daemon=True, name=f"auto-report-{simulation_id}").start()

    @classmethod
    def retry_graph(cls, simulation_id: str, graph_id: str) -> SimulationRunState:
        """补写没进图谱的动作。在后台进行，期间状态是 stopping，写完回到原来的状态。"""
        with cls._claim_lock:
            state = cls.get_run_state(simulation_id)
            if state is None or state.runner_status not in (RunnerStatus.COMPLETED, RunnerStatus.STOPPED):
                raise ValueError("推演结束以后才能补写图谱。")
            if not state.graph_missing_count:
                raise ValueError("这场推演的动作都已经在图谱里了。")
            writes = GraphWrites.load(cls._directory(simulation_id))
            if writes is None or writes.graph_id != graph_id:
                raise ValueError("图谱在推演之后重建过，不能再补写。请重新推演。")
            ZepGraphMemoryManager.create_updater(simulation_id, graph_id, cls._directory(simulation_id), resume=True)
            state.status_after_graph = state.runner_status.value
            cls._publish(state, RunnerStatus.STOPPING)
            thread = threading.Thread(target=cls._finish_graph_retry, args=(state, get_locale()),
                                      daemon=True, name=f"graph-retry-{simulation_id}")
            cls._graph_threads[simulation_id] = thread
            thread.start()
            return state

    @classmethod
    def _finish_graph_retry(cls, state: SimulationRunState, locale: str) -> None:
        set_locale(locale)
        try:
            cls._close_graph(state)
        except Exception:
            logger.exception(f"补写图谱失败: {state.simulation_id}")
        status, state.status_after_graph = RunnerStatus(state.status_after_graph), None
        cls._publish(state, status)
        cls._graph_threads.pop(state.simulation_id, None)

    # ============== 停止 ==============

    @classmethod
    def _terminate_process(cls, process: subprocess.Popen, simulation_id: str, timeout: int = 10):
        """
        跨平台终止进程及其子进程
        
        Args:
            process: 要终止的进程
            simulation_id: 模拟ID（用于日志）
            timeout: 等待进程退出的超时时间（秒）
        """
        if IS_WINDOWS:
            # Windows: 使用 taskkill 命令终止进程树
            # /F = 强制终止, /T = 终止进程树（包括子进程）
            logger.info(f"终止进程树 (Windows): simulation={simulation_id}, pid={process.pid}")
            try:
                # 先尝试优雅终止。没有窗口的进程通常会当场拒绝，那就不用等
                asked = subprocess.run(
                    ['taskkill', '/PID', str(process.pid), '/T'],
                    capture_output=True,
                    timeout=5
                )
                try:
                    process.wait(timeout=timeout if asked.returncode == 0 else 0)
                except subprocess.TimeoutExpired:
                    # 强制终止
                    logger.warning(f"进程未响应，强制终止: {simulation_id}")
                    subprocess.run(
                        ['taskkill', '/F', '/PID', str(process.pid), '/T'],
                        capture_output=True,
                        timeout=5
                    )
                    process.wait(timeout=5)
            except Exception as e:
                logger.warning(f"taskkill 失败，尝试 terminate: {e}")
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        else:
            # Unix: 使用进程组终止
            # 由于使用了 start_new_session=True，进程组 ID 等于主进程 PID
            pgid = os.getpgid(process.pid)
            logger.info(f"终止进程组 (Unix): simulation={simulation_id}, pgid={pgid}")
            
            # 先发送 SIGTERM 给整个进程组
            os.killpg(pgid, signal.SIGTERM)
            
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                # 如果超时后还没结束，强制发送 SIGKILL
                logger.warning(f"进程组未响应 SIGTERM，强制终止: {simulation_id}")
                os.killpg(pgid, signal.SIGKILL)
                process.wait(timeout=5)

    @classmethod
    def stop_simulation(cls, simulation_id: str, reason: str = "", wait: Optional[float] = None) -> SimulationRunState:
        """
        停止模拟。已经结束的推演只关掉它的采访环境，结果不变。

        图谱收尾可能要几分钟，等不到就抛 SimulationStopPending；再调用一次表示不想等了，
        没写进去的动作记为缺少，以后可以补写。

        Args:
            reason: 空串表示用户点的停止，其他文字会作为停下的原因显示给用户
        """
        with cls._claim_lock:
            state = cls.get_run_state(simulation_id)
            if not state:
                raise ValueError(f"模拟不存在: {simulation_id}")
            if state.runner_status == RunnerStatus.STARTING:
                raise ValueError("推演正在启动，过几秒再停止。")
            # 平台都跑完了、只剩图谱在收尾：叫停是说不想等图谱了，采访环境留着
            only_graph_left = state.runner_status == RunnerStatus.STOPPING and (
                bool(state.status_after_graph) or all(platform in state.outcomes for platform in state.platforms))
            if state.runner_status in ACTIVE_STATUSES:
                updater = ZepGraphMemoryManager.get_updater(simulation_id)
                if updater is not None and (reason or state.runner_status == RunnerStatus.STOPPING):
                    updater.hurry()
                if not only_graph_left:
                    cls._stop_reasons.setdefault(simulation_id, reason)
                    if state.runner_status != RunnerStatus.STOPPING:
                        cls._publish(state, RunnerStatus.STOPPING)

        process = cls._processes.get(simulation_id)
        if process is not None and process.poll() is None and (reason or not only_graph_left):
            try:
                cls._terminate_process(process, simulation_id)
            except ProcessLookupError:
                pass

        # 收尾由跟踪它的线程做：先读完日志的最后几行，再写完图谱。
        # 已经结束的也要等线程退出，否则它会把下一次推演的进程当成自己的来清理
        thread = cls._graph_threads.get(simulation_id) or cls._monitor_threads.get(simulation_id)
        if thread is None:
            if state.runner_status in ACTIVE_STATUSES:
                cls._finish_run(state)
        else:
            deadline = time.monotonic() + (cls.STOP_WAIT_SECONDS if wait is None else wait)
            # 采访环境留着时，跟踪它的线程不会退出，只等到结果出来
            while thread.is_alive() and time.monotonic() < deadline and (
                    state.runner_status in ACTIVE_STATUSES or not only_graph_left):
                thread.join(0.2)
            if state.runner_status in ACTIVE_STATUSES:
                raise SimulationStopPending("推演已经停下，正在整理图谱，过一会儿会显示结果。")
        logger.info(f"模拟已停止: {simulation_id}, {state.runner_status.value}")
        return state

    @classmethod
    def _read_actions_from_file(
        cls,
        file_path: str,
        default_platform: Optional[str] = None,
        platform_filter: Optional[str] = None,
        agent_id: Optional[int] = None,
        round_num: Optional[int] = None
    ) -> List[AgentAction]:
        """
        从单个动作文件中读取动作
        
        Args:
            file_path: 动作日志文件路径
            default_platform: 默认平台（当动作记录中没有 platform 字段时使用）
            platform_filter: 过滤平台
            agent_id: 过滤 Agent ID
            round_num: 过滤轮次
        """
        if not os.path.exists(file_path):
            return []
        
        actions = []
        
        # errors="replace"：进程被杀时最后一行可能断在一个汉字中间
        with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                
                try:
                    data = json.loads(line)
                    
                    # 跳过非动作记录（如 simulation_start, round_start, round_end 等事件）
                    if "event_type" in data:
                        continue
                    
                    # 跳过没有 agent_id 的记录（非 Agent 动作）
                    if "agent_id" not in data:
                        continue
                    
                    # 获取平台：优先使用记录中的 platform，否则使用默认平台
                    record_platform = data.get("platform") or default_platform or ""
                    
                    # 过滤
                    if platform_filter and record_platform != platform_filter:
                        continue
                    if agent_id is not None and data.get("agent_id") != agent_id:
                        continue
                    if round_num is not None and data.get("round") != round_num:
                        continue
                    
                    actions.append(AgentAction(
                        round_num=data.get("round", 0),
                        timestamp=data.get("timestamp", ""),
                        platform=record_platform,
                        agent_id=data.get("agent_id", 0),
                        agent_name=data.get("agent_name", ""),
                        action_type=data.get("action_type", ""),
                        action_args=data.get("action_args", {}),
                        result=data.get("result"),
                        success=data.get("success", True),
                    ))
                    
                except json.JSONDecodeError:
                    continue
        
        return actions
    
    @classmethod
    def get_all_actions(
        cls,
        simulation_id: str,
        platform: Optional[str] = None,
        agent_id: Optional[int] = None,
        round_num: Optional[int] = None
    ) -> List[AgentAction]:
        """
        获取所有平台的完整动作历史（无分页限制）
        
        Args:
            simulation_id: 模拟ID
            platform: 过滤平台（twitter/reddit）
            agent_id: 过滤Agent
            round_num: 过滤轮次
            
        Returns:
            完整的动作列表（按时间戳排序，新的在前）
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        actions = []
        
        # 读取 Twitter 动作文件（根据文件路径自动设置 platform 为 twitter）
        twitter_actions_log = os.path.join(sim_dir, "twitter", "actions.jsonl")
        if not platform or platform == "twitter":
            actions.extend(cls._read_actions_from_file(
                twitter_actions_log,
                default_platform="twitter",  # 自动填充 platform 字段
                platform_filter=platform,
                agent_id=agent_id, 
                round_num=round_num
            ))
        
        # 读取 Reddit 动作文件（根据文件路径自动设置 platform 为 reddit）
        reddit_actions_log = os.path.join(sim_dir, "reddit", "actions.jsonl")
        if not platform or platform == "reddit":
            actions.extend(cls._read_actions_from_file(
                reddit_actions_log,
                default_platform="reddit",  # 自动填充 platform 字段
                platform_filter=platform,
                agent_id=agent_id,
                round_num=round_num
            ))
        
        # 如果分平台文件不存在，尝试读取旧的单一文件格式
        if not actions:
            actions_log = os.path.join(sim_dir, "actions.jsonl")
            actions = cls._read_actions_from_file(
                actions_log,
                default_platform=None,  # 旧格式文件中应该有 platform 字段
                platform_filter=platform,
                agent_id=agent_id,
                round_num=round_num
            )
        
        # 按时间戳排序（新的在前）
        actions.sort(key=lambda x: x.timestamp, reverse=True)
        
        return actions
    
    @classmethod
    def get_actions(
        cls,
        simulation_id: str,
        limit: int = 100,
        offset: int = 0,
        platform: Optional[str] = None,
        agent_id: Optional[int] = None,
        round_num: Optional[int] = None
    ) -> List[AgentAction]:
        """
        获取动作历史（带分页）
        
        Args:
            simulation_id: 模拟ID
            limit: 返回数量限制
            offset: 偏移量
            platform: 过滤平台
            agent_id: 过滤Agent
            round_num: 过滤轮次
            
        Returns:
            动作列表
        """
        actions = cls.get_all_actions(
            simulation_id=simulation_id,
            platform=platform,
            agent_id=agent_id,
            round_num=round_num
        )
        
        # 分页
        return actions[offset:offset + limit]
    
    @classmethod
    def get_timeline(
        cls,
        simulation_id: str,
        start_round: int = 0,
        end_round: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """
        获取模拟时间线（按轮次汇总）
        
        Args:
            simulation_id: 模拟ID
            start_round: 起始轮次
            end_round: 结束轮次
            
        Returns:
            每轮的汇总信息
        """
        actions = cls.get_actions(simulation_id, limit=10000)
        
        # 按轮次分组
        rounds: Dict[int, Dict[str, Any]] = {}
        
        for action in actions:
            round_num = action.round_num
            
            if round_num < start_round:
                continue
            if end_round is not None and round_num > end_round:
                continue
            
            if round_num not in rounds:
                rounds[round_num] = {
                    "round_num": round_num,
                    "twitter_actions": 0,
                    "reddit_actions": 0,
                    "active_agents": set(),
                    "action_types": {},
                    "first_action_time": action.timestamp,
                    "last_action_time": action.timestamp,
                }
            
            r = rounds[round_num]
            
            if action.platform == "twitter":
                r["twitter_actions"] += 1
            else:
                r["reddit_actions"] += 1
            
            r["active_agents"].add(action.agent_id)
            r["action_types"][action.action_type] = r["action_types"].get(action.action_type, 0) + 1
            r["last_action_time"] = action.timestamp
        
        # 转换为列表
        result = []
        for round_num in sorted(rounds.keys()):
            r = rounds[round_num]
            result.append({
                "round_num": round_num,
                "twitter_actions": r["twitter_actions"],
                "reddit_actions": r["reddit_actions"],
                "total_actions": r["twitter_actions"] + r["reddit_actions"],
                "active_agents_count": len(r["active_agents"]),
                "active_agents": list(r["active_agents"]),
                "action_types": r["action_types"],
                "first_action_time": r["first_action_time"],
                "last_action_time": r["last_action_time"],
            })
        
        return result
    
    @classmethod
    def get_agent_stats(cls, simulation_id: str) -> List[Dict[str, Any]]:
        """
        获取每个Agent的统计信息
        
        Returns:
            Agent统计列表
        """
        actions = cls.get_actions(simulation_id, limit=10000)
        
        agent_stats: Dict[int, Dict[str, Any]] = {}
        
        for action in actions:
            agent_id = action.agent_id
            
            if agent_id not in agent_stats:
                agent_stats[agent_id] = {
                    "agent_id": agent_id,
                    "agent_name": action.agent_name,
                    "total_actions": 0,
                    "twitter_actions": 0,
                    "reddit_actions": 0,
                    "action_types": {},
                    "first_action_time": action.timestamp,
                    "last_action_time": action.timestamp,
                }
            
            stats = agent_stats[agent_id]
            stats["total_actions"] += 1
            
            if action.platform == "twitter":
                stats["twitter_actions"] += 1
            else:
                stats["reddit_actions"] += 1
            
            stats["action_types"][action.action_type] = stats["action_types"].get(action.action_type, 0) + 1
            stats["last_action_time"] = action.timestamp
        
        # 按总动作数排序
        result = sorted(agent_stats.values(), key=lambda x: x["total_actions"], reverse=True)
        
        return result

    # ============== 重新推演 ==============

    # 一次推演留下的文件。人设和推演参数不在内，重新推演时接着用
    _RUN_FILES = (
        "run_state.json", "simulation.log", "twitter", "reddit", "twitter_simulation.db", "reddit_simulation.db",
        "oasis_default.db", "env_status.json", "ipc_commands", "ipc_responses", GraphWrites.FILE,
        "stdout.log", "stderr.log",
    )

    @classmethod
    def archive_run(cls, simulation_id: str) -> Optional[str]:
        """把上一次推演的全部记录移到 archive/<时间>/，返回那个目录。没有记录时返回 None。"""
        sim_dir = cls._directory(simulation_id)
        if not any(os.path.exists(os.path.join(sim_dir, name)) for name in ("run_state.json", *PLATFORMS)):
            return None
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        archive = os.path.join(sim_dir, "archive", stamp)
        while os.path.exists(archive):
            archive += "x"
        os.makedirs(archive)
        moved = []
        try:
            for name in cls._RUN_FILES:
                source, target = os.path.join(sim_dir, name), os.path.join(archive, name)
                if os.path.exists(source):
                    os.replace(source, target)
                    moved.append((source, target))
        except OSError:
            # Windows 上文件可能还被占用。一半在存档里、一半在外面最难收拾，放回去
            for source, target in reversed(moved):
                os.replace(target, source)
            os.rmdir(archive)
            raise
        with cls._claim_lock:
            cls._run_states.pop(simulation_id, None)
        logger.info(f"上一次推演的记录已存档: {simulation_id} -> {archive}")
        return archive

    @classmethod
    def forget(cls, simulation_id: str) -> None:
        """推演要被删掉：关掉还开着的采访环境，不再记得它"""
        if cls.get_run_state(simulation_id) is not None:
            cls.stop_simulation(simulation_id)
        with cls._claim_lock:
            cls._run_states.pop(simulation_id, None)

    # ============== 引擎退出和重启 ==============
    
    # 防止重复清理的标志
    _cleanup_done = False
    
    @classmethod
    def cleanup_all_simulations(cls):
        """引擎退出前调用：结束推演进程，让每场推演停在用户看得懂的状态。"""
        if cls._cleanup_done:
            return
        cls._cleanup_done = True
        for simulation_id in sorted(set(cls._processes) | set(ZepGraphMemoryManager.get_simulation_ids())):
            try:
                cls.stop_simulation(simulation_id, reason=INTERRUPTED, wait=10)
            except Exception as error:
                # 下次启动时 recover_after_restart 会接着处理
                logger.error("清理模拟失败: simulation_id=%s, error=%s", simulation_id, error)
    
    @classmethod
    def recover_after_restart(cls) -> List[str]:
        """引擎启动时调用：收拾上一个引擎没来得及收尾的推演。返回处理过的推演。

        引擎崩溃时推演进程会留下来继续花钱，采访环境会继续占着内存，但都已经没有人能和它们说话。
        """
        fixed: List[str] = []
        try:
            names = sorted(os.listdir(cls.RUN_STATE_DIR))
        except OSError:
            return fixed
        for simulation_id in names:
            if simulation_id in cls._processes:
                continue
            state = cls._load_run_state(simulation_id)
            if state is None:
                continue
            touched = cls._terminate_orphan(simulation_id, state.process_pid)
            if state.runner_status in ACTIVE_STATUSES:
                cls.get_run_state(simulation_id)
                touched = True
            if cls._mark_env_closed(simulation_id) or touched:
                fixed.append(simulation_id)
        return fixed

    @classmethod
    def _recover_interrupted_run(cls, state: SimulationRunState) -> None:
        """磁盘上写着「进行中」，但启动它的引擎已经不在了：按日志重新得出结果。"""
        simulation_id, sim_dir = state.simulation_id, cls._directory(state.simulation_id)
        cls._terminate_orphan(simulation_id, state.process_pid)
        if any(os.path.exists(action_log(sim_dir, platform)) for platform in state.platforms):
            # 引擎没了以后推演进程可能又跑了一阵，存下来的数字是旧的
            state.twitter_actions_count = state.reddit_actions_count = 0
            state.recent_actions = []
            cls._follow_logs(state, {})
        state.twitter_running = state.reddit_running = False
        state.graph_missing_count = count_missing(sim_dir)
        cls._set_graph_notice(state, f"有 {state.graph_missing_count} 条动作没来得及写进图谱，报告可能缺少这部分内容，"
                                     "可以稍后补写。" if state.graph_missing_count else "")
        if state.status_after_graph:
            status, state.status_after_graph = RunnerStatus(state.status_after_graph), None
        else:
            status, state.error, state.error_detail = cls._conclude(state, INTERRUPTED, None, None)
            state.completed_at = datetime.now().isoformat()
        cls._publish(state, status)

    @classmethod
    def _terminate_orphan(cls, simulation_id: str, pid: Optional[int]) -> bool:
        """Stop a simulation process that outlived the engine which started it.

        Only a process whose command line names this simulation's own config
        file is touched, so a recycled PID is never harmed.
        """
        if not pid:
            return False
        try:
            import psutil
        except ImportError:
            return False
        config_path = os.path.normcase(os.path.abspath(
            os.path.join(cls._directory(simulation_id), "simulation_config.json")))
        try:
            process = psutil.Process(pid)
            if not any(os.path.normcase(os.path.abspath(arg)) == config_path
                       for arg in process.cmdline() if arg and not arg.startswith("-")):
                return False
            doomed = process.children(recursive=True) + [process]
            for item in doomed:
                try:
                    item.terminate()
                except psutil.NoSuchProcess:
                    pass
            _, alive = psutil.wait_procs(doomed, timeout=5)
            for item in alive:
                try:
                    item.kill()
                except psutil.NoSuchProcess:
                    pass
            logger.warning(f"已清理上次引擎遗留的推演进程: simulation={simulation_id}, pid={pid}")
            return True
        except (psutil.Error, OSError):
            return False

    @classmethod
    def _mark_env_closed(cls, simulation_id: str) -> bool:
        """把仍写着"在运行"的采访环境状态改为已关闭。返回是否改动了。"""
        path = os.path.join(cls.RUN_STATE_DIR, simulation_id, "env_status.json")
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict) or data.get("status") != "alive":
            return False
        data.update(status="stopped", twitter_available=False, reddit_available=False,
                    timestamp=datetime.now().isoformat())
        temp = path + ".tmp"
        try:
            with open(temp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(temp, path)
        except OSError as error:
            logger.warning("更新采访环境状态失败: simulation_id=%s, error=%s", simulation_id, error)
            return False
        return True

    @classmethod
    def register_cleanup(cls):
        """
        注册清理函数
        
        在 Flask 应用启动时调用，确保服务器关闭时清理所有模拟进程
        """
        global _cleanup_registered
        
        if _cleanup_registered:
            return
        
        # Flask debug 模式下，只在 reloader 子进程中注册清理（实际运行应用的进程）
        # WERKZEUG_RUN_MAIN=true 表示是 reloader 子进程
        # 如果不是 debug 模式，则没有这个环境变量，也需要注册
        is_reloader_process = os.environ.get('WERKZEUG_RUN_MAIN') == 'true'
        is_debug_mode = os.environ.get('FLASK_DEBUG') == '1' or os.environ.get('WERKZEUG_RUN_MAIN') is not None
        
        # 在 debug 模式下，只在 reloader 子进程中注册；非 debug 模式下始终注册
        if is_debug_mode and not is_reloader_process:
            _cleanup_registered = True  # 标记已注册，防止子进程再次尝试
            return
        
        # 保存原有的信号处理器
        original_sigint = signal.getsignal(signal.SIGINT)
        original_sigterm = signal.getsignal(signal.SIGTERM)
        # SIGHUP 只在 Unix 系统存在（macOS/Linux），Windows 没有
        original_sighup = None
        has_sighup = hasattr(signal, 'SIGHUP')
        if has_sighup:
            original_sighup = signal.getsignal(signal.SIGHUP)
        
        def cleanup_handler(signum=None, frame=None):
            """信号处理器：先清理模拟进程，再调用原处理器"""
            # 只有在有进程需要清理时才打印日志
            if cls._processes:
                logger.info(f"收到信号 {signum}，开始清理...")
            cls.cleanup_all_simulations()
            
            # 调用原有的信号处理器，让 Flask 正常退出
            if signum == signal.SIGINT and callable(original_sigint):
                original_sigint(signum, frame)
            elif signum == signal.SIGTERM and callable(original_sigterm):
                original_sigterm(signum, frame)
            elif has_sighup and signum == signal.SIGHUP:
                # SIGHUP: 终端关闭时发送
                if callable(original_sighup):
                    original_sighup(signum, frame)
                else:
                    # 默认行为：正常退出
                    sys.exit(0)
            else:
                # 如果原处理器不可调用（如 SIG_DFL），则使用默认行为
                raise KeyboardInterrupt
        
        # 注册 atexit 处理器（作为备用）
        atexit.register(cls.cleanup_all_simulations)
        
        # 注册信号处理器（仅在主线程中）
        try:
            # SIGTERM: kill 命令默认信号
            signal.signal(signal.SIGTERM, cleanup_handler)
            # SIGINT: Ctrl+C
            signal.signal(signal.SIGINT, cleanup_handler)
            # SIGHUP: 终端关闭（仅 Unix 系统）
            if has_sighup:
                signal.signal(signal.SIGHUP, cleanup_handler)
        except ValueError:
            # 不在主线程中，只能使用 atexit
            logger.warning("无法注册信号处理器（不在主线程），仅使用 atexit")
        
        _cleanup_registered = True
    
    @classmethod
    def get_running_simulations(cls) -> List[str]:
        """
        获取所有正在运行的模拟ID列表
        """
        running = []
        for sim_id, process in cls._processes.items():
            if process.poll() is None:
                running.append(sim_id)
        return running
    
    # ============== Interview 功能 ==============
    
    @classmethod
    def check_env_alive(cls, simulation_id: str) -> bool:
        """
        检查模拟环境是否存活（可以接收Interview命令）

        Args:
            simulation_id: 模拟ID

        Returns:
            True 表示环境存活，False 表示环境已关闭
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        if not os.path.exists(sim_dir):
            return False

        # env_status.json survives a crash, so it can claim "alive" for an
        # environment nobody owns any more. Interviews need the live process.
        process = cls._processes.get(simulation_id)
        if process is None or process.poll() is not None:
            return False

        ipc_client = SimulationIPCClient(sim_dir)
        return ipc_client.check_env_alive()

    @classmethod
    def get_env_status_detail(cls, simulation_id: str) -> Dict[str, Any]:
        """
        获取模拟环境的详细状态信息

        Args:
            simulation_id: 模拟ID

        Returns:
            状态详情字典，包含 status, twitter_available, reddit_available, timestamp
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        status_file = os.path.join(sim_dir, "env_status.json")
        
        default_status = {
            "status": "stopped",
            "twitter_available": False,
            "reddit_available": False,
            "idle_minutes": None,
            "timestamp": None
        }
        
        if not os.path.exists(status_file):
            return default_status
        
        try:
            with open(status_file, 'r', encoding='utf-8') as f:
                status = json.load(f)
            return {
                "status": status.get("status", "stopped"),
                "twitter_available": status.get("twitter_available", False),
                "reddit_available": status.get("reddit_available", False),
                "idle_minutes": status.get("idle_minutes"),
                "timestamp": status.get("timestamp")
            }
        except (json.JSONDecodeError, OSError):
            return default_status

    @classmethod
    def interview_agent(
        cls,
        simulation_id: str,
        agent_id: int,
        prompt: str,
        platform: str = None,
        timeout: float = 60.0
    ) -> Dict[str, Any]:
        """
        采访单个Agent

        Args:
            simulation_id: 模拟ID
            agent_id: Agent ID
            prompt: 采访问题
            platform: 指定平台（可选）
                - "twitter": 只采访Twitter平台
                - "reddit": 只采访Reddit平台
                - None: 双平台模拟时同时采访两个平台，返回整合结果
            timeout: 超时时间（秒）

        Returns:
            采访结果字典

        Raises:
            ValueError: 模拟不存在或环境未运行
            TimeoutError: 等待响应超时
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        if not os.path.exists(sim_dir):
            raise ValueError(f"模拟不存在: {simulation_id}")

        ipc_client = SimulationIPCClient(sim_dir)

        if not ipc_client.check_env_alive():
            raise ValueError(f"模拟环境未运行或已关闭，无法执行Interview: {simulation_id}")

        logger.info(f"发送Interview命令: simulation_id={simulation_id}, agent_id={agent_id}, platform={platform}")

        response = ipc_client.send_interview(
            agent_id=agent_id,
            prompt=prompt,
            platform=platform,
            timeout=timeout
        )

        if response.status.value == "completed":
            return {
                "success": True,
                "agent_id": agent_id,
                "prompt": prompt,
                "result": response.result,
                "timestamp": response.timestamp
            }
        else:
            return {
                "success": False,
                "agent_id": agent_id,
                "prompt": prompt,
                "error": response.error,
                "timestamp": response.timestamp
            }
    
    @classmethod
    def interview_agents_batch(
        cls,
        simulation_id: str,
        interviews: List[Dict[str, Any]],
        platform: str = None,
        timeout: float = 120.0
    ) -> Dict[str, Any]:
        """
        批量采访多个Agent

        Args:
            simulation_id: 模拟ID
            interviews: 采访列表，每个元素包含 {"agent_id": int, "prompt": str, "platform": str(可选)}
            platform: 默认平台（可选，会被每个采访项的platform覆盖）
                - "twitter": 默认只采访Twitter平台
                - "reddit": 默认只采访Reddit平台
                - None: 双平台模拟时每个Agent同时采访两个平台
            timeout: 超时时间（秒）

        Returns:
            批量采访结果字典

        Raises:
            ValueError: 模拟不存在或环境未运行
            TimeoutError: 等待响应超时
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        if not os.path.exists(sim_dir):
            raise ValueError(f"模拟不存在: {simulation_id}")

        ipc_client = SimulationIPCClient(sim_dir)

        if not ipc_client.check_env_alive():
            raise ValueError(f"模拟环境未运行或已关闭，无法执行Interview: {simulation_id}")

        logger.info(f"发送批量Interview命令: simulation_id={simulation_id}, count={len(interviews)}, platform={platform}")

        response = ipc_client.send_batch_interview(
            interviews=interviews,
            platform=platform,
            timeout=timeout
        )

        if response.status.value == "completed":
            return {
                "success": True,
                "interviews_count": len(interviews),
                "result": response.result,
                "timestamp": response.timestamp
            }
        else:
            return {
                "success": False,
                "interviews_count": len(interviews),
                "error": response.error,
                "result": response.result,  # 每个角色没答上来的原因
                "timestamp": response.timestamp
            }
    
    @classmethod
    def interview_all_agents(
        cls,
        simulation_id: str,
        prompt: str,
        platform: str = None,
        timeout: float = 180.0
    ) -> Dict[str, Any]:
        """
        采访所有Agent（全局采访）

        使用相同的问题采访模拟中的所有Agent

        Args:
            simulation_id: 模拟ID
            prompt: 采访问题（所有Agent使用相同问题）
            platform: 指定平台（可选）
                - "twitter": 只采访Twitter平台
                - "reddit": 只采访Reddit平台
                - None: 双平台模拟时每个Agent同时采访两个平台
            timeout: 超时时间（秒）

        Returns:
            全局采访结果字典
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        if not os.path.exists(sim_dir):
            raise ValueError(f"模拟不存在: {simulation_id}")

        # 从配置文件获取所有Agent信息
        config_path = os.path.join(sim_dir, "simulation_config.json")
        if not os.path.exists(config_path):
            raise ValueError(f"模拟配置不存在: {simulation_id}")

        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)

        agent_configs = config.get("agent_configs", [])
        if not agent_configs:
            raise ValueError(f"模拟配置中没有Agent: {simulation_id}")

        # 构建批量采访列表
        interviews = []
        for agent_config in agent_configs:
            agent_id = agent_config.get("agent_id")
            if agent_id is not None:
                interviews.append({
                    "agent_id": agent_id,
                    "prompt": prompt
                })

        logger.info(f"发送全局Interview命令: simulation_id={simulation_id}, agent_count={len(interviews)}, platform={platform}")

        return cls.interview_agents_batch(
            simulation_id=simulation_id,
            interviews=interviews,
            platform=platform,
            timeout=timeout
        )
    
    @classmethod
    def close_simulation_env(
        cls,
        simulation_id: str,
        timeout: float = 30.0
    ) -> Dict[str, Any]:
        """
        关闭模拟环境（而不是停止模拟进程）
        
        向模拟发送关闭环境命令，使其优雅退出等待命令模式
        
        Args:
            simulation_id: 模拟ID
            timeout: 超时时间（秒）
            
        Returns:
            操作结果字典
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        if not os.path.exists(sim_dir):
            raise ValueError(f"模拟不存在: {simulation_id}")
        
        ipc_client = SimulationIPCClient(sim_dir)
        
        if not ipc_client.check_env_alive():
            return {
                "success": True,
                "message": "环境已经关闭"
            }
        
        logger.info(f"发送关闭环境命令: simulation_id={simulation_id}")
        
        try:
            response = ipc_client.send_close_env(timeout=timeout)
            
            return {
                "success": response.status.value == "completed",
                "message": "环境关闭命令已发送",
                "result": response.result,
                "timestamp": response.timestamp
            }
        except TimeoutError:
            # 超时可能是因为环境正在关闭
            return {
                "success": True,
                "message": "环境关闭命令已发送（等待响应超时，环境可能正在关闭）"
            }
    
    @classmethod
    def _get_interview_history_from_db(
        cls,
        db_path: str,
        platform_name: str,
        agent_id: Optional[int] = None,
        limit: int = 100
    ) -> List[Dict[str, Any]]:
        """从单个数据库获取Interview历史"""
        import sqlite3
        
        if not os.path.exists(db_path):
            return []
        
        results = []
        
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            
            if agent_id is not None:
                cursor.execute("""
                    SELECT user_id, info, created_at
                    FROM trace
                    WHERE action = 'interview' AND user_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                """, (agent_id, limit))
            else:
                cursor.execute("""
                    SELECT user_id, info, created_at
                    FROM trace
                    WHERE action = 'interview'
                    ORDER BY created_at DESC
                    LIMIT ?
                """, (limit,))
            
            for user_id, info_json, created_at in cursor.fetchall():
                try:
                    info = json.loads(info_json) if info_json else {}
                except json.JSONDecodeError:
                    info = {"raw": info_json}
                
                results.append({
                    "agent_id": user_id,
                    "response": info.get("response", info),
                    "prompt": info.get("prompt", ""),
                    "timestamp": created_at,
                    "platform": platform_name
                })
            
            conn.close()
            
        except Exception as e:
            logger.error(f"读取Interview历史失败 ({platform_name}): {e}")
        
        return results

    @classmethod
    def get_interview_history(
        cls,
        simulation_id: str,
        platform: str = None,
        agent_id: Optional[int] = None,
        limit: int = 100
    ) -> List[Dict[str, Any]]:
        """
        获取Interview历史记录（从数据库读取）
        
        Args:
            simulation_id: 模拟ID
            platform: 平台类型（reddit/twitter/None）
                - "reddit": 只获取Reddit平台的历史
                - "twitter": 只获取Twitter平台的历史
                - None: 获取两个平台的所有历史
            agent_id: 指定Agent ID（可选，只获取该Agent的历史）
            limit: 每个平台返回数量限制
            
        Returns:
            Interview历史记录列表
        """
        sim_dir = os.path.join(cls.RUN_STATE_DIR, simulation_id)
        
        results = []
        
        # 确定要查询的平台
        if platform in ("reddit", "twitter"):
            platforms = [platform]
        else:
            # 不指定platform时，查询两个平台
            platforms = ["twitter", "reddit"]
        
        for p in platforms:
            db_path = os.path.join(sim_dir, f"{p}_simulation.db")
            platform_results = cls._get_interview_history_from_db(
                db_path=db_path,
                platform_name=p,
                agent_id=agent_id,
                limit=limit
            )
            results.extend(platform_results)
        
        # 按时间降序排序
        results.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        
        # 如果查询了多个平台，限制总数
        if len(platforms) > 1 and len(results) > limit:
            results = results[:limit]
        
        return results
