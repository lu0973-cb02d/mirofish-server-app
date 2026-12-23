"""What the configuration adds to a character's instructions."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from briefing import MAX_TOPICS, brief  # noqa: E402

OASIS = """
# OBJECTIVE
You're a Twitter user.

# SELF-DESCRIPTION
Your have profile: 一名学生.

# RESPONSE METHOD
Please perform actions by tool calling.
        """


def test_the_side_the_mood_and_the_topics_come_before_the_way_to_answer():
    text = brief(OASIS, {"stance": "opposing", "sentiment_bias": -0.7}, ["选课", " 考核 ", ""])
    before, after = text.split("# THE DISCUSSION\n")
    added, rest = after.split("\n\n# RESPONSE METHOD")
    assert added.splitlines() == [
        "People are talking about: 选课, 考核.",
        "In this matter you are against it, and you argue against it.",
        "Your feelings about it are strongly negative."]
    assert before.strip() + "\n\n# RESPONSE METHOD" + rest == OASIS.strip() + "\n        "  # the rest is unchanged


@pytest.mark.parametrize("agent", [{}, {"stance": None, "sentiment_bias": None}, {"stance": "支持"},
                                   {"sentiment_bias": 0.1}, {"sentiment_bias": "很糟"}])
def test_nothing_is_added_without_something_to_say(agent):
    assert brief(OASIS, agent, []) == OASIS


@pytest.mark.parametrize("mood, words", [(0.6, "strongly positive"), (0.2, "somewhat positive"),
                                         (-0.3, "somewhat negative")])
def test_the_mood_is_put_into_words(mood, words):
    assert f"Your feelings about it are {words}." in brief(OASIS, {"sentiment_bias": mood}, [])


def test_the_topics_do_not_take_over():
    text = brief(OASIS, {}, [f"话题{index}" + "长" * 500 for index in range(50)])
    assert f"话题{MAX_TOPICS - 1}" in text and f"话题{MAX_TOPICS}" not in text and len(text) < 1200


def test_instructions_in_another_form_are_only_added_to():
    assert brief("你是一名用户。", {"stance": "observer"}, []).startswith("你是一名用户。\n\n# THE DISCUSSION\nYou mostly")
