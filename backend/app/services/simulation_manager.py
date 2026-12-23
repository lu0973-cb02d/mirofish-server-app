"""
OASIS模拟管理器
管理Twitter和Reddit双平台并行模拟
使用预设脚本 + LLM智能生成配置参数
"""

import os
import json
import shutil
import uuid
from typing import Callable, Dict, Any, List, Optional
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from ..config import Config
from ..utils.atomic_io import write_json_atomic
from ..utils.errors import Explained
from ..utils.failures import explain_failure
from ..utils.logger import get_logger
from .zep_entity_reader import ZepEntityReader
from .oasis_profile_generator import FinishedProfiles, OasisProfileGenerator, OasisAgentProfile
from .simulation_config_generator import SimulationConfigGenerator
from ..utils.locale import get_locale, t

logger = get_logger('mirofish.simulation')

# The characters of each platform, in the form OASIS reads.
PROFILE_FILES = {"twitter": "twitter_profiles.csv", "reddit": "reddit_profiles.json"}


class SimulationStatus(str, Enum):
    """模拟状态"""
    CREATED = "created"
    PREPARING = "preparing"
    READY = "ready"
    RUNNING = "running"
    STOPPING = "stopping"
    PAUSED = "paused"
    STOPPED = "stopped"      # 模拟被手动停止
    COMPLETED = "completed"  # 模拟自然完成
    FAILED = "failed"


class PlatformType(str, Enum):
    """平台类型"""
    TWITTER = "twitter"
    REDDIT = "reddit"


@dataclass
class SimulationState:
    """模拟状态"""
    simulation_id: str
    project_id: str
    graph_id: str
    
    # 平台启用状态
    enable_twitter: bool = True
    enable_reddit: bool = True
    
    # 状态
    status: SimulationStatus = SimulationStatus.CREATED
    
    # 准备阶段数据
    entities_count: int = 0
    profiles_count: int = 0
    entity_types: List[str] = field(default_factory=list)
    
    # 配置生成信息
    profiles_generated: bool = False
    config_generated: bool = False
    config_reasoning: str = ""
    
    # 运行时数据
    current_round: int = 0
    twitter_status: str = "not_started"
    reddit_status: str = "not_started"
    
    # 时间戳
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat())
    
    # 错误信息
    error: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """完整状态字典（内部使用）"""
        return {
            "simulation_id": self.simulation_id,
            "project_id": self.project_id,
            "graph_id": self.graph_id,
            "enable_twitter": self.enable_twitter,
            "enable_reddit": self.enable_reddit,
            "status": self.status.value,
            "entities_count": self.entities_count,
            "profiles_count": self.profiles_count,
            "entity_types": self.entity_types,
            "profiles_generated": self.profiles_generated,
            "config_generated": self.config_generated,
            "config_reasoning": self.config_reasoning,
            "current_round": self.current_round,
            "twitter_status": self.twitter_status,
            "reddit_status": self.reddit_status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "error": self.error,
        }
    
    def get_default_platform(self) -> str:
        """根据启用状态返回默认平台"""
        if self.enable_twitter and self.enable_reddit:
            return "reddit"  # 两者都启用时保持原默认
        elif self.enable_twitter:
            return "twitter"
        else:
            return "reddit"

    def to_simple_dict(self) -> Dict[str, Any]:
        """简化状态字典（API返回使用）"""
        return {
            "simulation_id": self.simulation_id,
            "project_id": self.project_id,
            "graph_id": self.graph_id,
            "status": self.status.value,
            "entities_count": self.entities_count,
            "profiles_count": self.profiles_count,
            "entity_types": self.entity_types,
            "profiles_generated": self.profiles_generated,
            "config_generated": self.config_generated,
            "error": self.error,
        }


class SimulationManager:
    """
    模拟管理器
    
    核心功能：
    1. 从Zep图谱读取实体并过滤
    2. 用模型给每个实体写人设
    3. 用模型生成时间和事件配置
    """
    
    # 模拟数据存储目录
    SIMULATION_DATA_DIR = Config.OASIS_SIMULATION_DATA_DIR
    
    def __init__(self):
        # 确保目录存在
        os.makedirs(self.SIMULATION_DATA_DIR, exist_ok=True)
        
        # 内存中的模拟状态缓存
        self._simulations: Dict[str, SimulationState] = {}
    
    def _get_simulation_dir(self, simulation_id: str) -> str:
        """获取模拟数据目录"""
        sim_dir = os.path.join(self.SIMULATION_DATA_DIR, simulation_id)
        os.makedirs(sim_dir, exist_ok=True)
        return sim_dir
    
    def _save_simulation_state(self, state: SimulationState):
        """保存模拟状态到文件"""
        sim_dir = self._get_simulation_dir(state.simulation_id)
        state_file = os.path.join(sim_dir, "state.json")
        
        state.updated_at = datetime.now().isoformat()
        
        write_json_atomic(state_file, state.to_dict())
        
        self._simulations[state.simulation_id] = state
    
    def _load_simulation_state(self, simulation_id: str) -> Optional[SimulationState]:
        """从文件加载模拟状态"""
        if simulation_id in self._simulations:
            return self._simulations[simulation_id]
        
        # 不用 _get_simulation_dir：查一场不存在（或刚删掉）的推演不该留下空目录
        state_file = os.path.join(self.SIMULATION_DATA_DIR, simulation_id, "state.json")
        
        if not os.path.exists(state_file):
            return None
        
        with open(state_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        state = SimulationState(
            simulation_id=simulation_id,
            project_id=data.get("project_id", ""),
            graph_id=data.get("graph_id", ""),
            enable_twitter=data.get("enable_twitter", True),
            enable_reddit=data.get("enable_reddit", True),
            status=SimulationStatus(data.get("status", "created")),
            entities_count=data.get("entities_count", 0),
            profiles_count=data.get("profiles_count", 0),
            entity_types=data.get("entity_types", []),
            profiles_generated=data.get("profiles_generated", False),
            config_generated=data.get("config_generated", False),
            config_reasoning=data.get("config_reasoning", ""),
            current_round=data.get("current_round", 0),
            twitter_status=data.get("twitter_status", "not_started"),
            reddit_status=data.get("reddit_status", "not_started"),
            created_at=data.get("created_at", datetime.now().isoformat()),
            updated_at=data.get("updated_at", datetime.now().isoformat()),
            error=data.get("error"),
        )
        
        self._simulations[simulation_id] = state
        return state
    
    def create_simulation(
        self,
        project_id: str,
        graph_id: str,
        enable_twitter: bool = True,
        enable_reddit: bool = True,
    ) -> SimulationState:
        """
        创建新的模拟
        
        Args:
            project_id: 项目ID
            graph_id: Zep图谱ID
            enable_twitter: 是否启用Twitter模拟
            enable_reddit: 是否启用Reddit模拟
            
        Returns:
            SimulationState
        """
        simulation_id = f"sim_{uuid.uuid4().hex[:12]}"
        
        state = SimulationState(
            simulation_id=simulation_id,
            project_id=project_id,
            graph_id=graph_id,
            enable_twitter=enable_twitter,
            enable_reddit=enable_reddit,
            status=SimulationStatus.CREATED,
        )
        
        self._save_simulation_state(state)
        logger.info(f"创建模拟: {simulation_id}, project={project_id}, graph={graph_id}")
        
        return state
    
    def delete_simulation(self, simulation_id: str) -> None:
        """删除一场推演的全部文件，包括存档"""
        shutil.rmtree(os.path.join(self.SIMULATION_DATA_DIR, simulation_id))
        self._simulations.pop(simulation_id, None)

    def prepare_simulation(
        self,
        simulation_id: str,
        simulation_requirement: str,
        document_text: str,
        defined_entity_types: Optional[List[str]] = None,
        use_llm_for_profiles: bool = True,
        progress_callback: Optional[Callable[..., None]] = None,
        parallel_profile_count: int = 5,
        ontology: Optional[Dict[str, Any]] = None,
    ) -> SimulationState:
        """Write the characters and the configuration of a run, from the entities of the graph.

        What a failed attempt already paid for is kept, and the next one goes on from there. Only
        after a complete preparation does another one start over.

        ``progress_callback(stage, percent, message, current, total)``; the stages are ``reading``,
        ``generating_profiles`` and ``generating_config``.
        """
        state = self._load_simulation_state(simulation_id)
        if not state:
            raise ValueError(f"模拟不存在: {simulation_id}")

        report = progress_callback or (lambda *_: None)
        directory = self._get_simulation_dir(simulation_id)
        finished = FinishedProfiles(os.path.join(directory, "profiles_done.jsonl"), get_locale())
        if state.config_generated:
            finished.clear()
        state.status, state.error = SimulationStatus.PREPARING, None
        state.profiles_generated = state.config_generated = False
        state.config_reasoning = ""
        self._save_simulation_state(state)

        try:
            report("reading", 0, t('progress.connectingZepGraph'))
            filtered = ZepEntityReader().filter_defined_entities(
                graph_id=state.graph_id, defined_entity_types=defined_entity_types, enrich_with_edges=True)
            if not filtered.entities:
                raise Explained("没有找到符合条件的实体，请检查图谱是否正确构建")
            state.entities_count, state.entity_types = len(filtered.entities), sorted(filtered.entity_types)
            self._save_simulation_state(state)
            report("reading", 100, t('progress.readingComplete', count=state.entities_count))

            generator = OasisProfileGenerator(state.graph_id, simulation_requirement, ontology)
            platforms = [name for name in PROFILE_FILES if getattr(state, f"enable_{name}")]

            def save(profiles: List[OasisAgentProfile], *names: str) -> None:
                for name in names:
                    generator.save_profiles(profiles, os.path.join(directory, PROFILE_FILES[name]), name)

            report("generating_profiles", 0, t('progress.startGenerating'), 0, state.entities_count)
            profiles = generator.generate_profiles_from_entities(
                filtered.entities,
                use_llm=use_llm_for_profiles,
                parallel_count=parallel_profile_count,
                finished=finished,
                on_change=lambda ready: save(ready, platforms[-1]),  # the page shows them as they come in
                progress_callback=lambda done, total, message: report(
                    "generating_profiles", done * 100 // total, message, done, total),
            )
            save(profiles, *platforms)
            state.profiles_count, state.profiles_generated = len(profiles), True
            self._save_simulation_state(state)

            config = SimulationConfigGenerator().generate(
                simulation_id=simulation_id,
                project_id=state.project_id,
                graph_id=state.graph_id,
                requirement=simulation_requirement,
                document_text=document_text,
                entities=filtered.entities,
                profiles=profiles,
                progress_callback=lambda percent, message: report("generating_config", percent, message),
            )
            if generator.improvised:
                config["generation_reasoning"] = (
                    f"有 {len(generator.improvised)} 个角色的人设模型没能写出来，先用资料里的简介代替："
                    f"{'、'.join(generator.improvised[:10])} | {config['generation_reasoning']}")
            write_json_atomic(os.path.join(directory, "simulation_config.json"), config)
            state.config_reasoning, state.config_generated = config["generation_reasoning"], True
            state.status = SimulationStatus.READY
            self._save_simulation_state(state)
            logger.info(f"模拟准备完成: {simulation_id}, {state.profiles_count} 个角色")
            return state
        except Exception as error:
            state.status, state.error = SimulationStatus.FAILED, explain_failure(error)
            self._save_simulation_state(state)
            raise

    def get_simulation(self, simulation_id: str) -> Optional[SimulationState]:
        """获取模拟状态"""
        return self._load_simulation_state(simulation_id)
    
    def list_simulations(self, project_id: Optional[str] = None) -> List[SimulationState]:
        """列出所有模拟"""
        simulations = []
        
        if os.path.exists(self.SIMULATION_DATA_DIR):
            for sim_id in os.listdir(self.SIMULATION_DATA_DIR):
                # 跳过隐藏文件（如 .DS_Store）和非目录文件
                sim_path = os.path.join(self.SIMULATION_DATA_DIR, sim_id)
                if sim_id.startswith('.') or not os.path.isdir(sim_path):
                    continue
                
                try:
                    state = self._load_simulation_state(sim_id)
                except (OSError, ValueError) as error:
                    # 旧版本写到一半的状态文件不能让引擎启动不了
                    logger.warning(f"跳过读不出的推演: {sim_id}, {type(error).__name__}")
                    continue
                if state:
                    if project_id is None or state.project_id == project_id:
                        simulations.append(state)
        
        return simulations
    
    def get_profiles(self, simulation_id: str, platform: str = None) -> List[Dict[str, Any]]:
        """获取模拟的Agent Profile"""
        state = self._load_simulation_state(simulation_id)
        if not state:
            raise ValueError(f"模拟不存在: {simulation_id}")

        if platform is None:
            platform = state.get_default_platform()

        if platform not in {"twitter", "reddit"}:
            raise ValueError(f"不支持的平台: {platform}")

        sim_dir = self._get_simulation_dir(simulation_id)
        profile_path = os.path.join(
            sim_dir,
            "twitter_profiles.csv" if platform == "twitter" else "reddit_profiles.json",
        )
        
        if not os.path.exists(profile_path):
            return []

        if platform == "twitter":
            import csv

            with open(profile_path, 'r', encoding='utf-8', newline='') as f:
                return list(csv.DictReader(f))

        with open(profile_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    
    def get_simulation_config(self, simulation_id: str) -> Optional[Dict[str, Any]]:
        """获取模拟配置"""
        sim_dir = self._get_simulation_dir(simulation_id)
        config_path = os.path.join(sim_dir, "simulation_config.json")
        
        if not os.path.exists(config_path):
            return None
        
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    
    def get_run_instructions(self, simulation_id: str) -> Dict[str, str]:
        """获取运行说明"""
        sim_dir = self._get_simulation_dir(simulation_id)
        config_path = os.path.join(sim_dir, "simulation_config.json")
        scripts_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../scripts'))
        
        return {
            "simulation_dir": sim_dir,
            "scripts_dir": scripts_dir,
            "config_file": config_path,
            "commands": {
                platform: f"python {scripts_dir}/run_parallel_simulation.py --config {config_path}{option}"
                for platform, option in (("twitter", " --twitter-only"), ("reddit", " --reddit-only"), ("parallel", ""))
            },
            "instructions": "在后端的 Python 环境里运行上面的命令。加 --max-rounds N 限制轮数，加 --no-wait 跑完就退出。"
        }
