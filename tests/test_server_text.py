"""The desktop app shows the server's Chinese texts in English from one table, which has to follow the server's code."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "backend/scripts")]

import failure_text  # noqa: E402
from server_text import CJK, texts  # noqa: E402

GAP = re.compile(r"\{\w+\}")


def test_the_english_app_knows_every_text_of_the_server():
    english = json.loads((ROOT / "frontend/src/i18n/server-en.json").read_text(encoding="utf-8"))
    found = texts()
    # The notice about a retry quotes the first words of the reason.
    for failure in vars(failure_text).values():
        if isinstance(failure, failure_text.Failure) and failure.retryable and failure.kind != "timeout":
            found.setdefault(failure.summary.split("。")[0].split("，")[0], "backend/scripts/model_calls.py")
    assert {text: where for text, where in found.items() if text not in english} == {}, "no English yet"
    assert [text for text in english if text not in found] == [], "no longer used by the server"
    for text, translation in english.items():
        assert not CJK.search(translation), text
        assert sorted(GAP.findall(text)) == sorted(GAP.findall(translation)), text
