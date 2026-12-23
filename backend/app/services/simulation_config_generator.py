"""Writes ``simulation_config.json``: how long a run lasts, when people are online, what it opens with.

Two model calls, however many characters there are. How each character behaves was decided together
with its sheet and is only copied here.
"""

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from ..utils.llm_client import LLMClient, LLMResponseError, with_patience
from ..utils.logger import get_logger
from ..utils.locale import get_language_instruction, t
from ..utils.simulation_scripts import activity_schedule
from .oasis_profile_generator import OasisAgentProfile, _coerce_to_str, _coerce_to_str_list, _hours, _number
from .zep_entity_reader import EntityNode

logger = get_logger('mirofish.simulation_config')

# How much the model reads. Many entities must not crowd out the document.
_ENTITY_CONTEXT = 8000
_DOCUMENT_CONTEXT = 10000
_ENTITIES_PER_TYPE = 20
_SUMMARY_LENGTH = 300

_PEAK_HOURS = [19, 20, 21, 22]
_QUIET_HOURS = [0, 1, 2, 3, 4, 5]


class SimulationConfigGenerator:
    def __init__(self):
        self.llm = LLMClient(task='prep')

    def generate(
        self,
        *,
        simulation_id: str,
        project_id: str,
        graph_id: str,
        requirement: str,
        document_text: str,
        entities: List[EntityNode],
        profiles: List[OasisAgentProfile],
        progress_callback: Optional[Callable[[int, str], None]] = None,
    ) -> Dict[str, Any]:
        """``progress_callback(percent, message)``. Raises when the model service is down."""
        def report(percent: int, message: str) -> None:
            if progress_callback:
                progress_callback(percent, message)

        context = self._context(requirement, document_text, entities)
        report(10, t('progress.generatingTimeConfig'))
        time_config, time_note = self._time_config(context, len(profiles))
        report(50, t('progress.generatingEventConfig'))
        event_config, event_note = self._event_config(context, profiles)
        return {
            "simulation_id": simulation_id,
            "project_id": project_id,
            "graph_id": graph_id,
            "simulation_requirement": requirement,
            "time_config": time_config,
            "agent_configs": [{
                "agent_id": profile.user_id,
                "entity_uuid": profile.source_entity_uuid,
                "entity_name": profile.name,
                "entity_type": profile.source_entity_type,
                "activity_level": profile.activity_level,
                "active_hours": profile.active_hours,
                "stance": profile.stance,
                "sentiment_bias": profile.sentiment_bias,
            } for profile in profiles],
            "event_config": event_config,
            "llm_model": self.llm.model,
            "generated_at": datetime.now().isoformat(),
            "generation_reasoning": " | ".join((
                f"{t('progress.timeConfigLabel')}: {time_note}",
                f"{t('progress.eventConfigLabel')}: {event_note}",
                t('progress.postAssignResult', count=len(event_config["initial_posts"])),
            )),
        }

    def _ask(self, system: str, prompt: str) -> Dict[str, Any]:
        return with_patience(lambda: self.llm.chat_json(
            [{"role": "system", "content": f"{system}\n\n{get_language_instruction()}"},
             {"role": "user", "content": prompt}],
            temperature=0.7, max_tokens=None, max_attempts=3))

    @staticmethod
    def _context(requirement: str, document_text: str, entities: List[EntityNode]) -> str:
        by_type: Dict[str, List[EntityNode]] = {}
        for entity in entities:
            by_type.setdefault(entity.get_entity_type() or "Unknown", []).append(entity)
        lines = []
        for entity_type, members in by_type.items():
            lines.append(f"\n### {entity_type} ({len(members)}个)")
            lines += [f"- {member.name}: {member.summary[:_SUMMARY_LENGTH]}" for member in members[:_ENTITIES_PER_TYPE]]
            if len(members) > _ENTITIES_PER_TYPE:
                lines.append(f"  ... 还有 {len(members) - _ENTITIES_PER_TYPE} 个")
        listing = "\n".join(lines)[:_ENTITY_CONTEXT]
        return (f"## 模拟需求\n{requirement}\n\n## 实体信息 ({len(entities)}个)\n{listing}"
                f"\n\n## 原始文档内容\n{document_text[:_DOCUMENT_CONTEXT]}")

    # -- when -------------------------------------------------------------
    def _time_config(self, context: str, agents: int):
        prompt = f"""基于以下模拟需求，生成时间模拟配置。

{context}

## 任务
请生成时间配置JSON。

### 基本原则（仅供参考，需根据具体事件和参与群体灵活调整）：
- 请根据模拟场景推断目标用户群体所在时区和作息习惯，以下为东八区(UTC+8)的参考示例
- 凌晨0-5点几乎无人活动，晚间19-22点是高峰期
- 例如：学生群体高峰可能是21-23点；突发热点可能导致深夜也有讨论，off_peak_hours 可适当缩短

### 返回JSON格式（不要markdown）

示例：
{{
    "total_simulation_hours": 72,
    "minutes_per_round": 60,
    "start_hour": 8,
    "agents_per_hour_min": 5,
    "agents_per_hour_max": 50,
    "peak_hours": [19, 20, 21, 22],
    "off_peak_hours": [0, 1, 2, 3, 4, 5],
    "reasoning": "针对该事件的时间配置说明"
}}

字段说明：
- total_simulation_hours (int): 模拟总时长，24-168小时，突发事件短、持续话题长
- minutes_per_round (int): 每轮时长，30-120分钟，建议60分钟
- start_hour (int): 从当天几点开始模拟（0-23），选大家醒着的时间，不要选凌晨
- agents_per_hour_min (int): 平常时段每轮最少有多少个账号行动（取值范围: 1-{agents}）
- agents_per_hour_max (int): 平常时段每轮最多有多少个账号行动（取值范围: 1-{agents}）
- peak_hours (int数组): 高峰时段，这时行动的账号约为平常的1.5倍
- off_peak_hours (int数组): 低谷时段，这时几乎没有账号行动
- reasoning (string): 简要说明为什么这样配置"""
        try:
            answer = self._ask("你是社交媒体模拟专家。返回纯JSON格式，时间配置需符合模拟场景中目标用户群体的作息习惯。", prompt)
            note = _coerce_to_str(answer.get("reasoning")) or t('common.success')
        except Exception as error:
            # The usual daily rhythm is good enough to go on with.
            logger.warning(f"时间配置生成失败，使用默认配置: {error}")
            answer, note = {}, t('progress.timeConfigDefault')
        high = int(_number(answer.get("agents_per_hour_max"), max(5, agents // 5), 1, agents))
        low = int(_number(answer.get("agents_per_hour_min"), max(1, agents // 15), 1, high))
        return {
            "total_simulation_hours": int(_number(answer.get("total_simulation_hours"), 72, 1, 168)),
            "minutes_per_round": int(_number(answer.get("minutes_per_round"), 60, 15, 240)),
            "start_hour": int(_number(answer.get("start_hour"), activity_schedule.DEFAULT_START_HOUR, 0, 23)),
            "agents_per_hour_min": low,
            "agents_per_hour_max": high,
            "peak_hours": _hours(answer.get("peak_hours")) or _PEAK_HOURS,
            "peak_activity_multiplier": 1.5,
            "off_peak_hours": _hours(answer.get("off_peak_hours", _QUIET_HOURS)),
            "off_peak_activity_multiplier": 0.05,
        }, note

    # -- what -------------------------------------------------------------
    def _event_config(self, context: str, profiles: List[OasisAgentProfile]):
        examples: Dict[str, List[str]] = {}
        for profile in profiles:
            names = examples.setdefault(profile.source_entity_type or "Unknown", [])
            if len(names) < _ENTITIES_PER_TYPE:
                names.append(profile.name)
        accounts = "\n".join(f"- {entity_type}: {', '.join(names)}" for entity_type, names in examples.items())
        prompt = f"""基于以下模拟需求，生成事件配置。

{context}

## 可用账号（实体类型: 账号名称）
{accounts}

## 任务
请生成事件配置JSON：
- 提取热点话题关键词，它们会写进每个账号的设定，决定大家在谈什么
- 设计初始帖子，它们在模拟开始时发出，引出讨论；**每个帖子必须指定由哪个账号发布**

**重要**: poster_name 和 poster_type 必须从上面的"可用账号"中选择，内容要符合这个账号的身份。
例如：官方声明由学校的官方账号发布，新闻由媒体账号发布，学生观点由学生账号发布。

返回JSON格式（不要markdown）：
{{
    "hot_topics": ["关键词1", "关键词2", ...],
    "initial_posts": [
        {{"content": "帖子内容", "poster_name": "账号名称", "poster_type": "实体类型"}},
        ...
    ],
    "reasoning": "<简要说明>"
}}"""
        try:
            answer = self._ask("你是舆论分析专家。返回纯JSON格式。注意 poster_name 和 poster_type 必须与可用账号完全一致，不要翻译。",
                               prompt)
            note = _coerce_to_str(answer.get("reasoning")) or t('common.success')
        except LLMResponseError as error:
            # The model answers, just not in a usable form: a run can do without an opening.
            logger.warning(f"事件配置无法解析，不设初始帖子: {error}")
            answer, note = {}, t('progress.eventConfigDefault')
        posts = answer.get("initial_posts")
        return {
            "hot_topics": _coerce_to_str_list(answer.get("hot_topics")),
            "initial_posts": self._assign_posters(posts if isinstance(posts, list) else [], profiles),
        }, note

    @staticmethod
    def _assign_posters(posts: List[Any], profiles: List[OasisAgentProfile]) -> List[Dict[str, Any]]:
        by_name = {profile.name: profile for profile in profiles}
        by_type: Dict[str, List[OasisAgentProfile]] = {}
        for profile in profiles:
            by_type.setdefault((profile.source_entity_type or "").lower(), []).append(profile)
        assigned = []
        for post in posts:
            content = _coerce_to_str(post.get("content")).strip() if isinstance(post, dict) else ""
            if not content:
                continue
            peers = by_type.get(_coerce_to_str(post.get("poster_type")).strip().lower())
            poster = by_name.get(_coerce_to_str(post.get("poster_name")).strip())
            if poster is None and peers:
                poster = peers.pop(0)  # take turns, so one account does not open every discussion
                peers.append(poster)
            if poster is None:
                poster = max(profiles, key=lambda profile: profile.activity_level)
            assigned.append({"content": content, "poster_type": poster.source_entity_type,
                             "poster_agent_id": poster.user_id})
        return assigned
