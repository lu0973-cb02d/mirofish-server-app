"""Write-then-rename helpers so concurrent readers never see a partial file.

The UI polls state, progress and profile files while background threads rewrite
them. ``open(path, "w")`` truncates first, so a reader can observe an empty or
half-written JSON document and the request fails with a decode error.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any, Callable

# Windows refuses to replace a file that is open for reading, and to open one
# that is being replaced. Either is over in an instant.
_WINDOWS = os.name == "nt"
_ATTEMPTS = 40
_DELAY_SECONDS = 0.05


def _patiently(action: Callable[[], Any]) -> Any:
    for _ in range(_ATTEMPTS - 1 if _WINDOWS else 0):
        try:
            return action()
        except PermissionError:
            time.sleep(_DELAY_SECONDS)
    return action()


def read_text(path: str | os.PathLike[str]) -> str:
    """Read a file that others may be replacing right now."""

    def read() -> str:
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    return _patiently(read)


def read_json(path: str | os.PathLike[str]) -> Any:
    """Decode a JSON file that others may be replacing right now."""

    return json.loads(read_text(path))


def write_json_atomic(path: str | os.PathLike[str], data: Any, *, indent: int | None = 2) -> None:
    """Replace ``path`` with the JSON encoding of ``data`` in one step."""

    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=indent))


def write_text_atomic(path: str | os.PathLike[str], text: str) -> None:
    """Replace ``path`` with ``text`` in one step."""

    target = os.path.abspath(os.fspath(path))
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    # Dot-prefixed ``.tmp`` names are skipped by record backups.
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory,
        prefix=f".{os.path.basename(target)}.", suffix=".tmp", delete=False,
    )
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _patiently(lambda: os.replace(handle.name, target))
    finally:
        try:
            os.unlink(handle.name)
        except FileNotFoundError:
            pass
