"""Proxy gating, endpoint-bound keys, bounded logs/backups and record summaries."""

from __future__ import annotations

import os
import threading
import time
import types

import httpx
import pytest

from local_studio import autobackup, connectivity, engine as engine_module, server
from local_studio.engine import EngineManager

from tests.test_studio_server import (BASE, HEADERS, MODEL_KEY, ZEP_KEY, add_model, call, workbench,
                                      write_json)

__all__ = ["workbench"]  # re-exported fixture

SYNC_ERROR = "所选配置尚未确认同步"
ENDPOINT_ERROR = "接口地址换了主机，请重新填写 API Key。已保存的密钥只会发给原来的地址。"


@pytest.mark.parametrize(("method", "path", "gated", "synced"), [
    ("GET", "simulation/start", False, False),
    ("HEAD", "simulation/list", False, False),
    ("OPTIONS", "report/chat", False, False),
    ("POST", "graph/ontology/generate", False, True),
    ("POST", "report/chat", False, True),
    ("POST", "simulation/interview", False, True),
    ("POST", "simulation/interview/batch", False, True),
    ("POST", "simulation/interview/all", False, True),
    ("POST", "simulation/interview/history", False, True),
    ("POST", "report/generate/status", False, False),
    ("POST", "report/tools/search", False, False),
    ("POST", "report/tools/statistics", False, False),
    ("POST", "simulation/prepare/status", False, False),
    ("POST", "simulation/env-status", False, False),
    ("POST", "simulation/close-env", False, False),
    ("POST", "simulation/stop", False, False),
    ("POST", "report/report_ab12/chats/chat-1", False, False),
    ("POST", "report/report_ab12/chats/chat-1/messages", False, False),
    ("POST", "report/generate", True, False),
    ("POST", "simulation/start", True, False),
    ("POST", "simulation/prepare", True, False),
    ("POST", "simulation/create", True, False),
    ("POST", "graph/build", True, False),
    ("POST", "something/brand-new", True, False),
    ("DELETE", "report/report_ab12", True, False),
    ("DELETE", "report/report_ab12/chats/chat-1", False, False),
    ("DELETE", "graph/project/proj_ab12", True, False),
    ("PUT", "report/chat", True, False),
    ("PATCH", "simulation/stop", True, False),
    # Anything httpx could rewrite into another route stays gated.
    ("POST", "report/tools/../../simulation/start", True, False),
    ("POST", "report/tools/..", True, False),
    ("POST", "report/generate#/chats/x", True, False),
    ("POST", "report/generate?/chats/x", True, False),
    ("POST", "report/chat/", True, False),
    ("POST", "report/chat\n", True, False),
])
def test_submission_gate_classification(method, path, gated, synced):
    assert server.needs_submission_gate(method, path) is gated
    assert server.needs_synced_config(method, path) is synced


def running(workbench, synced=True):
    workbench.engine.state.update(state="running", healthy=True, owned=True, configuration_synced=synced)


@pytest.mark.parametrize(("path", "status"), [
    ("/api/report/chat", 409), ("/api/graph/ontology/generate", 409), ("/api/simulation/interview/all", 409),
    ("/api/simulation/stop", 202), ("/api/report/generate/status", 202)])
def test_unsynced_configuration_only_blocks_ungated_model_calls(workbench, path, status):
    running(workbench, synced=False)
    response = call(workbench, path, method="POST", body={})
    assert response.status_code == status
    if status == 409:
        assert SYNC_ERROR in response.json["error"] and workbench.engine.calls == []


def test_reads_ignore_configuration_sync_but_still_require_health(workbench):
    running(workbench, synced=False)
    assert call(workbench, "/api/simulation/history").status_code == 202
    workbench.engine.state.update(healthy=False)
    assert call(workbench, "/api/simulation/history").status_code == 503
    assert call(workbench, "/api/report/chat", method="POST", body={}).status_code == 503


def stalling_engine(workbench, monkeypatch, slow_path):
    entered, release = threading.Event(), threading.Event()
    def request(method, path, **kwargs):
        if path == slow_path:
            entered.set()
            release.wait(1)
        workbench.engine.calls.append(("finished", path))
        return httpx.Response(200, json={"success": True})
    monkeypatch.setattr(workbench.engine, "request", request)
    return entered, release


def in_thread(workbench, path, results):
    def run():
        response = workbench.app.test_client().post(path, base_url=BASE, headers=HEADERS, json={})
        results.append(response.status_code)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    return worker


def test_slow_chat_does_not_delay_a_read_or_a_submission(workbench, monkeypatch):
    running(workbench)
    entered, release = stalling_engine(workbench, monkeypatch, "/api/report/chat")
    results = []
    chat = in_thread(workbench, "/api/report/chat", results)
    assert entered.wait(2)
    started = time.monotonic()
    assert call(workbench, "/api/simulation/list").status_code == 200
    assert call(workbench, "/api/simulation/start", method="POST", body={}).status_code == 200
    assert time.monotonic() - started < 0.3
    assert chat.is_alive()
    release.set()
    chat.join(2)
    assert results == [200]


def test_model_switch_waits_for_an_inflight_submission(workbench, monkeypatch):
    model = add_model(workbench)
    running(workbench)
    entered, release = stalling_engine(workbench, monkeypatch, "/api/simulation/start")
    submitted, switched = [], []
    submit = in_thread(workbench, "/api/simulation/start", submitted)
    assert entered.wait(2)
    switch = in_thread(workbench, f"/studio-api/models/{model['id']}/activate", switched)
    switch.join(0.3)
    assert switch.is_alive() and "apply_config" not in workbench.engine.calls
    # Reads stay responsive even while the gate is held.
    assert call(workbench, "/api/simulation/list").status_code == 200
    release.set()
    submit.join(3)
    switch.join(3)
    assert submitted == [200] and switched == [200]
    calls = workbench.engine.calls
    assert calls.index(("finished", "/api/simulation/start")) < calls.index("apply_config")


@pytest.fixture
def sent(monkeypatch):
    requests = []
    def request_json(method, url, *, key, **kwargs):
        requests.append((url, key))
        return 200, {"data": [{"id": "m"}], "choices": [{"message": {"content": "OK"}}]}
    monkeypatch.setattr(connectivity, "_request_json", request_json)
    return requests


@pytest.mark.parametrize("route", ["test", "discover"])
@pytest.mark.parametrize("url", ["https://other.invalid/v1", "http://example.invalid/v1",
                                 "https://example.invalid:8443/v1"])
@pytest.mark.parametrize("blank", [{}, {"key": ""}, {"key": "   "}])
def test_saved_key_never_reaches_another_endpoint(workbench, sent, route, url, blank):
    saved = add_model(workbench)
    response = call(workbench, f"/studio-api/models/{route}", method="POST",
                    body={"id": saved["id"], "base_url": url, **blank})
    assert response.status_code == 400 and response.json["error"] == ENDPOINT_ERROR
    assert sent == []


@pytest.mark.parametrize("route", ["test", "discover"])
@pytest.mark.parametrize(("body", "key"), [
    ({"base_url": "https://other.invalid/v1", "key": "test-key-b"}, "test-key-b"),
    ({"base_url": "HTTPS://Example.INVALID:443/other/path"}, MODEL_KEY),
    ({"model": "another-model"}, MODEL_KEY)])
def test_new_key_or_same_endpoint_is_allowed(workbench, sent, route, body, key):
    saved = add_model(workbench)
    response = call(workbench, f"/studio-api/models/{route}", method="POST",
                    body={"id": saved["id"], **body})
    assert response.status_code == 200
    assert [used for _, used in sent] == [key]


def test_saving_a_new_endpoint_requires_the_key_again(workbench):
    saved = add_model(workbench)
    before = workbench.store._snapshot()
    edit = lambda **body: call(workbench, "/studio-api/models", method="POST",
                               body={"id": saved["id"], **body})
    response = edit(base_url="https://other.invalid/v1", name="moved")
    assert response.status_code == 400 and response.json["error"] == ENDPOINT_ERROR
    assert workbench.store._snapshot() == before
    assert edit(base_url="https://example.invalid/v2", model="next").status_code == 200
    assert edit(base_url="https://other.invalid/v1", key="test-key-b").status_code == 200
    assert workbench.store.runtime_model(saved["id"])["key"] == "test-key-b"
    assert edit(base_url="https://third.invalid/v1", clear_key=True).status_code == 200
    # With no saved key left there is nothing to protect.
    assert edit(base_url="http://localhost:11434/v1").status_code == 200


@pytest.mark.parametrize("field", [
    {"vertex_location": "evil.invalid/#"}, {"vertex_location": "a@evil.invalid:443/"},
    {"vertex_location": 7}, {"vertex_project": "p/../../x"}, {"vertex_project": "p?x=1"}])
def test_vertex_draft_cannot_redirect_the_key(workbench, monkeypatch, field):
    posts = []
    monkeypatch.setattr(connectivity, "_vertex_post", lambda *args: posts.append(args))
    response = call(workbench, "/studio-api/models/test", method="POST", body={
        "provider": "vertex", "model": "gemini-3.8-flash", "vertex_project": "fixture-project",
        "key": "test-key-a", **field})
    assert response.status_code == 200 and response.json["data"]["ok"] is False
    assert posts == []


def test_version_and_api_level_are_published(workbench):
    expected = {"version": "2.1.0", "api_level": 2, "min_app_api": 1}
    health = call(workbench, "/studio-health", headers={}).json
    status = call(workbench, "/studio-api/status").json["data"]
    assert {k: health[k] for k in expected} == expected
    assert {k: status[k] for k in expected} == expected


def report(root, identifier, day, status="completed", stale=None):
    data = {"report_id": identifier, "simulation_id": "s1", "status": status, "created_at": f"2026-01-{day}"}
    if stale is not None:
        data["stale"] = stale
    write_json(root, f"backend/uploads/reports/{identifier}/meta.json", data)


@pytest.mark.parametrize(("reports", "chosen", "previous"), [
    ([("a", "01"), ("b", "02", "failed")], ("a", "completed"), None),
    ([("a", "01", "failed"), ("b", "02", "generating")], ("b", "generating"), None),
    ([("a", "01", "completed", True), ("b", "02", "completed", True), ("c", "03", "failed", True)], None, "b"),
    ([("a", "01", "failed", True)], None, None),
    ([("a", "01", "completed", True), ("b", "02", "failed", False)], ("b", "failed"), "a"),
])
def test_records_skip_stale_reports_and_prefer_completed_ones(workbench, reports, chosen, previous):
    root = workbench.root
    write_json(root, "backend/uploads/projects/p1/project.json", {"project_id": "p1"})
    write_json(root, "backend/uploads/simulations/s1/state.json", {"simulation_id": "s1", "project_id": "p1"})
    for item in reports:
        report(root, *item)
    project = call(workbench, "/studio-api/records").json["data"]["projects"][0]
    assert (project.get("report_id"), project.get("report_status")) == (chosen or (None, None))
    assert project.get("previous_report_id") == previous


def test_records_carry_run_diagnostics(workbench):
    for sim in ("s1", "s2"):
        write_json(workbench.root, f"backend/uploads/simulations/{sim}/state.json", {"simulation_id": sim})
    write_json(workbench.root, "backend/uploads/simulations/s1/run_state.json", {
        "runner_status": "failed", "error": "boom", "notice": "partial", "platform": "reddit"})
    found = {s["simulation_id"]: (s["error"], s["notice"], s["platform"])
             for s in server.record_inventory(workbench.root)["simulations"]}
    assert found == {"s1": ("boom", "partial", "reddit"), "s2": (None, None, None)}


def test_records_say_when_a_finished_simulation_is_prepared_again(workbench):
    write_json(workbench.root, "backend/uploads/projects/p1/project.json", {"project_id": "p1"})
    state = {"simulation_id": "s1", "project_id": "p1", "status": "preparing"}
    write_json(workbench.root, "backend/uploads/simulations/s1/state.json", state)
    write_json(workbench.root, "backend/uploads/simulations/s1/run_state.json", {"runner_status": "completed"})
    project = server.record_inventory(workbench.root)["projects"][0]
    assert (project["simulation_status"], project["simulation_run_status"]) == ("preparing", "completed")
    write_json(workbench.root, "backend/uploads/simulations/s1/state.json", {**state, "status": "ready"})
    assert server.record_inventory(workbench.root)["projects"][0]["simulation_status"] == "completed"


@pytest.mark.parametrize(("run", "told"), [({"auto_report": True}, True), ({"auto_report": False}, False), ({}, False), (None, False)])
def test_records_say_whether_a_report_follows_by_itself(workbench, run, told):
    write_json(workbench.root, "backend/uploads/projects/p1/project.json", {"project_id": "p1"})
    write_json(workbench.root, "backend/uploads/simulations/s1/state.json", {"simulation_id": "s1", "project_id": "p1"})
    if run is not None:
        write_json(workbench.root, "backend/uploads/simulations/s1/run_state.json", {"runner_status": "running", **run})
    assert server.record_inventory(workbench.root)["projects"][0]["simulation_auto_report"] is told


def archives(workbench, *names):
    folder = workbench.root / "record_backups"
    folder.mkdir(exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"fixture")
    return folder


def test_backup_list_reports_kind_and_delete_removes_only_the_named_archive(workbench):
    names = ["records-manual-1.zip", "records-auto-1.zip", "records-pre-restore-1.zip"]
    folder = archives(workbench, *names)
    listed = call(workbench, "/studio-api/backups").json["data"]
    assert {i["name"]: i["kind"] for i in listed} == dict(zip(names, ["manual", "auto", "pre-restore"]))
    response = call(workbench, f"/studio-api/backups/{names[0]}", method="DELETE")
    assert response.status_code == 200 and response.json["data"] == {"deleted": names[0]}
    assert sorted(p.name for p in folder.glob("records-*")) == sorted(names[1:])
    missing = call(workbench, f"/studio-api/backups/{names[0]}", method="DELETE")
    assert missing.status_code == 400 and missing.json["error"] == "备份不存在。"


@pytest.mark.parametrize("name", [
    "../records-outside.zip", "..%2Frecords-outside.zip", "%2E%2E/records-outside.zip",
    "/etc/records-outside.zip", "%2Fetc%2Frecords-outside.zip", "sub/records-inside.zip", "other.zip",
    "records-x.zip.bak", ".backup.lock"])
def test_backup_delete_rejects_anything_but_a_plain_archive_name(workbench, name):
    folder = archives(workbench, "records-x.zip.bak", "other.zip")
    outside = workbench.root / "records-outside.zip"
    outside.write_bytes(b"keep")
    response = call(workbench, "/studio-api/backups/" + name, method="DELETE")
    # A doubled slash is redirected by the router before any handler runs.
    assert response.status_code in (400, 308)
    assert outside.exists() and (folder / "other.zip").exists() and (folder / "records-x.zip.bak").exists()


def test_backup_delete_refuses_a_link_that_leaves_the_folder(workbench):
    folder = archives(workbench)
    outside = workbench.root / "records-outside.zip"
    outside.write_bytes(b"keep")
    try:
        (folder / "records-link.zip").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert call(workbench, "/studio-api/backups/records-link.zip", method="DELETE").status_code == 400
    assert outside.read_bytes() == b"keep"


def test_log_rotation_keeps_two_generations(tmp_path):
    log, first, second = (tmp_path / name for name in ("engine.log", "engine.log.1", "engine.log.2"))
    log.write_text("short")
    assert not engine_module.rotate_engine_log(log, max_bytes=10)
    for text in ("first-generation", "second-generation", "third-generation"):
        log.write_text(text)
        assert engine_module.rotate_engine_log(log, max_bytes=10)
    assert not log.exists()
    assert (first.read_text(), second.read_text()) == ("third-generation", "second-generation")
    assert not engine_module.rotate_engine_log(log, max_bytes=10)


def test_log_copy_truncate_leaves_the_open_writer_working(tmp_path):
    log = tmp_path / "engine.log"
    with log.open("a", encoding="utf-8") as writer:
        writer.write("x" * 20)
        writer.flush()
        assert engine_module.rotate_engine_log(log, copy_truncate=True, max_bytes=10)
        writer.write("after")
    assert log.read_text() == "after"
    assert (tmp_path / "engine.log.1").read_text() == "x" * 20
    assert sorted(p.name for p in tmp_path.iterdir()) == ["engine.log", "engine.log.1"]


def test_log_copy_failure_keeps_the_log_and_older_generation(tmp_path, monkeypatch):
    log, first = tmp_path / "engine.log", tmp_path / "engine.log.1"
    log.write_text("x" * 20)
    first.write_text("older")
    def full_disk(*args):
        raise OSError("no space")
    monkeypatch.setattr(engine_module.shutil, "copyfile", full_disk)
    assert not engine_module.rotate_engine_log(log, copy_truncate=True, max_bytes=10)
    assert log.read_text() == "x" * 20 and first.read_text() == "older"


@pytest.mark.parametrize("system", ["posix", "nt"])
def test_backup_loop_rotates_the_running_log_except_on_windows(tmp_path, monkeypatch, system):
    auto = autobackup.AutoBackup(tmp_path)
    rotated = []
    monkeypatch.setattr(autobackup, "os", types.SimpleNamespace(name=system))
    monkeypatch.setattr(autobackup, "rotate_engine_log",
                        lambda path, **options: rotated.append((path, options)))
    monkeypatch.setattr(auto, "run_once", auto._stop.set)
    auto._loop()
    expected = [(tmp_path.resolve() / "studio_data/engine.log", {"copy_truncate": True})]
    assert rotated == (expected if system == "posix" else [])


def test_engine_start_rotates_before_opening_the_log(tmp_path, monkeypatch):
    engine = EngineManager(tmp_path, types.SimpleNamespace(
        runtime_selection=lambda: {"zep": {"key": ZEP_KEY}, "revision": "r"},
        public=lambda: {"active_model_id": "m"}))
    events = []
    monkeypatch.setattr(engine, "status", lambda: {"state": "stopped", "healthy": False})
    monkeypatch.setattr(engine, "_port_in_use", lambda: False)
    engine.router = types.SimpleNamespace(has_usable=lambda name: True)
    monkeypatch.setattr(engine, "sync_router", lambda: {"base_url": "b", "root_url": "r", "token": "t"})
    monkeypatch.setattr(engine, "_python_path", lambda: tmp_path / "python")
    (tmp_path / "python").write_text("")
    monkeypatch.setattr(engine_module, "rotate_engine_log",
                        lambda path: events.append(("rotate", engine.log_handle)))
    def launch(*args, **kwargs):
        events.append(("launch", kwargs["stdout"].mode))
        raise RuntimeError("stop here")
    monkeypatch.setattr(engine_module.subprocess, "Popen", launch)
    with pytest.raises(RuntimeError):
        engine.start()
    assert events == [("rotate", None), ("launch", "a")]
    engine.log_handle.close()
