"""The configuration of a run: what the model may decide, and what happens when it decides nonsense."""

import json

import openai
import pytest

from app.config import Config
from app.services.oasis_profile_generator import OasisAgentProfile
from app.services.simulation_config_generator import SimulationConfigGenerator
from app.services.zep_entity_reader import EntityNode
from app.utils import llm_client
from app.utils.llm_client import LLMResponseError
from app.utils.simulation_scripts import activity_schedule

CAST = [("林岚", "Student", 0.6), ("陈同学", "Student", 0.5), ("教务处", "Office", 0.2), ("周教授", "Professor", 0.9)]


@pytest.fixture
def generate(monkeypatch):
    """``generate(time, events)`` with the answers of the two calls; an exception is raised instead."""
    monkeypatch.setattr(Config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm_client, "RETRY_WAITS", ())

    def generate(time=None, events=None, cast=CAST, document="资料"):
        generator, prompts = SimulationConfigGenerator(), []

        def chat_json(messages, **_options):
            prompts.append(messages[-1]["content"])
            answer = (events if "生成事件配置" in prompts[-1] else time) or {}
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(generator.llm, "chat_json", chat_json)
        profiles = [OasisAgentProfile(user_id=index, user_name=name, name=name, bio="", persona="", activity_level=level,
                                      source_entity_type=kind, source_entity_uuid=f"uuid-{index}", stance="opposing",
                                      sentiment_bias=-0.5, active_hours=[20, 21])
                    for index, (name, kind, level) in enumerate(cast)]
        entities = [EntityNode(uuid=f"uuid-{index}", name=name, labels=["Entity", kind], summary="简介", attributes={})
                    for index, (name, kind, _level) in enumerate(cast)]
        config = generator.generate(simulation_id="sim", project_id="proj", graph_id="graph", requirement="推演改革",
                                    document_text=document, entities=entities, profiles=profiles)
        config["prompts"] = prompts
        return config
    return generate


def test_two_calls_whatever_the_number_of_characters(generate):
    many = [(f"人物{index}", "Student", 0.5) for index in range(300)]
    config = generate(cast=many, document="长" * 50_000)
    assert len(config["prompts"]) == 2 and max(map(len, config["prompts"])) < 25_000
    assert "资料" not in config["prompts"][0] and "长" * 1000 in config["prompts"][0]  # the document is not crowded out
    assert len(config["agent_configs"]) == 300


def test_behaviour_is_copied_from_the_characters(generate):
    agent = generate()["agent_configs"][2]
    assert agent == {"agent_id": 2, "entity_uuid": "uuid-2", "entity_name": "教务处", "entity_type": "Office",
                     "activity_level": 0.2, "active_hours": [20, 21], "stance": "opposing", "sentiment_bias": -0.5}


@pytest.mark.parametrize("answer", [
    {"total_simulation_hours": 9999, "minutes_per_round": 0, "start_hour": 30, "agents_per_hour_min": 80,
     "agents_per_hour_max": 60, "peak_hours": [19, 25, "20"], "off_peak_hours": "凌晨"},
    {"total_simulation_hours": None, "agents_per_hour_max": -3, "peak_hours": None},
    {"total_simulation_hours": "三天", "minutes_per_round": "半小时"},
    LLMResponseError("invalid JSON"),
])
def test_times_that_make_no_sense_still_give_a_run(generate, answer):
    config = generate(time=answer)
    settings = config["time_config"]
    assert 1 <= settings["agents_per_hour_min"] <= settings["agents_per_hour_max"] <= len(CAST)
    assert 1 <= settings["total_simulation_hours"] <= 168 and 15 <= settings["minutes_per_round"] <= 240
    assert 0 <= settings["start_hour"] <= 23 and all(0 <= hour <= 23 for hour in settings["peak_hours"])
    assert activity_schedule.estimate_calls(config, platforms=2)["rounds"] >= 1


def test_sensible_times_are_used_as_they_are(generate):
    settings = generate(time={"total_simulation_hours": 48, "minutes_per_round": 30, "start_hour": 19,
                              "agents_per_hour_min": 1, "agents_per_hour_max": 3, "peak_hours": [21],
                              "off_peak_hours": [], "reasoning": "学生晚上活跃"})["time_config"]
    assert (settings["total_simulation_hours"], settings["minutes_per_round"], settings["start_hour"]) == (48, 30, 19)
    assert (settings["agents_per_hour_min"], settings["agents_per_hour_max"]) == (1, 3)
    assert settings["peak_hours"] == [21] and settings["off_peak_hours"] == []


def test_every_opening_post_gets_a_fitting_author(generate):
    config = generate(events={"hot_topics": ["改革", {"name": "选课"}], "initial_posts": [
        {"content": "公告", "poster_name": "教务处", "poster_type": "Student"},  # the name counts
        {"content": "一", "poster_type": "student"}, {"content": "二", "poster_type": "Student"},  # take turns
        {"content": "三", "poster_type": "Unknown"},  # nobody fits: the most active one
        {"content": "  "}, "不是对象", {"poster_name": "林岚"},
    ]})
    posts = config["event_config"]["initial_posts"]
    assert [(post["content"], post["poster_agent_id"]) for post in posts] == [("公告", 2), ("一", 0), ("二", 1), ("三", 3)]
    assert config["event_config"]["hot_topics"] == ["改革", "选课"]


def test_a_run_can_do_without_an_opening(generate):
    config = generate(events=LLMResponseError("invalid JSON"))
    assert config["event_config"] == {"hot_topics": [], "initial_posts": []}
    assert json.dumps(config, ensure_ascii=False)


def test_a_model_that_is_down_stops_the_preparation(generate):
    with pytest.raises(openai.APIConnectionError):
        generate(events=openai.APIConnectionError(request=None))
