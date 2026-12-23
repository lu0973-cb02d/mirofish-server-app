"""Reads what the agents did from the ``trace`` table OASIS writes, one round at a time."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any, Dict, List, Optional, Tuple

# OASIS records these for every agent; they are not something the agent decided to do.
_SKIPPED = {"refresh", "sign_up"}
_KEPT_ARGS = ("content", "post_id", "comment_id", "quoted_id", "new_post_id", "follow_id", "mutee_id",
              "query", "like_id", "dislike_id")


def read_new_actions(db_path: str, last_rowid: int, names: Dict[int, str]) -> Tuple[List[Dict[str, Any]], int]:
    """Actions recorded after ``last_rowid`` with the texts and people they refer to.

    ``names`` maps agent ids to the names used in the material. Rows are tracked by rowid
    because the two platforms store ``created_at`` in different formats.
    """
    actions = []
    with closing(sqlite3.connect(db_path)) as database:
        rows = database.execute("SELECT rowid, user_id, action, info FROM trace WHERE rowid > ? ORDER BY rowid",
                                (last_rowid,)).fetchall()
        for last_rowid, user_id, action, info in rows:
            if action in _SKIPPED:
                continue
            try:
                info = json.loads(info) if info else {}
            except json.JSONDecodeError:
                info = {}
            args = {key: info[key] for key in _KEPT_ARGS if key in info}
            _add_context(database, action, args, names)
            actions.append({"agent_id": user_id, "agent_name": names.get(user_id, f"Agent_{user_id}"),
                            "action_type": action.upper(), "action_args": args})
    return actions, last_rowid


def _one(database, query: str, key) -> Optional[tuple]:
    return database.execute(query, (key,)).fetchone() if key is not None else None


def _name(database, user_id, names: Dict[int, str]) -> str:
    row = _one(database, "SELECT agent_id, name, user_name FROM user WHERE user_id = ?", user_id)
    return (names.get(row[0]) or row[1] or row[2] or "") if row else ""


def _quote(database, args: Dict[str, Any], prefix: str, table: str, key, names: Dict[int, str]) -> None:
    """Add ``<prefix>_content`` and ``<prefix>_author_name`` of a post or comment."""
    row = _one(database, f"SELECT content, user_id FROM {table} WHERE {table}_id = ?", key)
    if row:
        args[f"{prefix}_content"] = row[0] or ""
        args[f"{prefix}_author_name"] = _name(database, row[1], names)


def _add_context(database, action: str, args: Dict[str, Any], names: Dict[int, str]) -> None:
    if action in ("like_post", "dislike_post"):
        _quote(database, args, "post", "post", args.get("post_id"), names)
    elif action == "repost":
        row = _one(database, "SELECT original_post_id FROM post WHERE post_id = ?", args.get("new_post_id"))
        _quote(database, args, "original", "post", row and row[0], names)
    elif action == "quote_post":
        _quote(database, args, "original", "post", args.get("quoted_id"), names)
        row = _one(database, "SELECT quote_content FROM post WHERE post_id = ?", args.get("new_post_id"))
        if row and row[0]:
            args["quote_content"] = row[0]
    elif action == "create_comment":
        row = _one(database, "SELECT post_id FROM comment WHERE comment_id = ?", args.get("comment_id"))
        _quote(database, args, "post", "post", row and row[0], names)
    elif action in ("like_comment", "dislike_comment"):
        _quote(database, args, "comment", "comment", args.get("comment_id"), names)
    elif action in ("follow", "mute"):
        row = _one(database, "SELECT followee_id FROM follow WHERE follow_id = ?", args.get("follow_id"))
        target = _name(database, row[0] if row else args.get("mutee_id"), names)
        if target:
            args["target_user_name"] = target
