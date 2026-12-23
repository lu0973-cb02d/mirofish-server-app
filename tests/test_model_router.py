"""Ordered model fallback: routing config + local model router. Fake transports only, no network."""

from __future__ import annotations

import base64
import json
import socket

import httpx
import pytest
from werkzeug.test import Client

from local_studio.config_store import ConfigError, ConfigStore
from local_studio.model_router import SKIP_BASE, SKIP_MAX, ModelRouter

KEY_P = "sk-fixture-primary-never-real-1111"
KEY_B = "sk-fixture-backup-never-real-2222"
KEY_V = "AQ.fixture-vertex-never-real-3333"


class FixtureCodec:
    def encrypt(self, plaintext):
        return "fixture:" + base64.b64encode(plaintext.encode()).decode()

    def decrypt(self, ciphertext):
        return base64.b64decode(ciphertext.split(":", 1)[1]).decode()


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def store(tmp_path):
    return ConfigStore(tmp_path, codec=FixtureCodec())


def openai_source(store, name, key, model="m-" + "x"):
    return store.save_model({"name": name, "base_url": f"https://{name.lower()}.invalid/v1", "model": model, "key": key})


def reply(text="好的", model="whatever"):
    return {"id": "c1", "object": "chat.completion", "created": 1, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def make_router(store, handler, clock=None):
    clock = clock or Clock()
    calls = []

    def record(request):
        calls.append(request)
        return handler(request)

    router = ModelRouter(transport=httpx.MockTransport(record), clock=clock, sleep=clock.sleep)
    router.sync_from_store(store)
    return router, calls, clock


def host(request):
    return request.url.host.split(".")[0]


BODY = {"model": "ignored-by-router", "messages": [{"role": "user", "content": "你好"}]}


# ---------------------------------------------------------------- config

def test_old_config_without_routing_uses_the_active_model_as_default_order(store):
    primary = openai_source(store, "Primary", KEY_P)
    store.activate_model(primary["id"])
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    raw.pop("routing", None)
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    public = store.public()
    assert public["routing"]["default"] == [{"source": primary["id"], "model": ""}]
    assert all(value is None for value in public["routing"]["tasks"].values())
    chains = store.router_runtime()["chains"]
    assert all(chain == [{"source": primary["id"], "model": "m-x"}] for chain in chains.values())


def test_routing_saves_default_and_per_work_orders_and_keeps_active_in_sync(store):
    primary, backup = openai_source(store, "Primary", KEY_P), openai_source(store, "Backup", KEY_B, model="b-1")
    saved = store.save_routing({"default": [{"source": primary["id"]}, {"source": backup["id"]}],
                                "chat": [{"source": backup["id"], "model": "b-2"}, {"source": primary["id"]}],
                                "report": []})
    assert saved["tasks"]["chat"][0] == {"source": backup["id"], "model": "b-2"}
    assert saved["tasks"]["report"] is None  # empty = follow the default order
    assert store.public()["active_model_id"] == primary["id"]
    runtime = store.router_runtime()
    assert runtime["chains"]["chat"] == [{"source": backup["id"], "model": "b-2"}, {"source": primary["id"], "model": "m-x"}]
    assert runtime["chains"]["report"] == runtime["chains"]["default"]
    assert runtime["sources"][backup["id"]]["key"] == KEY_B
    assert KEY_B not in json.dumps(store.public())


@pytest.mark.parametrize("payload", [
    {"default": [{"source": "missing"}]},
    {"default": "not-a-list"},
    {"default": [{"source": "X", "extra": 1}]},
    {"unknown_work": []},
    {"default": []},
])
def test_routing_rejects_bad_orders(store, payload):
    primary = openai_source(store, "Primary", KEY_P)
    payload = json.loads(json.dumps(payload).replace('"X"', json.dumps(primary["id"])))
    with pytest.raises(ConfigError):
        store.save_routing(payload)


def test_routing_rejects_duplicates_too_many_items_and_non_gemini_vertex_models(store):
    primary = openai_source(store, "Primary", KEY_P)
    vertex = store.save_model({"provider": "vertex", "name": "V", "model": "gemini-3.5-flash-lite", "add_keys": [KEY_V]})
    with pytest.raises(ConfigError, match="重复"):
        store.save_routing({"default": [{"source": primary["id"]}, {"source": primary["id"], "model": "m-x"}]})
    with pytest.raises(ConfigError, match="最多"):
        store.save_routing({"default": [{"source": primary["id"], "model": f"m{i}"} for i in range(9)]})
    with pytest.raises(ConfigError, match="Gemini"):
        store.save_routing({"default": [{"source": vertex["id"], "model": "gpt-4o"}]})


def test_deleting_a_source_removes_it_from_every_order(store):
    primary, backup = openai_source(store, "Primary", KEY_P), openai_source(store, "Backup", KEY_B)
    store.save_routing({"default": [{"source": primary["id"]}, {"source": backup["id"]}],
                        "graph": [{"source": primary["id"]}]})
    store.delete_model(primary["id"])
    routing = store.public()["routing"]
    assert routing["default"] == [{"source": backup["id"], "model": ""}]
    assert routing["tasks"]["graph"] is None
    assert store.public()["active_model_id"] == backup["id"]


def test_use_this_model_moves_it_to_the_top_of_the_default_order(store):
    primary, backup = openai_source(store, "Primary", KEY_P), openai_source(store, "Backup", KEY_B)
    store.save_routing({"default": [{"source": primary["id"]}, {"source": backup["id"]}]})
    store.activate_model(backup["id"])
    assert [item["source"] for item in store.public()["routing"]["default"]] == [backup["id"], primary["id"]]


def test_disabling_the_first_source_makes_the_next_one_active_without_dropping_it(store):
    primary, backup = openai_source(store, "Primary", KEY_P), openai_source(store, "Backup", KEY_B)
    store.save_routing({"default": [{"source": primary["id"]}, {"source": backup["id"]}]})
    store.save_model({"id": primary["id"], "enabled": False})
    assert store.public()["active_model_id"] == backup["id"]
    assert len(store.public()["routing"]["default"]) == 2


# ---------------------------------------------------------------- router

@pytest.fixture
def pair(store):
    primary, backup = openai_source(store, "Primary", KEY_P, model="p-model"), openai_source(store, "Backup", KEY_B, model="b-model")
    store.save_routing({"default": [{"source": primary["id"]}, {"source": backup["id"]}]})
    return primary, backup


def test_rate_limited_primary_falls_back_for_this_request_only(store, pair):
    state = {"primary": 429}

    def handler(request):
        if host(request) == "primary":
            return httpx.Response(state["primary"], json=reply("主力") if state["primary"] == 200 else {"error": {}})
        return httpx.Response(200, json=reply("备用"))

    router, calls, clock = make_router(store, handler)
    status, payload, _ = router.complete("default", BODY)
    assert status == 200 and payload["choices"][0]["message"]["content"] == "备用"
    assert [host(call) for call in calls] == ["primary", "backup"]
    sent = json.loads(calls[1].content)
    assert sent["model"] == "b-model" and calls[1].headers["Authorization"] == f"Bearer {KEY_B}"
    assert router.health()["routes"]["default"]["last"]["fallback"] is True

    # While the short pause runs, the backup answers first; the primary is not hammered.
    calls.clear()
    router.complete("default", BODY)
    assert [host(call) for call in calls] == ["backup"]

    # Pause over: the very next request goes to the primary again (no sticking to the backup).
    state["primary"] = 200
    clock.now += SKIP_BASE + 0.1
    calls.clear()
    status, payload, _ = router.complete("default", BODY)
    assert payload["choices"][0]["message"]["content"] == "主力"
    assert [host(call) for call in calls] == ["primary"]
    assert router.health()["routes"]["default"]["last"]["fallback"] is False
    primary_health = next(item for item in router.health()["sources"] if item["name"] == "Primary")
    assert primary_health["state"] == "ok" and primary_health["last_error"] == ""


def test_pause_grows_but_never_exceeds_the_cap(store, pair):
    router, _, clock = make_router(store, lambda r: httpx.Response(503 if host(r) == "primary" else 200, json=reply()))
    pauses = []
    for _ in range(6):
        router.complete("default", BODY)
        health = next(item for item in router.health()["sources"] if item["name"] == "Primary")
        pauses.append(health["paused_for"])
        clock.now += SKIP_MAX + 1  # let the pause run out so the primary is tried again
    assert pauses[0] == SKIP_BASE and max(pauses) == SKIP_MAX and pauses == sorted(pauses)


@pytest.mark.parametrize(("failure", "label"), [
    (lambda r: httpx.Response(401, json={}), "密钥不可用"),
    (lambda r: httpx.Response(500, json={}), "服务出错"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "超时"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")), "网络错误"),
    (lambda r: httpx.Response(200, content=b"not json"), "返回内容无效"),
])
def test_every_kind_of_failure_moves_on_to_the_next_source(store, pair, failure, label):
    router, _, _ = make_router(store, lambda r: failure(r) if host(r) == "primary" else httpx.Response(200, json=reply()))
    status, _, _ = router.complete("default", BODY)
    assert status == 200
    primary = next(item for item in router.health()["sources"] if item["name"] == "Primary")
    assert primary["last_error"] == label and primary["state"] == "paused"


def test_paused_source_is_still_tried_last_when_everything_else_fails(store, pair):
    state = {"backup": 500}
    router, calls, _ = make_router(store, lambda r: httpx.Response(
        500 if host(r) == "primary" else state["backup"], json=reply() if state["backup"] == 200 else {}))
    router.complete("default", BODY)              # both fail, both paused
    calls.clear()
    status, payload, _ = router.complete("default", BODY)
    assert status == 502 and [host(call) for call in calls] == ["primary", "backup"]
    message = payload["error"]["message"]
    assert "Primary（服务出错）" in message and "Backup（服务出错）" in message
    assert KEY_P not in message and KEY_B not in message


def test_all_rate_limited_returns_429_with_retry_hint(store, pair):
    router, _, _ = make_router(store, lambda r: httpx.Response(429, headers={"Retry-After": "7"}, json={}))
    status, payload, retry = router.complete("default", BODY)
    assert status == 429 and payload["error"]["code"] == "all_sources_failed" and retry == 7


def test_request_rejected_everywhere_keeps_the_upstream_reason(store, pair):
    error = {"error": {"message": f"response_format unsupported {KEY_P}", "param": "response_format",
                       "code": "unsupported_parameter"}}
    router, calls, _ = make_router(store, lambda r: httpx.Response(400, json=error))
    status, payload, _ = router.complete("default", BODY)
    assert status == 400 and len(calls) == 2  # another model might have accepted it
    assert payload["error"]["param"] == "response_format" and payload["error"]["code"] == "unsupported_parameter"
    assert KEY_P not in payload["error"]["message"]
    # A rejection is about the request, not the source: nobody gets paused for it.
    assert all(item["state"] == "ok" for item in router.health()["sources"])


def test_each_kind_of_work_uses_its_own_order(store, pair):
    primary, backup = pair
    store.save_routing({"default": [{"source": primary["id"]}, {"source": backup["id"]}],
                        "chat": [{"source": backup["id"], "model": "b-chat"}]})
    router, calls, _ = make_router(store, lambda r: httpx.Response(200, json=reply()))
    router.complete("chat", BODY)
    router.complete("report", BODY)  # no own order: follows default
    assert [host(call) for call in calls] == ["backup", "primary"]
    assert json.loads(calls[0].content)["model"] == "b-chat"


def test_disabled_sources_are_skipped_and_empty_chains_explain_themselves(store, pair):
    primary, _ = pair
    store.save_model({"id": primary["id"], "enabled": False})
    router, calls, _ = make_router(store, lambda r: httpx.Response(200, json=reply()))
    router.complete("default", BODY)
    assert [host(call) for call in calls] == ["backup"]
    empty = ModelRouter(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    status, payload, _ = empty.complete("default", BODY)
    assert status == 503 and "没有可用的模型来源" in payload["error"]["message"]


def test_vertex_primary_does_not_wait_out_its_cooldown_when_a_backup_follows(store):
    vertex = store.save_model({"provider": "vertex", "name": "V", "model": "gemini-3.5-flash-lite", "add_keys": [KEY_V]})
    backup = openai_source(store, "Backup", KEY_B)
    store.save_routing({"default": [{"source": vertex["id"]}, {"source": backup["id"]}]})

    def handler(request):
        if "aiplatform" in request.url.host:
            assert request.headers["x-goog-api-key"] == KEY_V
            return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "slow"}})
        return httpx.Response(200, json=reply("备用"))

    router, calls, clock = make_router(store, handler)
    status, payload, _ = router.complete("default", BODY)
    assert status == 200 and payload["choices"][0]["message"]["content"] == "备用"
    assert clock.slept == []  # moved on at once instead of waiting for the Vertex key
    assert router.vertex_health(vertex["id"])[0]["state"] == "cooldown"


def test_vertex_source_answers_through_translation(store):
    vertex = store.save_model({"provider": "vertex", "name": "V", "model": "gemini-3.5-flash-lite", "add_keys": [KEY_V]})
    store.save_routing({"default": [{"source": vertex["id"], "model": "gemini-3.8-flash"}]})
    answer = {"candidates": [{"content": {"role": "model", "parts": [{"text": "好"}]}, "finishReason": "STOP"}],
              "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2}}
    router, calls, _ = make_router(store, lambda r: httpx.Response(200, json=answer))
    status, payload, _ = router.complete("default", BODY)
    assert status == 200 and payload["choices"][0]["message"]["content"] == "好"
    assert "gemini-3.8-flash" in str(calls[0].url)


def test_http_layer_requires_token_routes_by_path_and_streams(store, pair):
    router, calls, _ = make_router(store, lambda r: httpx.Response(200, json=reply("流式")))
    client = Client(router._wsgi)
    auth = {"Authorization": f"Bearer {router.token}"}
    assert client.post("/v1/chat/completions", json=BODY).status_code == 401
    assert client.post("/r/nowhere/v1/chat/completions", json=BODY, headers=auth).status_code == 404
    ok = client.post("/r/simulation/v1/chat/completions", json=BODY, headers=auth)
    assert ok.status_code == 200 and ok.json["choices"][0]["message"]["content"] == "流式"
    stream = client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=auth)
    assert stream.headers["Content-Type"].startswith("text/event-stream")
    assert "流式" in stream.get_data(as_text=True) and stream.get_data(as_text=True).endswith("data: [DONE]\n\n")
    assert "stream" not in json.loads(calls[-1].content)  # upstream is always asked for one whole answer
    models = client.get("/r/chat/v1/models", headers=auth).json
    assert [item["id"] for item in models["data"]] == ["p-model", "b-model"]


def test_identity_is_reused_across_restarts(tmp_path, store, pair):
    state_file = tmp_path / "router.json"
    first = ModelRouter(state_file=state_file)
    first.start()
    try:
        token, port = first.token, first.port
    finally:
        first.stop()
    second = ModelRouter(state_file=state_file)
    second.start()
    try:
        assert second.token == token and second.port == port
    finally:
        second.stop()


def test_a_taken_port_is_replaced_instead_of_ending_the_studio(tmp_path):
    state_file = tmp_path / "router.json"
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        taken = other.getsockname()[1]
        state_file.write_text(json.dumps({"token": "t" * 40, "port": taken}), encoding="utf-8")
        router = ModelRouter(state_file=state_file)
        router.start()
        try:
            assert router.port != taken and router.token == "t" * 40
            assert json.loads(state_file.read_text(encoding="utf-8"))["port"] == router.port
        finally:
            router.stop()


def test_changed_source_starts_with_a_clean_record_but_unchanged_keeps_its_pause(store, pair):
    primary, _ = pair
    router, _, _ = make_router(store, lambda r: httpx.Response(500 if host(r) == "primary" else 200, json=reply()))
    router.complete("default", BODY)
    router.sync_from_store(store)  # nothing changed
    assert next(i for i in router.health()["sources"] if i["name"] == "Primary")["state"] == "paused"
    store.save_model({"id": primary["id"], "key": "sk-fixture-new-key-never-real-4444"})
    router.sync_from_store(store)  # new key: give it a fresh chance at once
    assert next(i for i in router.health()["sources"] if i["name"] == "Primary")["state"] == "ok"


# ---------------------------------------------------------------- Studio API + engine

@pytest.fixture
def studio(tmp_path, store, monkeypatch):
    import threading
    import types
    from local_studio import server
    from local_studio.engine import EngineManager
    monkeypatch.setattr("local_studio.config_store.ConfigStore", lambda root: store)
    engine = EngineManager(tmp_path, store, port=1)
    monkeypatch.setattr(engine, "status", lambda: {"state": "stopped", "healthy": False, "owned": False, "busy": False})
    app = server.create_app(root=tmp_path, store=store, engine=engine)
    yield types.SimpleNamespace(store=store, engine=engine, client=app.test_client())
    if engine.router is not None:
        engine.router.stop()


def studio_api(env, path, method="GET", body=None):
    return env.client.open(path, method=method, base_url="http://127.0.0.1:3888",
                           headers={"X-MiroFish-Studio": "1"}, json=body)


def test_studio_routing_endpoint_applies_live_and_status_shows_router_health(studio, pair):
    primary, backup = pair
    response = studio_api(studio, "/studio-api/routing", "POST",
                          {"default": [{"source": backup["id"]}, {"source": primary["id"]}],
                           "simulation": [{"source": primary["id"], "model": "p-sim"}]})
    assert response.status_code == 200
    assert response.get_json()["data"]["tasks"]["simulation"] == [{"source": primary["id"], "model": "p-sim"}]
    router = studio.engine.router
    assert router is not None and router.running  # synced at once, no engine restart
    assert [entry["source"] for entry in router._chains["default"]] == [backup["id"], primary["id"]]
    assert router._chains["simulation"] == [{"source": primary["id"], "model": "p-sim"}]
    status = studio_api(studio, "/studio-api/status").get_json()["data"]
    assert {item["name"] for item in status["router"]["sources"]} == {"Primary", "Backup"}
    text = studio_api(studio, "/studio-api/status").get_data(as_text=True)
    assert KEY_P not in text and KEY_B not in text and router.token not in text
    bad = studio_api(studio, "/studio-api/routing", "POST", {"default": [{"source": "missing"}]})
    assert bad.status_code == 400 and "不存在" in bad.get_json()["error"]


def test_engine_refuses_to_start_without_a_usable_default_order(studio, monkeypatch):
    from local_studio.engine import EngineError
    zep = studio.store.save_zep({"name": "Z", "key": "zep-fixture-key"})
    studio.store.activate_zep(zep["id"])
    monkeypatch.setattr(studio.engine, "_port_in_use", lambda: False)
    monkeypatch.setattr(studio.engine, "_owned_process", lambda: None)
    with pytest.raises(EngineError, match="默认顺序"):
        studio.engine.start()
