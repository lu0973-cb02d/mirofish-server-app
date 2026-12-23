"""Writing the characters: what is asked, what is kept for a retry, and when to give up."""

import json
import threading

import httpx
import openai
import pytest

from app.config import Config
from app.services import oasis_profile_generator as module
from app.services.oasis_profile_generator import FinishedProfiles, OasisAgentProfile, OasisProfileGenerator
from app.services.zep_entity_reader import EntityNode
from app.utils.errors import Explained
from app.utils.llm_client import LLMResponseError

SHEET = {"bio": "关注校园政策。", "persona": "一名常在论坛发言的学生。", "age": 21, "gender": "女", "mbti": "INFP",
         "country": "中国", "profession": "学生", "interested_topics": ["选课"], "stance": "反对",
         "sentiment_bias": -0.6, "activity_level": 0.9, "active_hours": [22, 23, "7", 99]}


def entities(count, label="Student"):
    return [EntityNode(uuid=f"uuid-{index}", name=f"人物{index}", labels=["Entity", label], summary=f"简介{index}",
                       attributes={}) for index in range(count)]


def service_down(status=401):
    return openai.APIStatusError("no", body=None, response=httpx.Response(
        status, request=httpx.Request("POST", "https://model.invalid")))


@pytest.fixture
def writer(monkeypatch):
    """A generator whose model answers with ``answer(entity name)``. ``asked`` lists who it was asked about."""
    monkeypatch.setattr(Config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(Config, "ZEP_API_KEY", None)

    def make(answer=lambda _name: SHEET, ontology=None):
        generator = OasisProfileGenerator(requirement="推演这项改革", ontology=ontology)
        generator.asked, generator.prompts, lock = [], [], threading.Lock()

        def chat_json(messages, **options):
            assert options["accept_cut_off_text"] is True
            prompt = messages[-1]["content"]
            name = next(line for line in prompt.splitlines() if line.startswith("实体名称: "))[6:]
            with lock:
                generator.asked.append(name)
                generator.prompts.append(prompt)
            result = answer(name)
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(generator.llm, "chat_json", chat_json)
        return generator
    return make


@pytest.fixture
def finished(tmp_path):
    return FinishedProfiles(str(tmp_path / "profiles_done.jsonl"), "zh")


def test_one_call_writes_the_sheet_and_the_behaviour(writer):
    generator = writer()
    profile, = generator.generate_profiles_from_entities(entities(1))
    assert generator.asked == ["人物0"] and "推演这项改革" in generator.prompts[0]
    assert (profile.stance, profile.sentiment_bias, profile.activity_level) == ("opposing", -0.6, 0.9)
    assert profile.active_hours == [7, 22, 23]  # hours that do not exist are dropped
    assert profile.to_reddit_format()["gender"] == "female"


@pytest.mark.parametrize("value, expected", [
    ({"stance": "whatever", "sentiment_bias": "很糟", "activity_level": None, "active_hours": "全天"},
     ("neutral", 0.0, 0.5)),
    ({"stance": "Observer", "sentiment_bias": -9, "activity_level": 0}, ("observer", -1.0, 0.05)),
    ({"stance": "支持", "sentiment_bias": "0.4", "activity_level": 7}, ("supportive", 0.4, 1.0)),
])
def test_behaviour_a_model_got_wrong_stays_usable(value, expected):
    profile = OasisAgentProfile(user_id=0, user_name="a", name="甲", bio="", persona="", **value)
    assert (profile.stance, profile.sentiment_bias, profile.activity_level) == expected
    assert profile.active_hours and all(0 <= hour <= 23 for hour in profile.active_hours)


def test_the_ontology_decides_who_is_an_organization(writer):
    ontology = {"entity_types": [{"name": "Student", "kind": "organization"}]}
    generator = writer(ontology=ontology)
    profile, = generator.generate_profiles_from_entities(entities(1))
    assert "实体是机构/群体" in generator.prompts[0]
    assert (profile.age, profile.gender) == (30, "other")
    assert "实体是一个具体的人" in _prompt(writer())


def _prompt(generator):
    generator.generate_profiles_from_entities(entities(1))
    return generator.prompts[0]


def test_a_retry_only_writes_what_is_missing(writer, finished):
    seen = []
    # The first three are written, then the key stops working.
    broken = writer(lambda name: SHEET if name in ("人物0", "人物1", "人物2") else service_down())
    with pytest.raises(Explained, match="已写好的 3 个角色都保存着"):
        broken.generate_profiles_from_entities(entities(20), parallel_count=1, finished=finished,
                                               on_change=lambda ready: seen.append(len(ready)))
    assert len(broken.asked) == 3 + 3  # three failures in a row are enough
    assert seen[-1] >= 3

    again = writer()
    profiles = again.generate_profiles_from_entities(entities(20), parallel_count=4, finished=finished)
    assert sorted(again.asked) == sorted(f"人物{index}" for index in range(3, 20))
    assert [profile.name for profile in profiles] == [f"人物{index}" for index in range(20)]
    assert [profile.user_id for profile in profiles] == list(range(20))
    assert all(profile.persona == SHEET["persona"] for profile in profiles)
    assert again.improvised == []


def test_a_saved_character_moves_with_its_entity(writer, finished):
    writer().generate_profiles_from_entities(entities(3), finished=finished)
    reordered = list(reversed(entities(3)))
    generator = writer()
    profiles = generator.generate_profiles_from_entities(reordered, finished=finished)
    assert generator.asked == [] and [(profile.user_id, profile.name) for profile in profiles] == [
        (0, "人物2"), (1, "人物1"), (2, "人物0")]


def test_saved_characters_survive_a_crash_in_the_middle_of_a_line(writer, finished):
    writer().generate_profiles_from_entities(entities(3), parallel_count=1, finished=finished)
    path = finished.path
    text = open(path, encoding="utf-8").read()
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text[:-40])  # the last line was cut off
    generator = writer()
    generator.generate_profiles_from_entities(entities(3), finished=finished)
    assert generator.asked == ["人物2"]
    assert set(finished.load()) == {"uuid-0", "uuid-1", "uuid-2"}


def test_characters_in_another_language_are_written_again(finished):
    profile = OasisAgentProfile(user_id=0, user_name="a", name="甲", bio="b", persona="p", source_entity_uuid="uuid-0")
    finished.add(profile)
    assert set(finished.load()) == {"uuid-0"}
    assert FinishedProfiles(finished.path, "en").load() == {}
    finished.clear()
    finished.clear()  # nothing left to remove
    assert finished.load() == {}


def test_one_character_the_model_cannot_write_does_not_stop_the_others(writer, finished):
    generator = writer(lambda name: service_down(400) if name == "人物1" else SHEET)
    profiles = generator.generate_profiles_from_entities(entities(4), parallel_count=1, finished=finished)
    assert generator.improvised == ["人物1"]
    assert profiles[1].persona == "简介1"  # what the material says about it
    assert set(finished.load()) == {"uuid-0", "uuid-2", "uuid-3"}  # the retry asks for it again


def test_a_character_whose_answers_make_no_sense_is_no_outage(writer):
    generator = writer(lambda name: SHEET if name == "人物5" else LLMResponseError("invalid JSON"))
    profiles = generator.generate_profiles_from_entities(entities(6), parallel_count=1)
    assert len(generator.improvised) == 5 and len(profiles) == 6


def test_nothing_written_at_all_is_a_failure(writer):
    with pytest.raises(Explained, match="0/2.*没有按要求的格式回答"):
        writer(lambda _name: LLMResponseError("invalid JSON")).generate_profiles_from_entities(entities(2))


def test_an_outage_is_explained_and_ends_quickly(writer):
    generator = writer(lambda _name: service_down(401))
    with pytest.raises(Explained) as failure:
        generator.generate_profiles_from_entities(entities(50), parallel_count=5)
    assert "密钥" in str(failure.value) and "0/50" in str(failure.value)
    assert len(generator.asked) <= module._GIVE_UP_AFTER + 5  # those already under way


def test_without_a_model_the_sheet_holds_what_the_material_says(writer, finished):
    generator = writer()
    profile, = generator.generate_profiles_from_entities(entities(1), use_llm=False, finished=finished)
    assert generator.asked == [] and profile.persona == "简介0"
    assert finished.load() == {}  # nothing to save on a retry


def test_files_hold_what_oasis_reads(writer, tmp_path):
    generator = writer(lambda name: {**SHEET, "persona": "第一行\n第二行"})
    profiles = generator.generate_profiles_from_entities(entities(2))
    generator.save_profiles(profiles, str(tmp_path / "t.csv"), "twitter")
    generator.save_profiles(profiles, str(tmp_path / "r.json"), "reddit")
    rows = (tmp_path / "t.csv").read_text(encoding="utf-8").splitlines()
    assert rows[0] == "user_id,name,username,user_char,description" and len(rows) == 3
    saved = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert [item["user_id"] for item in saved] == [0, 1]
    assert {"username", "name", "bio", "persona", "karma", "created_at", "age", "gender", "mbti",
            "country"} <= set(saved[0])


def test_a_line_cut_off_inside_a_character_does_not_block_the_retry(finished):
    finished.add(OasisAgentProfile(user_id=0, user_name="a", name="甲", bio="b", persona="p", source_entity_uuid="uuid-0"))
    with open(finished.path, "ab") as handle:  # a full disk or a kill cuts between the bytes of one character
        handle.write('\n{"locale": "zh", "profile": {"name": "乙'.encode()[:-1])
    assert list(finished.load()) == ["uuid-0"]
