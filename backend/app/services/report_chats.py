"""The conversations about a report. Kept on the server, so that every device shows the same ones."""

import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List

from ..utils.atomic_io import write_json_atomic
from ..utils.errors import Refused
from ..utils.locale import t
from .report_agent import ReportManager

MAX_MESSAGES = 500  # per thread; the oldest go first
MAX_LENGTH = 20_000
_MAX_EXTRAS = 4_000

# The report assistant, a question to several characters, and one character.
_THREAD = re.compile(r"report|survey|agent-\d{1,6}")
_REQUIRED = ("id", "role", "content", "time")
_lock = threading.Lock()


def load(report_id: str) -> Dict[str, List[Dict[str, Any]]]:
    with _lock:
        return _read(_path(report_id))


def append(report_id: str, thread: str, messages: Any) -> int:
    """Add messages and return how many the thread has. Known ids are skipped, so sending again is safe."""
    _check(thread)
    if not isinstance(messages, list):
        raise Refused("messages 必须是消息列表。", 400)
    new = [_clean(message) for message in messages]
    path = _path(report_id)
    with _lock:
        threads = _read(path)
        by_id = {message["id"]: message for message in new + threads.get(thread, [])}
        # Devices send late what was written while they were offline.
        kept = sorted(by_id.values(), key=lambda message: message["time"])[-MAX_MESSAGES:]
        write_json_atomic(path, {**threads, thread: kept})
        return len(kept)


def clear(report_id: str, thread: str) -> None:
    _check(thread)
    path = _path(report_id)
    with _lock:
        threads = _read(path)
        if threads.pop(thread, None) is not None:
            write_json_atomic(path, threads)


def _check(thread: str) -> None:
    if not _THREAD.fullmatch(thread):
        raise Refused("没有这一组对话。", 400)


def _path(report_id: str) -> str:
    if ReportManager.get_report(report_id) is None:
        raise Refused(t("api.reportNotFound", id=report_id), 404)
    return os.path.join(ReportManager._ensure_report_folder(report_id), "chats.json")


def _read(path: str) -> Dict[str, List[Dict[str, Any]]]:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}
    except ValueError:
        # Out of the way, or no conversation could ever be saved again. The file stays for a manual look.
        os.replace(path, path + ".damaged")
        return {}


def _clean(message: Any) -> Dict[str, Any]:
    fields = message if isinstance(message, dict) else {}
    ident, role, content, time = (fields.get(name) for name in _REQUIRED)
    if not (isinstance(ident, str) and 0 < len(ident) <= 100 and role in ("user", "assistant")
            and isinstance(content, str)):
        raise Refused("消息格式不对。", 400)
    if not (isinstance(time, str) and 0 < len(time) <= 40):
        time = datetime.now(timezone.utc).isoformat()
    extras = {name: value for name, value in fields.items() if name not in _REQUIRED}
    if len(json.dumps(extras, ensure_ascii=False)) > _MAX_EXTRAS:
        extras = {}
    return {"id": ident, "role": role, "content": content[:MAX_LENGTH], "time": time, **extras}
