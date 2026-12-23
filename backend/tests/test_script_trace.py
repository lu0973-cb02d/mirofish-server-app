"""From the OASIS database to the action log, and from the log to the engine."""

import importlib.util
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app.services.simulation_runner import SimulationRunner, SimulationRunState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from action_logger import PlatformActionLogger  # noqa: E402
from trace_reader import read_new_actions  # noqa: E402

SCHEMA = Path(importlib.util.find_spec("oasis").origin).parent / "social_platform" / "schema"
NAMES = {0: "林岚", 1: "周舟"}  # agent 2 is only known to the database


@pytest.fixture
def db(tmp_path):
    """OASIS 0.2.5 tables: post 1 by agent 0, its repost by 1, a quote of it by 2, a comment by 1."""
    path = str(tmp_path / "platform.db")
    with closing(sqlite3.connect(path)) as database, database:
        for table in ("user", "post", "comment", "follow", "trace"):
            database.executescript((SCHEMA / f"{table}.sql").read_text(encoding="utf-8"))
        database.executemany("INSERT INTO user (user_id, agent_id, user_name, name) VALUES (?, ?, ?, ?)",
                             [(0, 0, "u0", "Zero"), (1, 1, "u1", "One"), (2, 2, "u2", "王五")])
        database.executemany(
            "INSERT INTO post (post_id, user_id, original_post_id, content, quote_content) VALUES (?, ?, ?, ?, ?)",
            [(1, 0, None, "原帖", None), (2, 1, 1, "", None), (3, 2, 1, "原帖", "我的看法")])
        database.execute("INSERT INTO comment (comment_id, post_id, user_id, content) VALUES (1, 1, 1, '评论')")
        database.execute("INSERT INTO follow (follow_id, follower_id, followee_id) VALUES (1, 1, 2)")
    return path


def trace(db, *rows):
    with closing(sqlite3.connect(db)) as database, database:
        for number, (user, action, info) in enumerate(rows):
            text = info if isinstance(info, str) else json.dumps(info)
            database.execute("INSERT INTO trace VALUES (?, ?, ?, ?)", (user, number, action, text))


POST = {"post_content": "原帖", "post_author_name": "林岚"}
ORIGINAL = {"original_content": "原帖", "original_author_name": "林岚"}
COMMENT = {"comment_content": "评论", "comment_author_name": "周舟"}


@pytest.mark.parametrize("action, info, expected", [
    ("create_post", {"content": "新帖", "post_id": 4}, {"content": "新帖", "post_id": 4}),
    ("like_post", {"post_id": 1, "like_id": 1}, POST),
    ("dislike_post", {"post_id": 1, "dislike_id": 1}, POST),
    ("repost", {"reposted_id": 1, "new_post_id": 2}, ORIGINAL),
    ("quote_post", {"quoted_id": 1, "new_post_id": 3}, {**ORIGINAL, "quote_content": "我的看法"}),
    ("create_comment", {"content": "评论", "comment_id": 1}, {**POST, "content": "评论"}),
    ("like_comment", {"comment_id": 1, "comment_like_id": 1}, COMMENT),
    ("dislike_comment", {"comment_id": 1, "comment_dislike_id": 1}, COMMENT),
    ("follow", {"follow_id": 1}, {"target_user_name": "王五"}),
    ("mute", {"mutee_id": 0}, {"target_user_name": "林岚"}),
    ("search_posts", {"query": "涨价"}, {"query": "涨价"}),
    ("search_user", {"query": "周"}, {"query": "周"}),
    ("trend", {"posts": [{"content": "很长"}]}, {}),
    ("do_nothing", {}, {}),
])
def test_each_action_gets_its_context(db, action, info, expected):
    trace(db, (1, action, info))
    [record], _ = read_new_actions(db, 0, NAMES)
    assert (record["agent_id"], record["agent_name"], record["action_type"]) == (1, "周舟", action.upper())
    assert expected.items() <= record["action_args"].items()
    assert "posts" not in record["action_args"]


def test_quoting_a_repost_names_the_original(db):
    with closing(sqlite3.connect(db)) as database, database:  # what OASIS writes for quoting post 2
        database.execute("INSERT INTO post (post_id, user_id, original_post_id, content, quote_content) "
                         "VALUES (4, 2, 1, '原帖', '引用转发')")
    trace(db, (2, "quote_post", {"quoted_id": 2, "new_post_id": 4}))
    [record], _ = read_new_actions(db, 0, NAMES)
    assert ORIGINAL.items() <= record["action_args"].items()


@pytest.mark.parametrize("action, info", [
    ("like_post", {"post_id": 99}), ("repost", {"new_post_id": 99}), ("like_comment", {"comment_id": 99}),
    ("create_comment", {"comment_id": 99}), ("follow", {"follow_id": 99}), ("like_post", {}),
    ("create_post", "{broken"), ("create_post", ""),
])
def test_missing_rows_and_broken_info_still_give_an_action(db, action, info):
    trace(db, (2, action, info))
    [record], _ = read_new_actions(db, 0, NAMES)
    assert record["agent_name"] == "Agent_2" and record["action_type"] == action.upper()
    assert not any(key.endswith(("_content", "_name")) for key in record["action_args"])


@pytest.mark.parametrize("stamp", [lambda step: step, lambda step: f"2026-01-0{9 - step} 08:00:00.000001"])
def test_reading_continues_from_the_last_position(db, stamp):
    """The feed platform stores a step number, the forum a time; neither order is relied on."""
    def add(step, action):
        with closing(sqlite3.connect(db)) as database, database:
            database.execute("INSERT INTO trace VALUES (0, ?, ?, '{}')", (stamp(step), action))

    add(1, "sign_up")
    add(2, "do_nothing")
    add(3, "refresh")
    actions, position = read_new_actions(db, 0, NAMES)
    assert [a["action_type"] for a in actions] == ["DO_NOTHING"] and position == 3
    assert read_new_actions(db, position, NAMES) == ([], 3)
    add(4, "trend")
    actions, position = read_new_actions(db, position, NAMES)
    assert [a["action_type"] for a in actions] == ["TREND"] and position == 4


def test_the_engine_understands_every_line_of_the_log(tmp_path):
    log = PlatformActionLogger("twitter", str(tmp_path))
    log.log_simulation_start({"agent_configs": [{}]}, total_rounds=5)
    log.log_round_start(1, 8)
    log.log_action(1, 3, "林岚", "CREATE_POST", {"content": "好"})
    log.log_notice("model", "旧提示")
    log.log_notice("limit", "到上限了")
    log.log_notice("model", "")
    log.log_round_end(1, 1, simulated_hours=2, llm_requests=7, llm_failures=1)
    state = SimulationRunState(simulation_id="s", platform="twitter")
    position = SimulationRunner._read_action_log(log.log_path, 0, state, "twitter")
    [action] = state.recent_actions
    assert (action.round_num, action.agent_id, action.agent_name, action.action_type, action.action_args,
            action.success) == (1, 3, "林岚", "CREATE_POST", {"content": "好"}, True)
    assert action.timestamp
    assert state.notices == {"twitter.limit": "到上限了"}
    assert state.requests == {"twitter": [7, 1]}
    assert (state.current_round, state.simulated_hours, state.twitter_actions_count) == (1, 2, 1)

    log.log_simulation_end(1, 1, outcome="stopped", reason="停了", detail="原文", llm_requests=9, llm_failures=2)
    SimulationRunner._read_action_log(log.log_path, position, state, "twitter")
    assert state.outcomes == {"twitter": {"outcome": "stopped", "reason": "停了", "detail": "原文"}}
    assert state.requests == {"twitter": [9, 2]} and state.twitter_completed
    assert state.twitter_actions_count == 1
