"""Conversations about a report are kept on the server."""

import json

import pytest

from app import create_app
from app.services import report_chats
from app.services.report_agent import Report, ReportManager, ReportStatus


@pytest.fixture
def chats(tmp_path, monkeypatch):
    monkeypatch.setattr(ReportManager, "REPORTS_DIR", str(tmp_path))
    ReportManager.save_report(Report(report_id="report_1", simulation_id="sim", graph_id="graph",
                                     simulation_requirement="推演", status=ReportStatus.COMPLETED))
    client = create_app().test_client()

    def ask(method, thread="", report="report_1", **body):
        path = f"/api/report/{report}/chats" + (f"/{thread}" if thread else "")
        response = client.open(path, method=method, json=body or None)
        return response.json.get("data") or response.json, response.status_code
    ask.file = tmp_path / "report_1" / "chats.json"
    return ask


def message(ident, minute=0, **fields):
    return {"id": ident, "role": "user", "content": f"内容{ident}", "time": f"2026-01-01T00:{minute:02d}:00Z", **fields}


def test_every_device_sees_the_same_messages(chats):
    assert chats("GET") == ({"threads": {}}, 200)
    assert chats("POST", "report", messages=[message("a", 1), message("b", 3, role="assistant")]) == ({"count": 2}, 200)
    # Sent again, together with one that another device wrote while it was offline.
    assert chats("POST", "report", messages=[message("a", 1, content="改过"), message("c", 2)]) == ({"count": 3}, 200)
    assert chats("POST", "agent-12", messages=[message("d", error=True, agents=["甲"])])[1] == 200
    threads = chats("GET")[0]["threads"]
    assert [item["id"] for item in threads["report"]] == ["a", "c", "b"]
    assert threads["report"][0]["content"] == "内容a"
    assert threads["agent-12"][0]["agents"] == ["甲"]


def test_a_thread_can_be_cleared(chats):
    chats("POST", "report", messages=[message("a")])
    chats("POST", "survey", messages=[message("b")])
    assert chats("DELETE", "report") == ({"count": 0}, 200)
    assert chats("DELETE", "report")[1] == 200
    assert set(chats("GET")[0]["threads"]) == {"survey"}


@pytest.mark.parametrize("bad", [
    {"messages": "text"}, {"messages": [{"role": "user", "content": "没有编号"}]}, {"messages": ["text"]},
    {"messages": [message("a", role="system")]}, {"messages": [message("a", content=5)]},
    {"messages": [message("x" * 101)]}, {},
])
def test_messages_in_another_form_are_refused(chats, bad):
    assert chats("POST", "report", **bad)[1] == 400
    assert chats("GET")[0]["threads"] == {}


@pytest.mark.parametrize("thread", ["..", "agent-", "agent-x", "Report", "agent-1234567"])
def test_only_known_threads_exist(chats, thread):
    assert chats("POST", thread, messages=[message("a")])[1] in (400, 404, 405)
    assert chats("GET")[0]["threads"] == {}


def test_an_unknown_report_has_no_conversations(chats, tmp_path):
    for method, thread in (("GET", ""), ("POST", "report"), ("DELETE", "report")):
        assert chats(method, thread, report="report_none", messages=[message("a")])[1] == 404
    assert not (tmp_path / "report_none").exists()


def test_the_file_cannot_grow_without_end(chats, monkeypatch):
    monkeypatch.setattr(report_chats, "MAX_MESSAGES", 3)
    chats("POST", "report", messages=[message(str(index), index) for index in range(5)])
    chats("POST", "report", messages=[message("long", 9, content="长" * 50_000, extra="x" * 10_000)])
    saved = chats("GET")[0]["threads"]["report"]
    assert [item["id"] for item in saved] == ["3", "4", "long"]
    assert len(saved[-1]["content"]) == report_chats.MAX_LENGTH and "extra" not in saved[-1]


def test_a_damaged_file_is_put_aside(chats):
    chats("POST", "report", messages=[message("a")])
    chats.file.write_text("{", encoding="utf-8")
    assert chats("GET") == ({"threads": {}}, 200)
    assert chats("POST", "report", messages=[message("b")]) == ({"count": 1}, 200)
    assert chats.file.with_name("chats.json.damaged").read_text(encoding="utf-8") == "{"
    assert set(json.loads(chats.file.read_text(encoding="utf-8"))) == {"report"}


def test_deleting_a_report_takes_its_conversations_along(chats, tmp_path):
    chats("POST", "report", messages=[message("a")])
    assert ReportManager.delete_report("report_1") is True
    assert list(tmp_path.iterdir()) == []
