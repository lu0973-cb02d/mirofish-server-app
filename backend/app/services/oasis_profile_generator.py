"""Writes the character sheet of every account that takes part in a simulation.

One model call per entity. The same call decides how the character behaves in the simulation (stance,
mood, how active, at what hours), so the sheet and the behaviour cannot contradict each other.
"""

import concurrent.futures
import csv
import io
import json
import math
import os
import random
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from ..config import Config
from ..utils.atomic_io import write_json_atomic, write_text_atomic
from ..utils.errors import Explained
from ..utils.failures import explain_failure
from ..utils.llm_client import LLMClient, with_patience
from ..utils.logger import get_logger
from ..utils.locale import get_language_instruction, get_locale, set_locale, t
from ..utils.ontology import entity_kind, entity_kinds
from ..utils.simulation_scripts import failure_text
from ..utils.zep import (
    call_zep_read_with_retry,
    get_zep_client,
    normalize_zep_search_query,
)
from .zep_entity_reader import EntityNode

logger = get_logger('mirofish.oasis_profile')

STANCES = ("supportive", "opposing", "neutral", "observer")
_STANCE_WORDS = {"支持": "supportive", "反对": "opposing", "中立": "neutral", "观察": "observer", "旁观": "observer"}
_GENDERS = {"男": "male", "女": "female", "male": "male", "female": "female"}
_WAKING_HOURS = {"person": [8, 9, 12, 13, 18, 19, 20, 21, 22, 23], "organization": list(range(9, 18))}
_MBTI_TYPES = ("INTJ", "INTP", "ENTJ", "ENTP", "INFJ", "INFP", "ENFJ", "ENFP",
               "ISTJ", "ISFJ", "ESTJ", "ESFJ", "ISTP", "ISFP", "ESTP", "ESFP")

# Failures of the model service itself. The next entity would run into them too.
_SERVICE_FAILURES = {"quota", "auth", "model", "sources", "busy", "timeout", "network", "server"}
# This many in a row, with nothing written in between, and the rest is not tried.
_GIVE_UP_AFTER = 3


def _coerce_to_str(value: Any) -> str:
    """Coerce a value to a plain string.

    Handles dict, list, and other non-string types that may be returned
    by LLM JSON parsing.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ('text', 'value', 'description', 'content', 'summary', 'name'):
            if key in value:
                candidate = _coerce_to_str(value[key])
                if candidate:
                    return candidate
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        str_items = [_coerce_to_str(item) for item in value]
        str_items = [item for item in str_items if item]
        return ', '.join(str_items)
    return str(value)


def _coerce_to_str_list(value: Any) -> List[str]:
    """Coerce a value to a list of strings.

    Handles nested structures that may be returned by LLM JSON parsing.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        result: List[str] = []
        for item in value:
            if isinstance(item, (list, tuple)):
                result.extend(_coerce_to_str_list(item))
            else:
                text = _coerce_to_str(item)
                if text:
                    result.append(text)
        return result
    text = _coerce_to_str(value)
    return [text] if text else []


def _number(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return min(high, max(low, number if math.isfinite(number) else default))


def _hours(value: Any) -> List[int]:
    items = value if isinstance(value, (list, tuple)) else []
    return sorted({int(item) for item in items if str(item).isdecimal() and int(item) <= 23})


@dataclass
class OasisAgentProfile:
    """OASIS Agent Profile数据结构"""
    # 通用字段
    user_id: int
    user_name: str
    name: str
    bio: str
    persona: str

    # 可选字段 - Reddit风格
    karma: int = 1000
    
    # 可选字段 - Twitter风格
    friend_count: int = 100
    follower_count: int = 150
    statuses_count: int = 500
    
    # 额外人设信息
    age: Optional[int] = None
    gender: Optional[str] = None
    mbti: Optional[str] = None
    country: Optional[str] = None
    profession: Optional[str] = None
    interested_topics: List[str] = field(default_factory=list)

    # How the character behaves in the simulation. Copied to its configuration, not to the platform files.
    stance: str = "neutral"
    sentiment_bias: float = 0.0
    activity_level: float = 0.5
    active_hours: List[int] = field(default_factory=list)
    
    # 来源实体信息
    source_entity_uuid: Optional[str] = None
    source_entity_type: Optional[str] = None
    
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d"))
    
    def __post_init__(self):
        """Normalize structured LLM fields once at the profile boundary."""
        self.bio = _coerce_to_str(self.bio) or self.name
        self.persona = _coerce_to_str(self.persona) or (
            f"{self.name} is a participant in social discussions."
        )
        self.country = _coerce_to_str(self.country) or None
        self.profession = _coerce_to_str(self.profession) or None
        self.gender = _coerce_to_str(self.gender) or None
        self.mbti = _coerce_to_str(self.mbti) or None
        self.interested_topics = _coerce_to_str_list(self.interested_topics)
        self.age = int(_number(self.age, 0, 0, 120)) or None
        stance = _coerce_to_str(self.stance).strip().lower()
        self.stance = stance if stance in STANCES else _STANCE_WORDS.get(stance, "neutral")
        self.sentiment_bias = _number(self.sentiment_bias, 0.0, -1.0, 1.0)
        self.activity_level = _number(self.activity_level, 0.5, 0.05, 1.0)
        self.active_hours = _hours(self.active_hours) or _WAKING_HOURS["person"]

    def to_reddit_format(self) -> Dict[str, Any]:
        """OASIS reads every field here for its Reddit agents, so none may be missing."""
        profile = {
            # Posts and actions are matched to their author by this number.
            "user_id": self.user_id,
            "username": self.user_name,
            "name": self.name,
            "bio": self.bio[:150],
            "persona": self.persona,
            "karma": self.karma or 1000,
            "created_at": self.created_at,
            "age": self.age or 30,
            "gender": _GENDERS.get((self.gender or "").strip().lower(), "other"),
            "mbti": self.mbti or "ISTJ",
            "country": self.country or "中国",
        }
        if self.profession:
            profile["profession"] = self.profession
        if self.interested_topics:
            profile["interested_topics"] = self.interested_topics
        return profile
    
    def to_twitter_format(self) -> Dict[str, Any]:
        """The columns OASIS reads for its Twitter agents.

        ``user_char`` goes into the agent's system prompt, ``description`` is what others see.
        """
        character = self.bio if self.persona == self.bio else f"{self.bio} {self.persona}"
        return {
            "user_id": self.user_id,
            "name": self.name,
            "username": self.user_name,
            "user_char": character.replace("\n", " ").replace("\r", " "),
            "description": self.bio.replace("\n", " ").replace("\r", " "),
        }
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OasisAgentProfile":
        known = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in known})


class FinishedProfiles:
    """The characters written so far, one JSON object per line: a retry does not pay for them again."""

    def __init__(self, path: str, locale: str):
        self.path, self.locale = path, locale
        self._lock = threading.Lock()

    def load(self) -> Dict[str, OasisAgentProfile]:
        """By entity. Lines in another language or cut off by a crash are left out."""
        found: Dict[str, OasisAgentProfile] = {}
        try:
            # A cut can fall inside a character. Only that line may be lost.
            with open(self.path, encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except FileNotFoundError:
            return found
        for line in lines:
            try:
                saved = json.loads(line)
                if saved["locale"] == self.locale:
                    profile = OasisAgentProfile.from_dict(saved["profile"])
                    found[profile.source_entity_uuid] = profile
            except (ValueError, KeyError, TypeError):
                continue
        return found

    def add(self, profile: OasisAgentProfile) -> None:
        line = json.dumps({"locale": self.locale, "profile": profile.to_dict()}, ensure_ascii=False)
        # The line break comes first, so what a crash cut off spoils only itself.
        with self._lock, open(self.path, "a", encoding="utf-8") as handle:
            handle.write("\n" + line)

    def clear(self) -> None:
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


_PERSON_SHEET = """实体是一个具体的人，以个人身份发言。

1. bio: 社交媒体简介，200字
2. age: 年龄数字（必须是整数）
3. gender: 性别，必须是英文: "male" 或 "female"
4. mbti: MBTI类型（如INTJ、ENFP等）
5. country: 国家（使用中文，如"中国"）
6. profession: 职业
7. interested_topics: 感兴趣话题数组
{behaviour}
12. persona: 详细人设描述（2000字的纯文本），要和上面各项一致，需包含:
   - 基本信息（年龄、职业、教育背景、所在地）
   - 人物背景（重要经历、与事件的关联、社会关系）
   - 性格特征（MBTI类型、核心性格、情绪表达方式）
   - 社交媒体行为（发帖频率、内容偏好、互动风格、语言特点）
   - 立场观点（对话题的态度、可能被激怒/感动的内容）
   - 独特特征（口头禅、特殊经历、个人爱好）
   - 个人记忆（人设的重要部分，要介绍这个个体与事件的关联，以及这个个体在事件中的已有动作与反应）"""

_ORGANIZATION_SHEET = """实体是机构/群体，以官方账号的身份发言。

1. bio: 官方账号简介，200字，专业得体
2. age: 固定填30（机构账号的虚拟年龄）
3. gender: 固定填"other"（机构账号使用other表示非个人）
4. mbti: MBTI类型，用于描述账号风格，如ISTJ代表严谨保守
5. country: 国家（使用中文，如"中国"）
6. profession: 机构职能描述
7. interested_topics: 关注领域数组
{behaviour}
12. persona: 详细账号设定描述（2000字的纯文本），要和上面各项一致，需包含:
   - 机构基本信息（正式名称、机构性质、成立背景、主要职能）
   - 账号定位（账号类型、目标受众、核心功能）
   - 发言风格（语言特点、常用表达、禁忌话题）
   - 发布内容特点（内容类型、发布频率、活跃时间段）
   - 立场态度（对核心话题的官方立场、面对争议的处理方式）
   - 特殊说明（代表的群体画像、运营习惯）
   - 机构记忆（机构人设的重要部分，要介绍这个机构与事件的关联，以及这个机构在事件中的已有动作与反应）"""

_BEHAVIOUR = """8. stance: 对推演问题里的事件或主张的态度，只能填 "supportive"（支持）、"opposing"（反对）、"neutral"（中立，会说看法）、"observer"（旁观，只看或转述）
9. sentiment_bias: 谈起这件事时的情绪，-1.0（很负面）到 1.0（很正面）
10. activity_level: 活跃程度，0.1 到 1.0。整天在线、什么都想说两句的 0.8-1.0；每天看几次、有话才说的 0.4-0.7；有正事才发声的 0.1-0.3
11. active_hours: 平时上线的钟点，0-23 的整数数组，以事件发生地的时间为准，符合这个账号的作息"""


class OasisProfileGenerator:
    """Turns the entities of a graph into the accounts OASIS runs."""

    def __init__(self, graph_id: Optional[str] = None, requirement: str = "",
                 ontology: Optional[Dict[str, Any]] = None):
        self.llm = LLMClient(task='prep')
        self.graph_id = graph_id
        self.requirement = requirement
        self._kinds = entity_kinds(ontology)
        self.zep_client = None
        if Config.ZEP_API_KEY:
            try:
                self.zep_client = get_zep_client()
            except Exception as e:
                logger.warning(f"Zep客户端初始化失败: {e}")
        self._lock = threading.Lock()
        self._failures_in_a_row = 0
        self._last_failure = ""
        self._outage = False
        # Entities whose sheet the model could not write, although it wrote others.
        self.improvised: List[str] = []

    def kind_of(self, entity: EntityNode) -> str:
        entity_type = entity.get_entity_type() or "Entity"
        return self._kinds.get(entity_type) or entity_kind(entity_type)

    def generate_profile_from_entity(self, entity: EntityNode, user_id: int, use_llm: bool = True) -> OasisAgentProfile:
        """Raises when the model does not deliver; without it the sheet holds what the material says."""
        entity_type, kind = entity.get_entity_type() or "Entity", self.kind_of(entity)
        written = self._write_sheet(entity, entity_type, kind) if use_llm else {}
        organization = kind == "organization"
        rng = random.Random(entity.uuid)
        return OasisAgentProfile(
            user_id=user_id,
            user_name=self._generate_username(entity.name),
            name=entity.name,
            bio=written.get("bio") or entity.summary[:200] or entity.name,
            persona=written.get("persona") or entity.summary or f"{entity.name}（{entity_type}）",
            karma=rng.randint(500, 5000),
            friend_count=rng.randint(50, 500),
            follower_count=rng.randint(100, 1000),
            statuses_count=rng.randint(100, 2000),
            age=30 if organization else written.get("age") or rng.randint(20, 60),
            gender="other" if organization else written.get("gender") or rng.choice(["male", "female"]),
            mbti=written.get("mbti") or ("ISTJ" if organization else rng.choice(_MBTI_TYPES)),
            country=written.get("country"),
            profession=written.get("profession") or entity_type,
            interested_topics=written.get("interested_topics", []),
            stance=written.get("stance", "neutral"),
            sentiment_bias=written.get("sentiment_bias", 0.0),
            activity_level=written.get("activity_level", 0.2 if organization else 0.6),
            active_hours=_hours(written.get("active_hours")) or _WAKING_HOURS[kind],
            source_entity_uuid=entity.uuid,
            source_entity_type=entity_type,
        )
    
    def _generate_username(self, name: str) -> str:
        """生成用户名"""
        # 移除特殊字符，转换为小写
        username = name.lower().replace(" ", "_")
        username = ''.join(c for c in username if c.isalnum() or c == '_')
        
        # 添加随机后缀避免重复
        suffix = random.randint(100, 999)
        return f"{username}_{suffix}"
    
    def _search_zep_for_entity(self, entity: EntityNode) -> Dict[str, Any]:
        """
        使用Zep图谱混合搜索功能获取实体相关的丰富信息
        
        Zep没有内置混合搜索接口，需要分别搜索edges和nodes然后合并结果。
        使用并行请求同时搜索，提高效率。
        
        Args:
            entity: 实体节点对象
            
        Returns:
            包含facts, node_summaries, context的字典
        """
        if not self.zep_client:
            return {"facts": [], "node_summaries": [], "context": ""}
        
        entity_name = entity.name
        
        results = {
            "facts": [],
            "node_summaries": [],
            "context": ""
        }
        
        # 必须有graph_id才能进行搜索
        if not self.graph_id:
            logger.debug("跳过Zep检索：未设置graph_id")
            return results
        
        comprehensive_query = normalize_zep_search_query(
            t('progress.zepSearchQuery', name=entity_name)
        )
        
        def search_edges():
            """搜索边（事实/关系）- 带重试机制"""
            return call_zep_read_with_retry(
                lambda: self.zep_client.graph.search(
                        query=comprehensive_query,
                        graph_id=self.graph_id,
                        limit=30,
                        scope="edges",
                        reranker="rrf"
                ),
                operation_name=f"profile edge search ({entity.uuid})",
            )
        
        def search_nodes():
            """搜索节点（实体摘要）- 带重试机制"""
            return call_zep_read_with_retry(
                lambda: self.zep_client.graph.search(
                        query=comprehensive_query,
                        graph_id=self.graph_id,
                        limit=20,
                        scope="nodes",
                        reranker="rrf"
                ),
                operation_name=f"profile node search ({entity.uuid})",
            )
        
        try:
            # 并行执行edges和nodes搜索
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                edge_future = executor.submit(search_edges)
                node_future = executor.submit(search_nodes)
                
                # 获取结果
                # Each request already has the configured HTTP timeout and
                # typed retry budget. A second hard-coded 30s future timeout
                # discarded late successes while the executor still waited.
                edge_result = edge_future.result()
                node_result = node_future.result()
            
            # 处理边搜索结果
            all_facts = set()
            if edge_result and hasattr(edge_result, 'edges') and edge_result.edges:
                for edge in edge_result.edges:
                    if hasattr(edge, 'fact') and edge.fact:
                        all_facts.add(edge.fact)
            results["facts"] = list(all_facts)
            
            # 处理节点搜索结果
            all_summaries = set()
            if node_result and hasattr(node_result, 'nodes') and node_result.nodes:
                for node in node_result.nodes:
                    if hasattr(node, 'summary') and node.summary:
                        all_summaries.add(node.summary)
                    if hasattr(node, 'name') and node.name and node.name != entity_name:
                        all_summaries.add(f"相关实体: {node.name}")
            results["node_summaries"] = list(all_summaries)
            
            # 构建综合上下文
            context_parts = []
            if results["facts"]:
                context_parts.append("事实信息:\n" + "\n".join(f"- {f}" for f in results["facts"][:20]))
            if results["node_summaries"]:
                context_parts.append("相关实体:\n" + "\n".join(f"- {s}" for s in results["node_summaries"][:10]))
            results["context"] = "\n\n".join(context_parts)
            
            logger.info(f"Zep混合检索完成: {entity_name}, 获取 {len(results['facts'])} 条事实, {len(results['node_summaries'])} 个相关节点")
            
        except Exception as e:
            # Extra material only. The entity comes with its own summary, facts and neighbours.
            logger.warning(f"Zep检索失败 ({entity_name}): {e}")
        
        return results
    
    def _build_entity_context(self, entity: EntityNode) -> str:
        """
        构建实体的完整上下文信息
        
        包括：
        1. 实体本身的边信息（事实）
        2. 关联节点的详细信息
        3. Zep混合检索到的丰富信息
        """
        context_parts = []
        
        # 1. 添加实体属性信息
        if entity.attributes:
            attrs = []
            for key, value in entity.attributes.items():
                if value and str(value).strip():
                    attrs.append(f"- {key}: {value}")
            if attrs:
                context_parts.append("### 实体属性\n" + "\n".join(attrs))
        
        # 2. 添加相关边信息（事实/关系）
        existing_facts = set()
        if entity.related_edges:
            relationships = []
            for edge in entity.related_edges:  # 不限制数量
                fact = edge.get("fact", "")
                edge_name = edge.get("edge_name", "")
                direction = edge.get("direction", "")
                
                if fact:
                    relationships.append(f"- {fact}")
                    existing_facts.add(fact)
                elif edge_name:
                    if direction == "outgoing":
                        relationships.append(f"- {entity.name} --[{edge_name}]--> (相关实体)")
                    else:
                        relationships.append(f"- (相关实体) --[{edge_name}]--> {entity.name}")
            
            if relationships:
                context_parts.append("### 相关事实和关系\n" + "\n".join(relationships))
        
        # 3. 添加关联节点的详细信息
        if entity.related_nodes:
            related_info = []
            for node in entity.related_nodes:  # 不限制数量
                node_name = node.get("name", "")
                node_labels = node.get("labels", [])
                node_summary = node.get("summary", "")
                
                # 过滤掉默认标签
                custom_labels = [l for l in node_labels if l not in ["Entity", "Node"]]
                label_str = f" ({', '.join(custom_labels)})" if custom_labels else ""
                
                if node_summary:
                    related_info.append(f"- **{node_name}**{label_str}: {node_summary}")
                else:
                    related_info.append(f"- **{node_name}**{label_str}")
            
            if related_info:
                context_parts.append("### 关联实体信息\n" + "\n".join(related_info))
        
        # 4. 使用Zep混合检索获取更丰富的信息
        zep_results = self._search_zep_for_entity(entity)
        
        if zep_results.get("facts"):
            # 去重：排除已存在的事实
            new_facts = [f for f in zep_results["facts"] if f not in existing_facts]
            if new_facts:
                context_parts.append("### Zep检索到的事实信息\n" + "\n".join(f"- {f}" for f in new_facts[:15]))
        
        if zep_results.get("node_summaries"):
            context_parts.append("### Zep检索到的相关节点\n" + "\n".join(f"- {s}" for s in zep_results["node_summaries"][:10]))
        
        return "\n\n".join(context_parts)
    
    def _write_sheet(self, entity: EntityNode, entity_type: str, kind: str) -> Dict[str, Any]:
        sheet = _ORGANIZATION_SHEET if kind == "organization" else _PERSON_SHEET
        attributes = json.dumps(entity.attributes, ensure_ascii=False) if entity.attributes else "无"
        context = self._build_entity_context(entity)[:3000] or "无额外上下文"
        prompt = f"""为实体生成详细的社交媒体账号设定,最大程度还原已有现实情况。

推演要研究的问题: {self.requirement or "未说明"}

实体名称: {entity.name}
实体类型: {entity_type}
实体摘要: {entity.summary}
实体属性: {attributes}

上下文信息:
{context}

请生成JSON，包含以下字段。{sheet.format(behaviour=_BEHAVIOUR)}

重要:
- 内容要与实体信息保持一致，资料里没有的不要写成确定的事实
- persona必须是一段连贯的文字描述，字符串里不要换行
- {get_language_instruction()} (gender 和 stance 的值必须用上面列出的英文)
"""
        system = ("你是社交媒体用户画像生成专家。生成详细、真实的人设用于舆论模拟,最大程度还原已有现实情况。"
                  f"必须返回有效的JSON格式，所有字符串值不能包含未转义的换行符。\n\n{get_language_instruction()}")
        return with_patience(lambda: self.llm.chat_json(
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            temperature=0.7, max_tokens=None, max_attempts=3, accept_cut_off_text=True))

    def generate_profiles_from_entities(
        self,
        entities: List[EntityNode],
        use_llm: bool = True,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        parallel_count: int = 5,
        finished: Optional[FinishedProfiles] = None,
        on_change: Optional[Callable[[List[OasisAgentProfile]], None]] = None,
    ) -> List[OasisAgentProfile]:
        """One profile per entity, in order. ``user_id`` is the position in the list.

        Entities found in ``finished`` are not written again. ``on_change`` gets everything there is so
        far each time a profile is added. Raises ``Explained`` when the model service is down.
        """
        total, locale = len(entities), get_locale()
        profiles: List[Optional[OasisAgentProfile]] = [None] * total
        saved = finished.load() if finished and use_llm else {}
        waiting = []
        for index, entity in enumerate(entities):
            if entity.uuid in saved:
                profiles[index] = saved[entity.uuid]
                profiles[index].user_id = index
            else:
                waiting.append((index, entity))
        if saved:
            logger.info(f"接着上次继续：{total - len(waiting)}/{total} 个角色的人设已经写好")

        def write(index: int, entity: EntityNode) -> Optional[OasisAgentProfile]:
            set_locale(locale)
            if self._outage:
                return None
            try:
                profile = self.generate_profile_from_entity(entity, index, use_llm)
            except Exception as error:
                return self._after_failure(entity, index, error)
            with self._lock:
                self._failures_in_a_row = 0
            if finished and use_llm:
                finished.add(profile)
            return profile

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, parallel_count)) as pool:
            jobs = {pool.submit(write, index, entity): (index, entity) for index, entity in waiting}
            for job in concurrent.futures.as_completed(jobs):
                index, entity = jobs[job]
                profiles[index] = job.result()
                if profiles[index] is None:
                    continue
                ready = [profile for profile in profiles if profile is not None]
                if on_change:
                    on_change(ready)
                if progress_callback:
                    progress_callback(len(ready), total,
                                      f"已完成 {len(ready)}/{total}: {entity.name}（{entity.get_entity_type()}）")

        written = total - len(self.improvised) - profiles.count(None)
        if self._outage or (use_llm and self.improvised and not written):
            raise Explained(self._outage_message(written, total))
        return profiles

    def _after_failure(self, entity: EntityNode, index: int, error: Exception) -> Optional[OasisAgentProfile]:
        """A sheet from the material alone, or None when the model service has stopped answering."""
        failure = failure_text.classify(error)
        logger.warning(f"生成实体 {entity.name} 的人设失败: {error}")
        with self._lock:
            self._failures_in_a_row += 1
            self._last_failure = explain_failure(error).rstrip("。.") + "。"
            if failure.kind in _SERVICE_FAILURES and self._failures_in_a_row >= _GIVE_UP_AFTER:
                self._outage = True
            if self._outage:
                return None
            self.improvised.append(entity.name)
        return self.generate_profile_from_entity(entity, index, use_llm=False)

    def _outage_message(self, written: int, total: int) -> str:
        kept = f"已写好的 {written} 个角色都保存着，重试时会接着写，不会重新收费。" if written else ""
        return (f"模型没能写完角色人设（{written}/{total}）：{self._last_failure}{kept}"
                "请在「模型预设」中测试连接，然后重试。")

    def save_profiles(self, profiles: List[OasisAgentProfile], file_path: str, platform: str = "reddit") -> None:
        """OASIS reads a CSV file for Twitter and a JSON file for Reddit."""
        if platform == "reddit":
            write_json_atomic(file_path, [profile.to_reddit_format() for profile in profiles])
            return
        table = io.StringIO()
        writer = csv.DictWriter(table, fieldnames=list(profiles[0].to_twitter_format()), lineterminator="\n")
        writer.writeheader()
        writer.writerows(profile.to_twitter_format() for profile in profiles)
        write_text_atomic(file_path, table.getvalue())
