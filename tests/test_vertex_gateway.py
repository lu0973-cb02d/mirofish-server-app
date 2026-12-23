"""Vertex AI gateway + Vertex config tests. Fake httpx transports only; no real network."""

from __future__ import annotations

import base64
import json
import logging
import types

import httpx
import pytest
from werkzeug.test import Client

from local_studio import connectivity, server, vertex_gateway
from local_studio.config_store import ConfigError, ConfigStore, VERTEX_BASE_URL
from local_studio.vertex_gateway import (KeyPool, SignatureCache, VertexGateway, sanitize_schema,
                                         translate_request, translate_response, vertex_url)

KEY_A = "AQ.fixture-vertex-key-A-never-real-1111"
KEY_B = "AQ.fixture-vertex-key-B-never-real-2222"
KEY_C = "AQ.fixture-vertex-key-C-never-real-3333"
HEADERS = {"X-MiroFish-Studio": "1"}


class FixtureCodec:
    def encrypt(self, plaintext):
        return "fixture:" + base64.b64encode(plaintext.encode()).decode()

    def decrypt(self, ciphertext):
        return base64.b64decode(ciphertext.split(":", 1)[1]).decode()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def ok_reply(text="好的", **extra):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3, "totalTokenCount": 10},
            **extra}


def error_reply(code, status, message="boom", reason=None):
    error = {"code": code, "message": message, "status": status}
    if reason:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    return {"error": error}


def make_gateway(handler, keys=(KEY_A, KEY_B), clock=None, **settings):
    clock = clock or Clock()
    calls = []

    def wrapper(request):
        calls.append(request)
        return handler(request)

    gateway = VertexGateway(transport=httpx.MockTransport(wrapper), clock=clock, sleep=clock.sleep)
    gateway.configure(keys=[{"id": f"k{i}", "key": key} for i, key in enumerate(keys)],
                      model=settings.get("model", "gemini-2.5-flash"),
                      project=settings.get("project", ""), location=settings.get("location", "global"))
    return gateway, calls, clock


CHAT = {"model": "gemini-2.5-flash", "messages": [{"role": "user", "content": "你好"}]}


# ------------------------------------------------------------- translation

def test_messages_system_roles_and_content_arrays():
    body = translate_request({"messages": [
        {"role": "system", "content": "规则一"},
        {"role": "system", "content": [{"type": "text", "text": "规则二"}]},
        {"role": "user", "content": [{"type": "text", "text": "问"}, {"type": "text", "text": "题"}]},
        {"role": "assistant", "content": "答"},
        {"role": "user", "content": "再问"},
    ]})
    assert body["systemInstruction"] == {"parts": [{"text": "规则一\n\n规则二"}]}
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][0]["parts"] == [{"text": "问题"}]
    assert body["contents"][1]["parts"] == [{"text": "答"}]


def test_multiple_tool_calls_and_adjacent_tool_results_merge():
    messages = [
        {"role": "user", "content": "查两个城市"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "weather", "arguments": '{"city":"北京"}'}},
            {"id": "call_2", "type": "function", "function": {"name": "weather", "arguments": '{"city":"上海"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": '{"temp": 20}'},
        {"role": "tool", "tool_call_id": "call_2", "content": "晴"},
        {"role": "user", "content": "谢谢"},
    ]
    contents = translate_request({"messages": messages})["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user", "user"]
    assert contents[1]["parts"] == [
        {"functionCall": {"name": "weather", "args": {"city": "北京"}}},
        {"functionCall": {"name": "weather", "args": {"city": "上海"}}}]
    merged = contents[2]["parts"]
    assert merged == [{"functionResponse": {"name": "weather", "response": {"temp": 20}}},
                      {"functionResponse": {"name": "weather", "response": {"content": "晴"}}}]
    assert contents[3]["parts"] == [{"text": "谢谢"}]


def test_thought_signature_round_trip_and_lru_bound():
    signatures = SignatureCache(size=3)
    reply = {"candidates": [{"content": {"parts": [
        {"functionCall": {"name": "act", "args": {"x": 1}}, "thoughtSignature": "SIG-1"},
        {"functionCall": {"name": "act2", "args": {}}}]}, "finishReason": "STOP"}]}
    completion = translate_response(reply, "gemini-3-pro-preview", signatures)
    first, second = completion["choices"][0]["message"]["tool_calls"]
    assert first["id"].startswith("call_") and first["type"] == "function"
    assert json.loads(first["function"]["arguments"]) == {"x": 1}
    assert signatures.get(first["id"]) == "SIG-1" and signatures.get(second["id"]) is None
    follow_up = translate_request({"messages": [
        {"role": "assistant", "tool_calls": [first, second]},
        {"role": "tool", "tool_call_id": first["id"], "content": "ok"}]}, signatures)
    parts = follow_up["contents"][0]["parts"]
    assert parts[0]["thoughtSignature"] == "SIG-1"
    assert "thoughtSignature" not in parts[1]
    for index in range(5):
        signatures.put(f"c{index}", f"s{index}")
    assert len(signatures) == 3 and signatures.get(first["id"]) is None


def test_schema_sanitising_removes_unsupported_keys_recursively():
    schema = {
        "$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
        "additionalProperties": False, "strict": True,
        "$defs": {"Mood": {"type": "string", "enum": ["happy", "sad"], "default": "happy"}},
        "properties": {
            "default": {"type": "string", "description": "属性名恰好叫 default", "default": "x"},
            "mood": {"$ref": "#/$defs/Mood"},
            "tags": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                 "properties": {"n": {"type": ["integer", "null"], "default": 1}}}},
            "either": {"anyOf": [{"type": "string", "default": "a"}, {"type": "null"}]},
            "free": {"type": "object", "additionalProperties": True},
        },
        "required": ["default", "ghost"]}
    cleaned = sanitize_schema(schema)
    text = json.dumps(cleaned)
    for banned in ("$schema", "additionalProperties", "strict", "$defs", "definitions", '"default": "'):
        assert banned not in text
    assert set(cleaned["properties"]) == {"default", "mood", "tags", "either", "free"}
    assert cleaned["required"] == ["default"]
    assert cleaned["properties"]["mood"] == {"type": "string", "enum": ["happy", "sad"]}
    assert cleaned["properties"]["tags"]["items"]["properties"]["n"] == {"type": "integer", "nullable": True}
    assert cleaned["properties"]["either"] == {"type": "string", "nullable": True}
    assert "type" not in cleaned["properties"]["free"]


def test_tools_and_tool_choice_mapping():
    tool = {"type": "function", "function": {"name": "pick", "description": "选择",
            "parameters": {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}}}
    empty = {"type": "function", "function": {"name": "noop", "parameters": {"type": "object", "properties": {}}}}
    body = translate_request({"messages": [{"role": "user", "content": "x"}], "tools": [tool, empty]})
    declarations = body["tools"][0]["functionDeclarations"]
    assert declarations[0]["name"] == "pick" and declarations[0]["parameters"]["required"] == ["a"]
    assert "parameters" not in declarations[1]
    expected = {"none": {"mode": "NONE"}, "auto": {"mode": "AUTO"}, "required": {"mode": "ANY"},
                (("function", "pick"),): {"mode": "ANY", "allowedFunctionNames": ["pick"]}}
    for choice, config in expected.items():
        value = dict(choice) if isinstance(choice, tuple) else choice
        if isinstance(choice, tuple):
            value = {"type": "function", "function": {"name": "pick"}}
        result = translate_request({"messages": [{"role": "user", "content": "x"}], "tools": [tool],
                                    "tool_choice": value})
        assert result["toolConfig"] == {"functionCallingConfig": config}


def test_generation_config_json_object_and_ignored_params():
    body = translate_request({"messages": [{"role": "user", "content": "x"}],
                              "response_format": {"type": "json_object"}, "temperature": 0.3,
                              "top_p": 0.9, "max_completion_tokens": 128, "stop": "END",
                              "n": 3, "presence_penalty": 1, "frequency_penalty": 1, "seed": 4})
    assert body["generationConfig"] == {"temperature": 0.3, "topP": 0.9, "maxOutputTokens": 128,
                                        "stopSequences": ["END"], "responseMimeType": "application/json"}
    assert translate_request({"messages": [{"role": "user", "content": "x"}], "max_tokens": 9,
                              "stop": ["a", "b"]})["generationConfig"] == {
        "maxOutputTokens": 9, "stopSequences": ["a", "b"]}


@pytest.mark.parametrize(("reason", "calls", "expected"), [
    ("STOP", False, "stop"), ("MAX_TOKENS", False, "length"), ("SAFETY", False, "content_filter"),
    ("RECITATION", False, "content_filter"), ("BLOCKLIST", False, "content_filter"),
    ("PROHIBITED_CONTENT", False, "content_filter"), ("SPII", False, "content_filter"),
    ("OTHER", False, "stop"), (None, False, "stop"), ("STOP", True, "tool_calls"),
])
def test_finish_reason_mapping(reason, calls, expected):
    parts = [{"text": "t"}]
    if calls:
        parts = [{"functionCall": {"name": "f", "args": {}}}]
    data = {"candidates": [{"content": {"parts": parts}, "finishReason": reason}]}
    assert translate_response(data, "m")["choices"][0]["finish_reason"] == expected


def test_response_text_skips_thoughts_and_maps_usage_and_blocked():
    data = ok_reply()
    data["candidates"][0]["content"]["parts"] = [{"text": "想", "thought": True}, {"text": "答"}, {"text": "案"}]
    completion = translate_response(data, "gemini-2.5-pro")
    assert completion["choices"][0]["message"] == {"role": "assistant", "content": "答案"}
    assert completion["usage"] == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    blocked = translate_response({"promptFeedback": {"blockReason": "SAFETY"}}, "m")
    assert blocked["choices"][0]["finish_reason"] == "content_filter"
    assert blocked["choices"][0]["message"]["content"] == ""


def test_vertex_url_forms_and_key_not_in_url():
    assert vertex_url("gemini-2.5-flash") == (
        "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash:generateContent")
    assert vertex_url("m", "proj", "global") == (
        "https://aiplatform.googleapis.com/v1/projects/proj/locations/global/publishers/google/models/m:generateContent")
    assert vertex_url("m", "proj", "us-central1").startswith(
        "https://us-central1-aiplatform.googleapis.com/v1/projects/proj/locations/us-central1/")


# ------------------------------------------------------------- gateway / pool

def test_success_sends_key_in_header_and_translates():
    gateway, calls, _ = make_gateway(lambda request: httpx.Response(200, json=ok_reply()))
    status, payload = gateway.complete(CHAT)
    assert status == 200 and payload["choices"][0]["message"]["content"] == "好的"
    request = calls[0]
    assert request.headers["x-goog-api-key"] in {KEY_A, KEY_B}
    assert KEY_A not in str(request.url) and KEY_B not in str(request.url)
    assert request.url.path.endswith("/v1/publishers/google/models/gemini-2.5-flash:generateContent")
    assert json.loads(request.content)["contents"][0]["parts"][0]["text"] == "你好"


def test_429_cools_key_and_retries_with_next_key():
    def handler(request):
        if request.headers["x-goog-api-key"] == KEY_A:
            return httpx.Response(429, json=error_reply(429, "RESOURCE_EXHAUSTED"), headers={"Retry-After": "30"})
        return httpx.Response(200, json=ok_reply("来自B"))
    gateway, calls, clock = make_gateway(handler)
    status, payload = gateway.complete(CHAT)
    assert status == 200 and payload["choices"][0]["message"]["content"] == "来自B"
    assert [c.headers["x-goog-api-key"] for c in calls] == [KEY_A, KEY_B]
    first = gateway.health()[0]
    assert first["state"] == "cooldown" and first["cooldown_until"] == pytest.approx(clock.now + 30)
    assert first["errors"] == 1 and first["last_error"] == "429 限流"
    clock.now += 31  # cooldown elapsed: the key is usable again
    assert gateway.health()[0]["state"] == "ok"


def test_repeated_429_doubles_cooldown_up_to_five_minutes():
    clock = Clock()
    pool = KeyPool(clock=clock, sleep=clock.sleep)
    pool.configure([{"id": "a", "key": KEY_A}])
    delays = []
    for _ in range(7):
        key = pool.acquire()
        pool.rate_limited(key, 429, None)
        pool.release(key)
        delays.append(pool.health()[0]["cooldown_until"] - clock.now)
        clock.now += delays[-1] + 1
    assert delays == [10, 20, 40, 80, 160, 300, 300]
    key = pool.acquire()
    pool.success(key)
    pool.release(key)
    pool.rate_limited(pool.acquire(), 429, None)
    assert pool.health()[0]["cooldown_until"] - clock.now == 10


def test_403_marks_key_bad_for_30_minutes_and_switches():
    def handler(request):
        if request.headers["x-goog-api-key"] == KEY_A:
            return httpx.Response(403, json=error_reply(403, "PERMISSION_DENIED"))
        return httpx.Response(200, json=ok_reply())
    gateway, calls, clock = make_gateway(handler)
    assert gateway.complete(CHAT)[0] == 200
    bad = gateway.health()[0]
    assert bad["state"] == "bad" and bad["cooldown_until"] == pytest.approx(clock.now + 1800)
    assert gateway.complete(CHAT)[0] == 200
    assert [c.headers["x-goog-api-key"] for c in calls].count(KEY_A) == 1  # not retried while bad


def test_invalid_key_reported_as_400_is_still_a_bad_key():
    def handler(request):
        if request.headers["x-goog-api-key"] == KEY_A:
            return httpx.Response(400, json=error_reply(400, "INVALID_ARGUMENT", "API key not valid", "API_KEY_INVALID"))
        return httpx.Response(200, json=ok_reply())
    gateway, _, _ = make_gateway(handler)
    assert gateway.complete(CHAT)[0] == 200
    assert gateway.health()[0]["state"] == "bad"


def test_5xx_and_timeouts_cool_down_15_seconds_and_switch():
    def handler(request):
        if request.headers["x-goog-api-key"] == KEY_A:
            raise httpx.ReadTimeout("slow upstream", request=request)
        return httpx.Response(200, json=ok_reply())
    gateway, _, clock = make_gateway(handler)
    assert gateway.complete(CHAT)[0] == 200
    first = gateway.health()[0]
    assert first["state"] == "cooldown" and first["cooldown_until"] == pytest.approx(clock.now + 15)
    assert first["last_error"] == "超时"
    gateway2, _, clock2 = make_gateway(lambda r: httpx.Response(503, json=error_reply(503, "UNAVAILABLE")) if
                                       r.headers["x-goog-api-key"] == KEY_A else httpx.Response(200, json=ok_reply()))
    assert gateway2.complete(CHAT)[0] == 200
    assert gateway2.health()[0]["last_error"] == "503 服务错误"


def test_400_is_returned_without_switching_keys():
    gateway, calls, _ = make_gateway(
        lambda request: httpx.Response(400, json=error_reply(400, "INVALID_ARGUMENT", "bad schema")))
    status, payload = gateway.complete(CHAT)
    assert status == 400 and "bad schema" in payload["error"]["message"]
    assert len(calls) == 1
    assert [item["state"] for item in gateway.health()] == ["ok", "ok"]


def test_all_keys_rate_limited_returns_429_and_all_bad_returns_502():
    gateway, calls, clock = make_gateway(lambda r: httpx.Response(429, json=error_reply(429, "RESOURCE_EXHAUSTED")))
    start = clock.now
    status, payload = gateway.complete(CHAT)
    # 两把 key 一起冷却 10、20、40 秒，转接层等了 70 秒、共试 8 次才放弃
    assert status == 429 and payload["error"]["type"] == "rate_limit_error" and len(calls) == 8
    assert clock.now - start == pytest.approx(70)
    status, payload = gateway.complete(CHAT)  # 下一次冷却 80 秒，超过等待上限：不再调用谷歌
    assert status == 429 and len(calls) == 8
    for text in (KEY_A, KEY_B):
        assert text not in json.dumps(payload)
    gateway, calls, _ = make_gateway(lambda r: httpx.Response(403, json=error_reply(403, "PERMISSION_DENIED")))
    assert gateway.complete(CHAT)[0] == 502
    status, payload = gateway.complete(CHAT)
    assert status == 502 and len(calls) == 2


def test_no_keys_configured_is_a_clear_502():
    gateway, calls, _ = make_gateway(lambda r: httpx.Response(200, json=ok_reply()), keys=())
    status, payload = gateway.complete(CHAT)
    assert status == 502 and calls == [] and "Vertex" in payload["error"]["message"]


def test_attempts_never_exceed_eight_upstream_calls():
    keys = [f"AQ.fixture-pool-key-{i}-never-real" for i in range(9)]
    gateway, calls, _ = make_gateway(lambda r: httpx.Response(503, json=error_reply(503, "UNAVAILABLE")), keys=keys)
    assert gateway.complete(CHAT)[0] == 502
    assert len(calls) == 8


def test_least_in_flight_key_is_chosen_and_ties_rotate():
    clock = Clock()
    pool = KeyPool(clock=clock, sleep=clock.sleep)
    pool.configure([{"id": "a", "key": KEY_A}, {"id": "b", "key": KEY_B}, {"id": "c", "key": KEY_C}])
    held = [pool.acquire(), pool.acquire(), pool.acquire()]
    assert [key.id for key in held] == ["a", "b", "c"]  # ties rotate
    pool.release(held[1])
    pool.release(held[2])
    assert pool.acquire().id == "b"  # a=1, b=0 -> b, then c (0) before a/b
    assert pool.acquire().id == "c"
    assert [item["in_flight"] for item in pool.health()] == [1, 1, 1]


def test_per_key_concurrency_cap_waits_then_gives_up():
    clock = Clock()
    pool = KeyPool(clock=clock, sleep=clock.sleep, max_concurrency=1)
    pool.configure([{"id": "a", "key": KEY_A}])
    held = pool.acquire()
    assert pool.acquire(wait=1.0) is None  # saturated: waited (fake clock), no slot
    pool.release(held)
    assert pool.acquire().id == "a"


def test_pool_reconfigure_keeps_state_of_unchanged_keys():
    clock = Clock()
    pool = KeyPool(clock=clock, sleep=clock.sleep)
    pool.configure([{"id": "a", "key": KEY_A}, {"id": "b", "key": KEY_B}])
    pool.bad(pool.acquire(), 403)
    pool.configure([{"id": "a", "key": KEY_A}, {"id": "c", "key": KEY_C}])
    states = {item["id"]: item["state"] for item in pool.health()}
    assert states == {"a": "bad", "c": "ok"}


# ------------------------------------------------------------- HTTP surface

def http(gateway, method="POST", path="/v1/chat/completions", body=None, token="__real__"):
    headers = {}
    token = gateway.token if token == "__real__" else token
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return Client(gateway._wsgi).open(path, method=method, headers=headers, json=body)


def test_token_is_required_everywhere():
    gateway, calls, _ = make_gateway(lambda r: httpx.Response(200, json=ok_reply()))
    assert len(gateway.token) == 64
    for token in (None, "wrong", gateway.token + "x", ""):
        assert http(gateway, body=CHAT, token=token).status_code == 401
        assert http(gateway, "GET", "/v1/models", token=token).status_code == 401
    assert calls == []
    assert http(gateway, body=CHAT).status_code == 200
    models = http(gateway, "GET", "/v1/models").get_json()
    assert models["data"][0]["id"] == "gemini-2.5-flash"
    assert http(gateway, "GET", "/v1/nothing").status_code == 404
    assert http(gateway, body="not an object").status_code == 400
    assert VertexGateway().token != gateway.token


def test_stream_returns_content_chunk_finish_chunk_and_done():
    gateway, _, _ = make_gateway(lambda r: httpx.Response(200, json=ok_reply("流式")))
    response = http(gateway, body={**CHAT, "stream": True})
    assert response.status_code == 200 and response.mimetype == "text/event-stream"
    events = [line for line in response.get_data(as_text=True).split("\n\n") if line]
    assert events[-1] == "data: [DONE]" and len(events) == 3
    first, last = (json.loads(events[0][6:]), json.loads(events[1][6:]))
    assert first["object"] == "chat.completion.chunk"
    assert first["choices"][0]["delta"] == {"role": "assistant", "content": "流式"}
    assert first["choices"][0]["finish_reason"] is None
    assert last["choices"][0]["delta"] == {} and last["choices"][0]["finish_reason"] == "stop"


def test_stream_with_tool_calls_uses_tool_calls_delta():
    reply = {"candidates": [{"content": {"parts": [{"functionCall": {"name": "go", "args": {"a": 1}}}]},
                             "finishReason": "STOP"}]}
    gateway, _, _ = make_gateway(lambda r: httpx.Response(200, json=reply))
    events = http(gateway, body={**CHAT, "stream": True}).get_data(as_text=True).split("\n\n")
    first = json.loads(events[0][6:])["choices"][0]["delta"]
    assert first["tool_calls"][0]["index"] == 0 and first["tool_calls"][0]["function"]["name"] == "go"
    assert "content" not in first
    assert json.loads(events[1][6:])["choices"][0]["finish_reason"] == "tool_calls"


def test_logs_errors_and_health_never_contain_keys(caplog):
    def handler(request):
        key = request.headers["x-goog-api-key"]
        if key == KEY_A:
            return httpx.Response(403, json=error_reply(403, "PERMISSION_DENIED", f"denied for {key}"))
        return httpx.Response(400, json=error_reply(400, "INVALID_ARGUMENT", f"bad request with {key}"))
    gateway, _, _ = make_gateway(handler)
    with caplog.at_level(logging.DEBUG, logger="studio.vertex"):
        status, payload = gateway.complete(CHAT)
    combined = caplog.text + json.dumps(payload) + json.dumps(gateway.health())
    for secret in (KEY_A, KEY_B, gateway.token):
        assert secret not in combined
    assert status == 400 and "k0" in caplog.text  # key ids are fine


# ------------------------------------------------------------- config store

@pytest.fixture
def store(tmp_path):
    return ConfigStore(tmp_path, codec=FixtureCodec())


def vertex_payload(**overrides):
    return {"name": "Vertex", "provider": "vertex", "model": "gemini-2.5-flash",
            "add_keys": [KEY_A, KEY_B], **overrides}


def test_vertex_save_public_shape_and_no_plaintext(store):
    saved = store.save_model(vertex_payload(vertex_project="my-project", vertex_location="us-central1"))
    assert saved["provider"] == "vertex" and saved["base_url"] == VERTEX_BASE_URL
    assert saved["vertex_project"] == "my-project" and saved["vertex_location"] == "us-central1"
    assert [k["key_hint"] for k in saved["keys"]] == ["••••1111", "••••2222"]
    assert all(set(k) == {"id", "key_hint", "enabled"} for k in saved["keys"])
    assert saved["has_key"] is True and saved["key_hint"] == "••••1111"
    exposed = json.dumps([saved, store.public()], ensure_ascii=False)
    persisted = store.path.read_text(encoding="utf-8")
    for secret in (KEY_A, KEY_B):
        assert secret not in exposed and secret not in persisted
    assert "key_enc" not in exposed and "fixture:" not in exposed
    assert set(store.vertex_runtime(saved["id"])) >= {"model", "project", "location", "keys"}
    assert [k["key"] for k in store.vertex_runtime(saved["id"])["keys"]] == [KEY_A, KEY_B]


def test_vertex_defaults_and_openai_public_has_provider(store):
    saved = store.save_model({"name": "V", "provider": "vertex", "model": "gemini-3-pro-preview"})
    assert saved["vertex_location"] == "global" and saved["vertex_project"] == "" and saved["keys"] == []
    assert saved["has_key"] is False and saved["key_hint"] == ""
    plain = store.save_model({"name": "O", "base_url": "https://example.invalid/v1", "model": "m", "key": "k" * 12})
    assert plain["provider"] == "openai"
    assert "provider" not in json.loads(store.path.read_text(encoding="utf-8"))["models"][1]


def test_vertex_add_keys_dedupe_remove_and_toggle(store):
    saved = store.save_model(vertex_payload(add_keys=[KEY_A, KEY_A, KEY_B]))
    assert len(saved["keys"]) == 2
    again = store.save_model({"id": saved["id"], "add_keys": [KEY_B, KEY_C]})
    assert [k["key_hint"] for k in again["keys"]] == ["••••1111", "••••2222", "••••3333"]
    kept = store.save_model({"id": saved["id"], "name": "改名"})  # no key fields: keep keys
    assert len(kept["keys"]) == 3
    first, second, third = [k["id"] for k in kept["keys"]]
    toggled = store.save_model({"id": saved["id"], "key_enabled": {second: False}, "remove_key_ids": [first]})
    assert [(k["id"], k["enabled"]) for k in toggled["keys"]] == [(second, False), (third, True)]
    assert toggled["key_hint"] == "••••2222" and toggled["has_key"] is True
    assert [k["key"] for k in store.vertex_runtime(saved["id"])["keys"]] == [KEY_C]  # only enabled
    only_disabled = store.save_model({"id": saved["id"], "remove_key_ids": [third]})
    assert only_disabled["has_key"] is False
    with pytest.raises(ConfigError):
        store.activate_model(saved["id"])
    with pytest.raises(ConfigError):
        store.save_model({"id": saved["id"], "key_enabled": {second: "yes"}})


@pytest.mark.parametrize("model", ["gpt-4o", "", "gemini", "Gemini-2.5", "gemini-2.5/flash", "gemini-x y"])
def test_vertex_rejects_non_gemini_models(store, model):
    with pytest.raises(ConfigError, match="Vertex 只能使用 Gemini 系列模型。"):
        store.save_model(vertex_payload(model=model))
    assert store.public()["models"] == []


def test_vertex_forces_base_url_and_cannot_switch_provider(store):
    saved = store.save_model(vertex_payload(base_url="https://evil.invalid/v1"))
    assert saved["base_url"] == VERTEX_BASE_URL
    with pytest.raises(ConfigError):
        store.save_model({"id": saved["id"], "provider": "openai"})
    with pytest.raises(ConfigError):
        store.save_model(vertex_payload(vertex_project="bad project!"))


def test_vertex_key_and_setting_changes_reach_the_router_without_an_engine_apply(store):
    saved = store.save_model(vertex_payload())
    store.activate_model(saved["id"])
    base = store.runtime_revision()
    first = saved["keys"][0]["id"]
    store.save_model({"id": saved["id"], "key_enabled": {first: False}})
    after_toggle = store.runtime_revision()
    store.save_model({"id": saved["id"], "add_keys": [KEY_C]})
    after_add = store.runtime_revision()
    store.save_model({"id": saved["id"], "vertex_project": "p1"})
    after_project = store.runtime_revision()
    # The engine only knows the model router: these changes are live, no engine apply needed.
    assert len({base, after_toggle, after_add, after_project}) == 1
    source = store.router_runtime()["sources"][saved["id"]]
    assert source["project"] == "p1" and len(source["keys"]) == 2  # first key switched off, KEY_C added


def test_runtime_selection_and_active_vertex_use_first_enabled_key(store):
    saved = store.save_model(vertex_payload())
    store.save_model({"id": saved["id"], "key_enabled": {saved["keys"][0]["id"]: False}})
    zep = store.save_zep({"name": "z", "key": "zep-fixture-key-9999"})
    store.activate_model(saved["id"])
    store.activate_zep(zep["id"])
    selection = store.runtime_selection()["model"]
    assert selection["provider"] == "vertex" and selection["key"] == KEY_B
    active = store.active_vertex()
    assert [k["key"] for k in active["keys"]] == [KEY_B]
    assert store.vertex_runtime("missing") is None


def test_legacy_config_without_provider_still_loads(store):
    store.save_model({"name": "旧", "base_url": "https://example.invalid/v1", "model": "chat", "key": "legacykey1234"})
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert "provider" not in raw["models"][0]
    public = store.public()["models"][0]
    assert public["provider"] == "openai" and public["has_key"] and public["key_hint"] == "••••1234"
    assert store.runtime_model(raw["models"][0]["id"])["key"] == "legacykey1234"
    assert store.vertex_runtime(raw["models"][0]["id"]) is None


def test_load_rejects_malformed_or_plaintext_vertex_entries(store):
    saved = store.save_model(vertex_payload())
    original = json.loads(store.path.read_text(encoding="utf-8"))

    def corrupt(edit):
        data = json.loads(json.dumps(original))
        edit(data["models"][0])
        store.path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ConfigError):
            store.public()

    corrupt(lambda m: m["keys"][0].update(key="plaintext-leak"))
    corrupt(lambda m: m["keys"][0].update(enabled="yes"))
    corrupt(lambda m: m["keys"][0].update(key_hint="1111"))
    corrupt(lambda m: m["keys"][1].update(id=m["keys"][0]["id"]))
    corrupt(lambda m: m.update(keys="nope"))
    corrupt(lambda m: m.update(model="gpt-4o"))
    corrupt(lambda m: m.update(provider="other"))
    corrupt(lambda m: m.update(base_url="https://example.invalid/v1"))
    corrupt(lambda m: m.update(key_enc="fixture:other"))
    store.path.write_text(json.dumps(original), encoding="utf-8")
    assert store.public()["models"][0]["id"] == saved["id"]


# ------------------------------------------------------------- connectivity / server

def test_connectivity_vertex_discover_is_static_and_test_reports_per_key(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("no real network")
    monkeypatch.setattr(connectivity, "_request_json", forbidden)
    discovered = connectivity.discover_vertex_models()
    assert discovered["ok"] and "gemini-3.8-flash" in discovered["models"]

    seen = []

    def fake_post(url, key, payload):
        seen.append((url, key, payload))
        if key == KEY_B:
            return 429, error_reply(429, "RESOURCE_EXHAUSTED")
        return 200, ok_reply()
    monkeypatch.setattr(connectivity, "_vertex_post", fake_post)
    result = connectivity.test_vertex({"model": "gemini-2.5-flash", "vertex_project": "", "vertex_location": "global",
                                       "keys": [{"id": "k1", "key": KEY_A, "key_hint": "••••1111"},
                                                {"id": "k2", "key": KEY_B, "key_hint": "••••2222"}]})
    assert [(r["id"], r["ok"], r["status"]) for r in result["results"]] == [("k1", True, 200), ("k2", False, 429)]
    assert all(set(r) >= {"id", "key_hint", "ok", "status", "message"} for r in result["results"])
    assert result["ok"] is False and "1/2" in result["message"]
    assert seen[0][2]["generationConfig"]["maxOutputTokens"] <= 16 and KEY_A not in seen[0][0]
    assert KEY_A not in json.dumps(result) and KEY_B not in json.dumps(result)
    bad = connectivity.test_vertex({"model": "gpt-4o", "keys": [{"id": "x", "key": KEY_A}]})
    assert bad["ok"] is False and bad["results"] == []


class VertexFakeEngine:
    def __init__(self, store):
        self.store, self.lock = store, __import__("threading").RLock()
        self.gateway = types.SimpleNamespace(token="fake-gateway-token-" + "z" * 40)
        self.synced = 0

    def status(self):
        return {"state": "stopped", "healthy": False, "owned": False, "busy": False}

    def ensure_idle(self):
        pass

    def model_snapshot(self):
        return self.store.runtime_model()

    def apply_config(self):
        pass

    def sync_vertex_gateway(self):
        self.synced += 1

    def vertex_health(self):
        return [{"id": "k", "key_hint": "••••1111", "state": "ok", "cooldown_until": 0, "in_flight": 0,
                 "requests": 0, "errors": 0, "last_error": ""}]


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    store = ConfigStore(tmp_path, codec=FixtureCodec())
    monkeypatch.setattr("local_studio.config_store.ConfigStore", lambda root: store)
    engine = VertexFakeEngine(store)
    app = server.create_app(root=tmp_path, store=store, engine=engine)
    monkeypatch.setattr(connectivity, "_request_json",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no real network")))
    return types.SimpleNamespace(store=store, engine=engine, client=app.test_client())


def api(env, path, method="GET", body=None):
    return env.client.open(path, method=method, base_url="http://127.0.0.1:3888", headers=HEADERS, json=body)


def test_server_vertex_save_discover_test_and_status(app_client, monkeypatch):
    app_client.store.save_model({"name": "first", "base_url": "https://example.invalid/v1", "model": "m",
                                 "key": "first-fixture-key"})
    saved = api(app_client, "/studio-api/models", "POST", vertex_payload()).get_json()["data"]
    assert saved["provider"] == "vertex" and len(saved["keys"]) == 2
    assert app_client.engine.synced >= 1
    discovered = api(app_client, "/studio-api/models/discover", "POST", {"id": saved["id"]}).get_json()["data"]
    assert discovered["ok"] and "gemini-3.8-flash" in discovered["models"]
    discovered_draft = api(app_client, "/studio-api/models/discover", "POST", {"provider": "vertex"}).get_json()["data"]
    assert discovered_draft["models"] == discovered["models"]

    posted = []

    def fake_post(url, key, payload):
        posted.append(key)
        return (403, error_reply(403, "PERMISSION_DENIED")) if key == KEY_C else (200, ok_reply())
    monkeypatch.setattr(connectivity, "_vertex_post", fake_post)
    tested = api(app_client, "/studio-api/models/test", "POST",
                 {"id": saved["id"], "add_keys": [KEY_C, KEY_A]}).get_json()["data"]
    assert posted == [KEY_A, KEY_B, KEY_C]  # saved enabled keys + the unsaved one, deduplicated
    assert [r["ok"] for r in tested["results"]] == [True, True, False]
    assert tested["results"][2]["id"].startswith("draft_") and tested["results"][2]["key_hint"] == "••••3333"
    assert KEY_C not in json.dumps(tested)  # unsaved key is never persisted either
    assert len(app_client.store.public()["models"][1]["keys"]) == 2
    only = api(app_client, "/studio-api/models/test", "POST",
               {"id": saved["id"], "key_ids": [saved["keys"][1]["id"]]}).get_json()["data"]
    assert [r["id"] for r in only["results"]] == [saved["keys"][1]["id"]]

    status = api(app_client, "/studio-api/status").get_json()["data"]
    assert status["vertex_pool"] is None
    api(app_client, f"/studio-api/models/{saved['id']}/activate", "POST", {})
    status = api(app_client, "/studio-api/status").get_json()["data"]
    assert status["vertex_pool"][0]["key_hint"] == "••••1111"
    assert status["active_model"]["provider"] == "vertex"
    config = api(app_client, "/studio-api/config")
    assert KEY_A not in config.get_data(as_text=True)


def test_server_redacts_gateway_token_in_responses(app_client):
    token = app_client.engine.gateway.token
    response = api(app_client, "/studio-api/models", "POST",
                   {"name": f"带令牌 {token}", "base_url": "https://example.invalid/v1", "model": "m"})
    assert token not in response.get_data(as_text=True)


# ---- 模型列表：先从谷歌获取，失败再用内置列表 ----
def test_discover_vertex_upstream_first(monkeypatch):
    from local_studio import connectivity
    calls = []
    def fake_get(url, key, params):
        calls.append((url, key, dict(params)))
        if not params.get("pageToken"):
            return 200, {"publisherModels": [{"name": "publishers/google/models/gemini-2.5-flash"},
                                             {"name": "publishers/google/models/imagen-4"}], "nextPageToken": "p2"}
        return 200, {"publisherModels": [{"name": "publishers/google/models/gemini-3-pro-preview"}]}
    monkeypatch.setattr(connectivity, "_vertex_get", fake_get)
    r = connectivity.discover_vertex_models(["fixture-vertex-key-aaaa"])
    assert r["source"] == "upstream"
    assert r["models"] == ["gemini-3-pro-preview", "gemini-2.5-flash"]
    assert len(calls) == 2 and "fixture-vertex-key" not in calls[0][0]
    assert "fixture-vertex-key" not in str(r)


def test_discover_vertex_falls_back_when_refused(monkeypatch):
    from local_studio import connectivity
    monkeypatch.setattr(connectivity, "_vertex_get", lambda *a: (401, {"error": {"message": "API keys are not supported"}}))
    r = connectivity.discover_vertex_models(["fixture-vertex-key-bbbb"])
    assert r["source"] == "builtin" and r["models"] == list(connectivity.VERTEX_MODEL_CANDIDATES)
    assert "401" in r["message"] and "fixture-vertex-key" not in str(r)


def test_discover_vertex_without_keys_makes_no_request(monkeypatch):
    from local_studio import connectivity
    monkeypatch.setattr(connectivity, "_vertex_get", lambda *a: (_ for _ in ()).throw(AssertionError("no network")))
    r = connectivity.discover_vertex_models([])
    assert r["source"] == "builtin"


def test_discover_vertex_hides_non_chat_models(monkeypatch):
    from local_studio import connectivity
    names = ["gemini-4-argon", "gemini-3.8-flash", "gemini-3.8-flash-tts", "gemini-3-pro-image", "gemini-3.8-live",
             "gemini-embedding-2", "gemini-omni-1.2-flash", "gemini-4-argon-cyber-permissive", "gemini-nano-banana-2.1",
             "gemini-robotics-er-2-preview", "gemini-3.5-transcribe", "imagen-4"]
    monkeypatch.setattr(connectivity, "_vertex_get", lambda *a: (200, {"publisherModels": [
        {"name": "publishers/google/models/" + n} for n in names]}))
    r = connectivity.discover_vertex_models(["fixture-vertex-key-cccc"])
    assert r["source"] == "upstream" and r["models"] == ["gemini-4-argon", "gemini-3.8-flash"]


def test_builtin_vertex_list_is_current_chat_models():
    from local_studio.config_store import VERTEX_MODEL_CANDIDATES, VERTEX_NON_CHAT
    assert "gemini-3.8-flash" in VERTEX_MODEL_CANDIDATES
    assert not any(m.startswith("gemini-2.5") for m in VERTEX_MODEL_CANDIDATES)  # retired on Vertex 2026-10-20
    assert not any(VERTEX_NON_CHAT.search(m) for m in VERTEX_MODEL_CANDIDATES)


# ------------------------------------------------------------- 限流时等待重试
def test_all_keys_cooling_waits_for_the_first_key_then_succeeds():
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] <= 3:   # 三把 key 先后被限流
            return httpx.Response(429, json=error_reply(429, "RESOURCE_EXHAUSTED"))
        return httpx.Response(200, json=ok_reply("恢复了"))
    gateway, calls, clock = make_gateway(handler, keys=(KEY_A, KEY_B, KEY_C))
    start = clock.now
    status, payload = gateway.complete(CHAT)
    assert status == 200 and payload["choices"][0]["message"]["content"] == "恢复了"
    assert len(calls) == 4 and clock.now - start == pytest.approx(10)   # 等了最早恢复的一把


def test_google_retry_info_sets_the_cooldown():
    body = error_reply(429, "RESOURCE_EXHAUSTED")
    body["error"]["details"] = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]
    gateway, _, clock = make_gateway(
        lambda r: httpx.Response(429, json=body) if r.headers["x-goog-api-key"] == KEY_A
        else httpx.Response(200, json=ok_reply()))
    assert gateway.complete(CHAT)[0] == 200
    assert gateway.health()[0]["cooldown_until"] == pytest.approx(clock.now + 7)
    assert vertex_gateway._retry_after({}, {"error": {"details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": {"seconds": 3, "nanos": 500000000}}]}}) == 3.5
    assert vertex_gateway._retry_after({"retry-after": "12"}, body) == 12


def test_final_429_tells_the_caller_when_to_retry():
    gateway, _, _ = make_gateway(lambda r: httpx.Response(429, json=error_reply(429, "RESOURCE_EXHAUSTED")))
    gateway.complete(CHAT)            # 把两把 key 都打进长冷却
    client = Client(gateway._wsgi)
    res = client.post("/v1/chat/completions", json=CHAT, headers={"Authorization": "Bearer " + gateway.token})
    assert res.status_code == 429
    assert 1 <= int(res.headers["Retry-After"]) <= 60


def test_default_per_key_concurrency_smooths_bursts():
    assert vertex_gateway.DEFAULT_MAX_CONCURRENCY == 6
