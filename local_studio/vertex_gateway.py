"""Local OpenAI-compatible gateway in front of Google Vertex AI (API-key mode).

The engine only speaks OpenAI ``chat.completions``. This module runs inside the
Studio process, listens on 127.0.0.1 with a random port and a per-start bearer
token, translates requests to Vertex ``generateContent`` and spreads them over a
pool of API keys (least in-flight first, cooldown on rate limits, quarantine of
bad keys). Key plaintext only lives in memory; logs, health and error messages
carry key ids / hints, never keys or upstream response bodies.
"""

from __future__ import annotations

import hmac
import json
import math
import logging
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable

import httpx
from werkzeug.serving import make_server
from werkzeug.wrappers import Request, Response

from .config_store import (VERTEX_BASE_URL, VERTEX_LOCATION_PATTERN, VERTEX_MODEL_PATTERN,
                           VERTEX_PROJECT_PATTERN, ConfigError, _key_hint)
from .redaction import redact_text

log = logging.getLogger("studio.vertex")

VERTEX_HOST = "aiplatform.googleapis.com"
UPSTREAM_TIMEOUT = 300.0
MAX_BODY_BYTES = 64 * 1024 * 1024
SIGNATURE_CACHE_SIZE = 5000
# 每把 key 同时在途的请求上限。推演每轮开始时一秒内会涌进几十个请求，
# 压低一点能削掉扎堆，减少触发谷歌限流（多出来的请求排队等空位）。
DEFAULT_MAX_CONCURRENCY = 6
MAX_ATTEMPTS = 8
# 谷歌没给重试时间时的冷却：10 秒起，连续限流翻倍，最长 5 分钟。
RATE_COOLDOWN_BASE = 10.0
RATE_COOLDOWN_MAX = 300.0
# 所有 key 都在冷却时，请求先在转接层里等最早恢复的 key，最多等这么久。
# 推演用的模型客户端默认 180 秒超时，留出调用谷歌本身的时间。
RATE_WAIT_MAX = 75.0
BAD_KEY_QUARANTINE = 1800.0
SERVER_ERROR_COOLDOWN = 15.0
SLOT_WAIT_SECONDS = 60.0

# ---------------------------------------------------------------- schema

# Gemini function declarations accept only a subset of JSON Schema (Vertex "Schema").
# Everything outside this set ($schema, additionalProperties, strict, $defs, definitions,
# default, examples, exclusiveMinimum, ...) is dropped.
SCHEMA_ALLOWED_KEYS = frozenset({
    "type", "format", "title", "description", "nullable", "enum", "properties", "required",
    "items", "anyOf", "minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength",
    "pattern", "propertyOrdering",
})
# Keys that are removed explicitly before the whitelist is applied (documented for tests/readers).
SCHEMA_UNSUPPORTED_KEYS = frozenset({
    "$schema", "$id", "$comment", "$defs", "definitions", "additionalProperties", "strict",
    "default", "examples", "example", "const", "oneOf", "allOf", "not", "if", "then", "else",
    "patternProperties", "unevaluatedProperties", "exclusiveMinimum", "exclusiveMaximum",
    "multipleOf", "uniqueItems", "minProperties", "maxProperties", "readOnly", "writeOnly",
    "deprecated", "contentEncoding", "contentMediaType",
})
_SCHEMA_TYPES = {"string", "number", "integer", "boolean", "array", "object"}
_MAX_SCHEMA_DEPTH = 32


def _merge_all_of(schema: dict, defs: dict, depth: int) -> dict:
    merged = {key: value for key, value in schema.items() if key != "allOf"}
    for part in schema.get("allOf") or []:
        if not isinstance(part, dict):
            continue
        part = _resolve_ref(part, defs, depth + 1)
        if "allOf" in part:
            part = _merge_all_of(part, defs, depth + 1)
        for key, value in part.items():
            if key == "properties" and isinstance(value, dict):
                merged["properties"] = {**(merged.get("properties") or {}), **value}
            elif key == "required" and isinstance(value, list):
                merged["required"] = list(dict.fromkeys([*(merged.get("required") or []), *value]))
            else:
                merged.setdefault(key, value)
    return merged


def _resolve_ref(schema: dict, defs: dict, depth: int) -> dict:
    reference = schema.get("$ref")
    if not isinstance(reference, str) or depth > _MAX_SCHEMA_DEPTH:
        return schema
    target = defs.get(reference.rsplit("/", 1)[-1])
    if not isinstance(target, dict):
        return {key: value for key, value in schema.items() if key != "$ref"}
    merged = {**target, **{key: value for key, value in schema.items() if key != "$ref"}}
    return _resolve_ref(merged, defs, depth + 1)


def sanitize_schema(schema: Any, _defs: dict | None = None, _depth: int = 0) -> dict:
    """Turn an OpenAI/JSON-Schema parameter object into a Gemini-compatible Schema."""
    if not isinstance(schema, dict) or _depth > _MAX_SCHEMA_DEPTH:
        return {}
    defs = _defs
    if defs is None:
        defs = {}
        for field in ("definitions", "$defs"):
            if isinstance(schema.get(field), dict):
                defs.update(schema[field])
    schema = _resolve_ref(schema, defs, _depth)
    if "allOf" in schema:
        schema = _merge_all_of(schema, defs, _depth)
    schema = dict(schema)
    if "oneOf" in schema and "anyOf" not in schema:
        schema["anyOf"] = schema["oneOf"]
    if "const" in schema and "enum" not in schema:
        schema["enum"] = [schema["const"]]

    nullable = bool(schema.get("nullable"))
    kind = schema.get("type")
    if isinstance(kind, list):
        names = [item for item in kind if isinstance(item, str)]
        nullable = nullable or "null" in names
        names = [item for item in names if item != "null"]
        if len(names) > 1 and "anyOf" not in schema:
            schema["anyOf"] = [{"type": item} for item in names]
            kind = None
        else:
            kind = names[0] if names else None
    if isinstance(kind, str):
        kind = kind.lower()
        if kind == "null":
            nullable, kind = True, None
        elif kind not in _SCHEMA_TYPES:
            kind = None
    else:
        kind = None

    result: dict[str, Any] = {}
    properties = schema.get("properties")
    if isinstance(properties, dict):
        cleaned = {str(name): sanitize_schema(value, defs, _depth + 1)
                   for name, value in properties.items() if isinstance(value, dict)}
        if cleaned:
            result["properties"] = cleaned
    items = schema.get("items")
    if isinstance(items, list):
        items = items[0] if items else None
    if isinstance(items, dict):
        result["items"] = sanitize_schema(items, defs, _depth + 1)
    options = schema.get("anyOf")
    if isinstance(options, list):
        kept = []
        for option in options:
            cleaned = sanitize_schema(option, defs, _depth + 1) if isinstance(option, dict) else {}
            if isinstance(option, dict) and option.get("type") == "null":
                nullable = True
            elif cleaned:
                kept.append(cleaned)
        if len(kept) == 1:
            for key, value in kept[0].items():
                result.setdefault(key, value)
        elif kept:
            result["anyOf"] = kept

    if "properties" in result and kind is None and "anyOf" not in result:
        kind = "object"
    if "items" in result and kind is None and "anyOf" not in result:
        kind = "array"
    if kind == "object" and "properties" not in result:
        kind = None  # Gemini rejects an OBJECT without properties.
    if kind is not None:
        result["type"] = kind
    enum = schema.get("enum")
    if isinstance(enum, list) and kind in (None, "string") and all(isinstance(v, str) for v in enum
                                                                    if v is not None):
        values = [v for v in enum if isinstance(v, str)]
        if values:
            result["enum"] = values
            result.setdefault("type", "string")
    required = schema.get("required")
    if isinstance(required, list) and "properties" in result:
        names = [name for name in required if isinstance(name, str) and name in result["properties"]]
        if names:
            result["required"] = list(dict.fromkeys(names))
    for key in ("format", "title", "description", "pattern"):
        if isinstance(schema.get(key), str):
            result[key] = schema[key]
    for key in ("minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum"):
        value = schema.get(key)
        if type(value) in (int, float):
            result[key] = value
    if isinstance(schema.get("propertyOrdering"), list):
        result["propertyOrdering"] = [v for v in schema["propertyOrdering"] if isinstance(v, str)]
    if nullable:
        result["nullable"] = True
    return {key: value for key, value in result.items() if key in SCHEMA_ALLOWED_KEYS}


# ---------------------------------------------------------------- translation

class SignatureCache:
    """Bounded LRU: generated tool_call id -> Gemini ``thoughtSignature``."""

    def __init__(self, size: int = SIGNATURE_CACHE_SIZE) -> None:
        self._size = size
        self._items: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def put(self, call_id: str, signature: str) -> None:
        with self._lock:
            self._items[call_id] = signature
            self._items.move_to_end(call_id)
            while len(self._items) > self._size:
                self._items.popitem(last=False)

    def get(self, call_id: str) -> str | None:
        with self._lock:
            value = self._items.get(call_id)
            if value is not None:
                self._items.move_to_end(call_id)
            return value

    def __len__(self) -> int:
        return len(self._items)


def _text_of(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict) and part.get("type", "text") == "text" and isinstance(part.get("text"), str):
                pieces.append(part["text"])
        return "".join(pieces)
    return str(content)


def _json_object(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            value = json.loads(raw)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def _tool_config(choice: Any) -> dict | None:
    if choice == "none":
        return {"functionCallingConfig": {"mode": "NONE"}}
    if choice == "auto":
        return {"functionCallingConfig": {"mode": "AUTO"}}
    if choice == "required":
        return {"functionCallingConfig": {"mode": "ANY"}}
    if isinstance(choice, dict):
        function = choice.get("function")
        name = function.get("name") if isinstance(function, dict) else None
        if isinstance(name, str) and name:
            return {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [name]}}
    return None


def translate_request(body: dict, signatures: SignatureCache | None = None) -> dict:
    """OpenAI chat.completions body -> Vertex generateContent body."""
    signatures = signatures if signatures is not None else SignatureCache()
    system_parts: list[str] = []
    contents: list[dict] = []
    call_names: dict[str, str] = {}
    tool_content: dict | None = None  # the open "user" content collecting adjacent tool results

    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role != "tool":
            tool_content = None
        if role in ("system", "developer"):
            text = _text_of(message.get("content"))
            if text:
                system_parts.append(text)
        elif role == "user":
            text = _text_of(message.get("content"))
            if text:
                contents.append({"role": "user", "parts": [{"text": text}]})
        elif role == "assistant":
            parts: list[dict] = []
            text = _text_of(message.get("content"))
            if text:
                parts.append({"text": text})
            for call in message.get("tool_calls") or []:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict) or not function.get("name"):
                    continue
                call_id = call.get("id") if isinstance(call.get("id"), str) else ""
                if call_id:
                    call_names[call_id] = function["name"]
                part: dict[str, Any] = {"functionCall": {"name": function["name"],
                                                         "args": _json_object(function.get("arguments"))}}
                signature = signatures.get(call_id) if call_id else None
                if signature:
                    part["thoughtSignature"] = signature
                parts.append(part)
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            call_id = message.get("tool_call_id") if isinstance(message.get("tool_call_id"), str) else ""
            name = call_names.get(call_id) or message.get("name") or "tool"
            text = _text_of(message.get("content"))
            parsed = _json_object(text)
            response = parsed if parsed else {"content": text}
            part = {"functionResponse": {"name": name, "response": response}}
            if tool_content is None:
                tool_content = {"role": "user", "parts": [part]}
                contents.append(tool_content)
            else:
                tool_content["parts"].append(part)

    if not contents:
        contents.append({"role": "user", "parts": [{"text": "请继续。"}]})
    result: dict[str, Any] = {"contents": contents}
    if system_parts:
        result["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}

    declarations = []
    for tool in body.get("tools") or []:
        function = tool.get("function") if isinstance(tool, dict) and tool.get("type", "function") == "function" else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"]:
            continue
        declaration: dict[str, Any] = {"name": function["name"]}
        if isinstance(function.get("description"), str) and function["description"]:
            declaration["description"] = function["description"]
        parameters = sanitize_schema(function.get("parameters"))
        if parameters.get("properties"):
            declaration["parameters"] = parameters
        declarations.append(declaration)
    if declarations:
        result["tools"] = [{"functionDeclarations": declarations}]
        config = _tool_config(body.get("tool_choice"))
        if config:
            result["toolConfig"] = config

    generation: dict[str, Any] = {}
    if type(body.get("temperature")) in (int, float):
        generation["temperature"] = body["temperature"]
    if type(body.get("top_p")) in (int, float):
        generation["topP"] = body["top_p"]
    limit = body.get("max_tokens") if body.get("max_tokens") is not None else body.get("max_completion_tokens")
    if type(limit) is int and limit > 0:
        generation["maxOutputTokens"] = limit
    stop = body.get("stop")
    stops = [stop] if isinstance(stop, str) else [s for s in stop if isinstance(s, str)] if isinstance(stop, list) else []
    if stops:
        generation["stopSequences"] = stops[:5]
    response_format = body.get("response_format")
    if isinstance(response_format, dict):
        if response_format.get("type") == "json_object":
            generation["responseMimeType"] = "application/json"
        elif response_format.get("type") == "json_schema":
            generation["responseMimeType"] = "application/json"
            wrapper = response_format.get("json_schema")
            schema = sanitize_schema(wrapper.get("schema")) if isinstance(wrapper, dict) else {}
            if schema:
                generation["responseSchema"] = schema
    if generation:
        result["generationConfig"] = generation
    # 舆论推演里角色会争吵、表达偏激观点；默认阈值容易把正常模拟内容拦截。
    # BLOCK_ONLY_HIGH 不需要额外审批，仍会拦截高风险内容。
    result["safetySettings"] = [{"category": c, "threshold": "BLOCK_ONLY_HIGH"} for c in SAFETY_CATEGORIES]
    return result


SAFETY_CATEGORIES = (
    "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_DANGEROUS_CONTENT",
    "HARM_CATEGORY_HARASSMENT",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT",
)


_FINISH_REASONS = {
    "STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter", "PROHIBITED_CONTENT": "content_filter", "SPII": "content_filter",
}


def finish_reason_for(vertex_reason: Any, has_tool_calls: bool) -> str:
    if has_tool_calls:
        return "tool_calls"
    return _FINISH_REASONS.get(vertex_reason, "stop")


def _usage(data: dict) -> dict:
    meta = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
    prompt, completion = int(meta.get("promptTokenCount") or 0), int(meta.get("candidatesTokenCount") or 0)
    total = int(meta.get("totalTokenCount") or (prompt + completion))
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def translate_response(data: dict, model: str, signatures: SignatureCache | None = None) -> dict:
    """Vertex generateContent response -> OpenAI chat.completion object."""
    signatures = signatures if signatures is not None else SignatureCache()
    base = {"id": "chatcmpl-" + uuid.uuid4().hex[:24], "object": "chat.completion",
            "created": int(time.time()), "model": model, "usage": _usage(data)}
    candidates = data.get("candidates")
    candidate = candidates[0] if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict) else None
    if candidate is None:
        base["choices"] = [{"index": 0, "message": {"role": "assistant", "content": ""},
                            "finish_reason": "content_filter"}]
        return base
    content = candidate.get("content") if isinstance(candidate.get("content"), dict) else {}
    texts: list[str] = []
    calls: list[dict] = []
    for part in content.get("parts") or []:
        if not isinstance(part, dict):
            continue
        call = part.get("functionCall")
        if isinstance(call, dict) and call.get("name"):
            call_id = "call_" + uuid.uuid4().hex[:24]
            signature = part.get("thoughtSignature") or part.get("thought_signature")
            if isinstance(signature, str) and signature:
                signatures.put(call_id, signature)
            args = call.get("args") if isinstance(call.get("args"), dict) else {}
            calls.append({"id": call_id, "type": "function",
                          "function": {"name": call["name"], "arguments": json.dumps(args, ensure_ascii=False)}})
        elif isinstance(part.get("text"), str) and part.get("thought") is not True:
            texts.append(part["text"])
    message: dict[str, Any] = {"role": "assistant", "content": "".join(texts)}
    if calls:
        message["tool_calls"] = calls
        if not message["content"]:
            message["content"] = None
    base["choices"] = [{"index": 0, "message": message,
                        "finish_reason": finish_reason_for(candidate.get("finishReason"), bool(calls))}]
    return base


def stream_chunks(completion: dict, include_usage: bool = False) -> list[str]:
    """Render one finished completion as an SSE body: content chunk, finish chunk, [DONE]."""
    choice = completion["choices"][0]
    message = choice["message"]
    delta: dict[str, Any] = {"role": "assistant"}
    if message.get("content") or not message.get("tool_calls"):
        delta["content"] = message.get("content") or ""
    if message.get("tool_calls"):
        delta["tool_calls"] = [{"index": index, **call} for index, call in enumerate(message["tool_calls"])]
    common = {"id": completion["id"], "object": "chat.completion.chunk",
              "created": completion["created"], "model": completion["model"]}
    chunks = [{**common, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
              {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]}]
    if include_usage:
        chunks.append({**common, "choices": [], "usage": completion["usage"]})
    return [f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks] + ["data: [DONE]\n\n"]


# ---------------------------------------------------------------- upstream helpers

def vertex_url(model: str, project: str = "", location: str = "global") -> str:
    """generateContent endpoint; API key goes into a header, never into the URL."""
    location = location or "global"
    # Both end up in the host name or path that receives the key; unsaved test
    # drafts reach here without having passed the config store's checks.
    if not isinstance(location, str) or not VERTEX_LOCATION_PATTERN.fullmatch(location):
        raise ConfigError("Vertex 区域格式不正确，例如 global 或 us-central1。")
    if project and (not isinstance(project, str) or not VERTEX_PROJECT_PATTERN.fullmatch(project)):
        raise ConfigError("Vertex 项目 ID 格式不正确。")
    if not project:
        return f"https://{VERTEX_HOST}/v1/publishers/google/models/{model}:generateContent"
    host = VERTEX_HOST if location == "global" else f"{location}-{VERTEX_HOST}"
    return (f"https://{host}/v1/projects/{project}/locations/{location}"
            f"/publishers/google/models/{model}:generateContent")


def classify_error(status: int, payload: Any) -> str:
    """'rate' | 'auth' | 'server' | 'client' from a Vertex error status/body (never stored)."""
    error = payload.get("error") if isinstance(payload, dict) else None
    error = error if isinstance(error, dict) else {}
    state = error.get("status") if isinstance(error.get("status"), str) else ""
    message = error.get("message") if isinstance(error.get("message"), str) else ""
    reasons = {d.get("reason") for d in (error.get("details") or []) if isinstance(d, dict)}
    if status == 429 or state == "RESOURCE_EXHAUSTED":
        return "rate"
    if (status in (401, 403) or state in {"UNAUTHENTICATED", "PERMISSION_DENIED"}
            or "API_KEY_INVALID" in reasons or "API key not valid" in message):
        return "auth"
    if status >= 500 or state in {"UNAVAILABLE", "INTERNAL", "DEADLINE_EXCEEDED"}:
        return "server"
    return "client"


def openai_error(message: str, status: int, code: str = "vertex_gateway_error") -> dict:
    kind = "rate_limit_error" if status == 429 else "invalid_request_error" if status < 500 else "api_error"
    return {"error": {"message": message, "type": kind, "param": None, "code": code}}


# ---------------------------------------------------------------- key pool

class _Key:
    __slots__ = ("id", "key", "hint", "in_flight", "requests", "errors", "state", "cooldown_until",
                 "last_error", "rate_streak")

    def __init__(self, key_id: str, key: str) -> None:
        self.id, self.key, self.hint = key_id, key, _key_hint(key)
        self.in_flight = self.requests = self.errors = self.rate_streak = 0
        self.state, self.cooldown_until, self.last_error = "ok", 0.0, ""


class KeyPool:
    def __init__(self, *, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep,
                 max_concurrency: int = DEFAULT_MAX_CONCURRENCY) -> None:
        self._clock, self._sleep = clock, sleep
        self.max_concurrency = max_concurrency
        self._keys: list[_Key] = []
        self._lock = threading.Lock()
        self._rotation = 0

    def configure(self, keys: list[dict], max_concurrency: int | None = None) -> None:
        """Replace the key list, keeping counters and states of unchanged keys."""
        with self._lock:
            old = {key.id: key for key in self._keys}
            fresh = []
            for entry in keys:
                key_id, secret = str(entry["id"]), entry["key"]
                known = old.get(key_id)
                fresh.append(known if known is not None and known.key == secret else _Key(key_id, secret))
            self._keys = fresh
            if max_concurrency:
                self.max_concurrency = max_concurrency

    def _refresh(self, key: _Key, now: float) -> None:
        if key.state != "ok" and now >= key.cooldown_until:
            key.state = "ok"

    def secrets(self) -> list[str]:
        with self._lock:
            return [key.key for key in self._keys]

    def available_count(self) -> int:
        with self._lock:
            now = self._clock()
            for key in self._keys:
                self._refresh(key, now)
            return sum(key.state == "ok" for key in self._keys)

    def acquire(self, excluded: set[str] = frozenset(), wait: float = SLOT_WAIT_SECONDS) -> _Key | None:
        """Least in-flight usable key (ties rotate). Waits briefly when every key is saturated."""
        deadline = self._clock() + wait
        while True:
            with self._lock:
                now = self._clock()
                for key in self._keys:
                    self._refresh(key, now)
                usable = [(index, key) for index, key in enumerate(self._keys)
                          if key.state == "ok" and key.id not in excluded]
                if not usable:
                    return None
                free = [(index, key) for index, key in usable if key.in_flight < self.max_concurrency]
                if free:
                    lowest = min(key.in_flight for _, key in free)
                    tied = [(index, key) for index, key in free if key.in_flight == lowest]
                    count = len(self._keys)
                    index, chosen = min(tied, key=lambda pair: (pair[0] - self._rotation) % count)
                    self._rotation = (index + 1) % count
                    chosen.in_flight += 1
                    chosen.requests += 1
                    return chosen
            if self._clock() >= deadline:
                return None
            self._sleep(0.05)

    def release(self, key: _Key) -> None:
        with self._lock:
            key.in_flight = max(0, key.in_flight - 1)

    def success(self, key: _Key) -> None:
        with self._lock:
            key.rate_streak = 0
            if key.state == "ok":
                key.last_error = ""

    def rate_limited(self, key: _Key, status: int, retry_after: float | None) -> None:
        with self._lock:
            key.rate_streak += 1
            delay = retry_after if retry_after and retry_after > 0 else RATE_COOLDOWN_BASE * 2 ** (key.rate_streak - 1)
            self._mark(key, "cooldown", min(delay, RATE_COOLDOWN_MAX), f"{status} 限流")

    def bad(self, key: _Key, status: int) -> None:
        with self._lock:
            self._mark(key, "bad", BAD_KEY_QUARANTINE, f"{status} 认证失败或无权限")

    def server_error(self, key: _Key, label: str) -> None:
        with self._lock:
            self._mark(key, "cooldown", SERVER_ERROR_COOLDOWN, label)

    def _mark(self, key: _Key, state: str, seconds: float, label: str) -> None:
        key.errors += 1
        key.state = state
        key.cooldown_until = self._clock() + seconds
        key.last_error = label

    def next_ready_in(self) -> float | None:
        """Seconds until some key can be used again (0 = now); None if no key will recover soon."""
        with self._lock:
            now = self._clock()
            waits = []
            for key in self._keys:
                self._refresh(key, now)
                if key.state == "ok":
                    waits.append(0.0)
                elif key.state == "cooldown":
                    waits.append(max(0.0, key.cooldown_until - now))
            return min(waits) if waits else None

    def unavailable_reason(self) -> tuple[int, str]:
        """(HTTP status, Chinese message) for a request that finds no usable key."""
        with self._lock:
            now = self._clock()
            for key in self._keys:
                self._refresh(key, now)
            if not self._keys:
                return 502, "未配置可用的 Vertex API Key，请在工作台添加并启用。"
            if all(key.last_error.endswith("限流") for key in self._keys):
                return 429, "所有 Vertex Key 当前都在限流冷却中，请稍后重试。"
            if all(k.state == "bad" for k in self._keys):
                return 502, "所有 Vertex Key 都不可用（认证失败或无权限），请检查密钥。"
            return 502, "所有 Vertex Key 暂时不可用，请稍后重试。"

    def health(self) -> list[dict]:
        with self._lock:
            now = self._clock()
            result = []
            for key in self._keys:
                self._refresh(key, now)
                result.append({"id": key.id, "key_hint": key.hint, "state": key.state,
                               "cooldown_until": key.cooldown_until if key.state != "ok" else 0,
                               "in_flight": key.in_flight, "requests": key.requests,
                               "errors": key.errors, "last_error": key.last_error})
            return result


# ---------------------------------------------------------------- gateway

def _retry_after(headers: Any, payload: Any = None) -> float | None:
    """How long Google asks us to wait: Retry-After header, else RetryInfo.retryDelay in the body."""
    try:
        value = float(headers.get("retry-after", ""))
        if value > 0:
            return value
    except (TypeError, ValueError):
        pass
    error = payload.get("error") if isinstance(payload, dict) else None
    for detail in (error.get("details") or []) if isinstance(error, dict) else []:
        if not isinstance(detail, dict) or not str(detail.get("@type", "")).endswith("RetryInfo"):
            continue
        delay = detail.get("retryDelay")
        try:
            if isinstance(delay, str) and delay.endswith("s"):
                seconds = float(delay[:-1])
            elif isinstance(delay, dict):
                seconds = float(delay.get("seconds", 0)) + float(delay.get("nanos", 0)) / 1e9
            else:
                continue
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return max(seconds, 1.0)
    return None


class VertexGateway:
    def __init__(self, *, transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.token = secrets.token_hex(32)
        self.pool = KeyPool(clock=clock, sleep=sleep)
        self._clock, self._sleep = clock, sleep
        self.signatures = SignatureCache()
        self._transport = transport
        self._settings = {"model": "", "project": "", "location": "global"}
        self._settings_lock = threading.Lock()
        self._server = None
        self._thread: threading.Thread | None = None
        self.port = 0

    # configuration -------------------------------------------------------
    def configure(self, *, keys: list[dict], model: str, project: str = "", location: str = "global",
                  max_concurrency: int | None = None) -> None:
        with self._settings_lock:
            self._settings = {"model": model, "project": project or "", "location": location or "global"}
        self.pool.configure(keys, max_concurrency)

    def sync_from_store(self, store) -> bool:
        """Load the active Vertex entry; returns False (and empties the pool) when none is active."""
        config = store.active_vertex()
        if config is None:
            self.configure(keys=[], model="")
            return False
        self.configure(keys=config["keys"], model=config["model"], project=config["project"],
                       location=config["location"])
        return True

    def health(self) -> list[dict]:
        return self.pool.health()

    # lifecycle -----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def start(self) -> None:
        if self._server is not None:
            return
        self._server = make_server("127.0.0.1", 0, self._wsgi, threaded=True)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, name="vertex-gateway", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()

    # request handling ----------------------------------------------------
    def _authorized(self, request: Request) -> bool:
        header = request.headers.get("Authorization", "")
        scheme, _, supplied = header.partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(supplied.strip().encode(), self.token.encode())

    @staticmethod
    def _json(payload: dict, status: int = 200) -> Response:
        return Response(json.dumps(payload, ensure_ascii=False), status=status, mimetype="application/json")

    def _wsgi(self, environ, start_response):
        request = Request(environ)
        request.max_content_length = MAX_BODY_BYTES
        try:
            response = self._dispatch(request)
        except Exception as error:  # never leak details, only the class name
            log.error("Vertex gateway failure: %s", type(error).__name__)
            response = self._json(openai_error("转接层内部错误。", 500), 500)
        return response(environ, start_response)

    def _dispatch(self, request: Request) -> Response:
        if not self._authorized(request):
            return self._json(openai_error("未授权。", 401, "invalid_api_key"), 401)
        path = request.path.rstrip("/")
        if path == "/v1/models":
            if request.method != "GET":
                return self._json(openai_error("不支持的请求方法。", 405), 405)
            model = self._settings["model"]
            data = [{"id": model, "object": "model", "created": 0, "owned_by": "google"}] if model else []
            return self._json({"object": "list", "data": data})
        if path == "/v1/chat/completions":
            if request.method != "POST":
                return self._json(openai_error("不支持的请求方法。", 405), 405)
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                return self._json(openai_error("请求内容必须是 JSON 对象。", 400), 400)
            status, payload = self.complete(body)
            if status == 429:
                # 告诉调用方多久后再试，免得它隔零点几秒就重试
                wait = self.pool.next_ready_in()
                response = self._json(payload, status)
                response.headers["Retry-After"] = str(max(1, min(60, math.ceil(wait if wait else 5))))
                return response
            if status == 200 and body.get("stream") is True:
                options = body.get("stream_options")
                include = isinstance(options, dict) and options.get("include_usage") is True
                return Response("".join(stream_chunks(payload, include)), status=200,
                                mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})
            return self._json(payload, status)
        return self._json(openai_error("接口不存在。", 404), 404)

    def _post(self, url: str, key: str, body: dict) -> httpx.Response:
        with httpx.Client(timeout=httpx.Timeout(UPSTREAM_TIMEOUT), transport=self._transport,
                          follow_redirects=False) as client:
            return client.post(url, content=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                               headers={"x-goog-api-key": key, "Content-Type": "application/json"})

    def _clean(self, text: str) -> str:
        return redact_text(text, extra_secrets=tuple(self.pool.secrets()))[:300]

    def complete(self, body: dict, *, wait_max: float = RATE_WAIT_MAX) -> tuple[int, dict]:
        """Run one chat completion over the key pool. Returns (HTTP status, JSON payload).

        ``wait_max`` caps how long to wait for a rate-limited key to cool down. The model
        router passes 0 when a backup source follows, so it moves on instead of waiting.
        """
        with self._settings_lock:
            settings = dict(self._settings)
        requested = body.get("model")
        model = requested if isinstance(requested, str) and VERTEX_MODEL_PATTERN.fullmatch(requested) \
            else settings["model"]
        if not model:
            return 400, openai_error("当前没有生效的 Vertex 模型。", 400)
        vertex_body = translate_request(body, self.signatures)
        url = vertex_url(model, settings["project"], settings["location"])
        deadline = self._clock() + RATE_WAIT_MAX
        cool_deadline = self._clock() + max(0.0, min(wait_max, RATE_WAIT_MAX))
        tried: set[str] = set()
        failures: list[str] = []
        calls = 0
        while calls < MAX_ATTEMPTS:
            key = self.pool.acquire(tried, wait=min(SLOT_WAIT_SECONDS, max(0.0, deadline - self._clock())))
            if key is None:
                # 能用的 key 都试过或都在冷却：等最早恢复的那把，再全部重新参与
                wait = self.pool.next_ready_in()
                if wait is None or self._clock() + wait > cool_deadline:
                    break
                if wait > 0:
                    log.info("Vertex: all keys cooling down, waiting %.1fs", wait)
                    self._sleep(wait)
                tried.clear()
                continue
            calls += 1
            tried.add(key.id)
            try:
                response = self._post(url, key.key, vertex_body)
            except httpx.TimeoutException:
                self.pool.server_error(key, "超时")
                failures.append("server")
                log.warning("Vertex key %s: timeout", key.id)
                continue
            except httpx.HTTPError:
                self.pool.server_error(key, "网络错误")
                failures.append("server")
                log.warning("Vertex key %s: network error", key.id)
                continue
            finally:
                self.pool.release(key)
            try:
                data = response.json()
            except ValueError:
                data = None
            if 200 <= response.status_code < 300 and isinstance(data, dict):
                self.pool.success(key)
                return 200, translate_response(data, model, self.signatures)
            kind = classify_error(response.status_code, data)
            log.warning("Vertex key %s: HTTP %s (%s)", key.id, response.status_code, kind)
            if kind == "rate":
                self.pool.rate_limited(key, response.status_code, _retry_after(response.headers, data))
                failures.append("rate")
            elif kind == "auth":
                self.pool.bad(key, response.status_code)
                failures.append("auth")
            elif kind == "server" or response.status_code >= 500 or response.status_code < 300:
                self.pool.server_error(key, f"{response.status_code} 服务错误")
                failures.append("server")
            else:
                # The request itself is wrong: another key will not help.
                detail = ""
                error = data.get("error") if isinstance(data, dict) else None
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    detail = "：" + self._clean(error["message"])
                status = response.status_code if 400 <= response.status_code < 500 else 502
                return status, openai_error(f"Vertex 拒绝了请求（HTTP {response.status_code}）{detail}",
                                            status, "upstream_rejected")
        if failures and all(item == "rate" for item in failures):
            status, message = 429, "所有 Vertex Key 都被限流，等待后仍未恢复，请稍后重试。"
        elif failures:
            status, message = 502, "所有可用的 Vertex Key 都调用失败，请稍后重试或检查密钥。"
        else:
            status, message = self.pool.unavailable_reason()
        return status, openai_error(message, status, "no_available_key")
