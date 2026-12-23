"""Local model router: one OpenAI-compatible endpoint per kind of work, ordered fallback.

The engine never holds a provider key. It talks to this router on 127.0.0.1 with a
bearer token; the router walks the ordered chain configured for that kind of work
(``/r/<work>/v1``, or ``/v1`` for the default order) and returns the first answer.

Fallback never sticks. Every request starts again from the top of its chain. A
source that just failed is skipped only for a short, growing pause (10 s, doubling,
at most 60 s); once the pause is over the next request tries it first again, and one
success clears its record. A skipped source is still tried as a last resort when
every source after it fails too.

Vertex sources reuse :class:`VertexGateway` (translation + key pool) without its own
HTTP server. Other sources are OpenAI-compatible and are called directly. Keys only
live in memory; logs, health and errors carry names and short labels, never keys.
"""

from __future__ import annotations

import hmac
import json
import logging
import math
import os
import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx
from werkzeug.serving import make_server
from werkzeug.wrappers import Request, Response

from .config_store import ROUTE_TASK_IDS
from .redaction import redact_text
from .vertex_gateway import (MAX_BODY_BYTES, RATE_WAIT_MAX, VertexGateway, _retry_after,
                             openai_error, stream_chunks)

log = logging.getLogger("studio.router")

SKIP_BASE = 10.0          # first pause after a failure
SKIP_MAX = 60.0           # longest pause: a backup is never used for long by itself
TIMEOUT_WITH_BACKUP = 120.0   # per-call limit while another source can still take over
TIMEOUT_LAST = 300.0          # the last source gets the full time
CONNECT_TIMEOUT = 15.0
ROUTES = ("default", *ROUTE_TASK_IDS)
FAILURE_LABELS = {"rate": "限流", "auth": "密钥不可用", "server": "服务出错", "timeout": "超时",
                  "network": "网络错误", "config": "配置有误", "rejected": "拒绝了这次请求",
                  "empty": "返回内容无效"}
PENALIZED = {"rate", "auth", "server", "timeout", "network", "config", "empty"}


class _SourceState:
    __slots__ = ("streak", "skip_until", "last_error", "requests", "failures", "in_flight", "last_ok")

    def __init__(self) -> None:
        self.streak = self.requests = self.failures = self.in_flight = 0
        self.skip_until = self.last_ok = 0.0
        self.last_error = ""


class ModelRouter:
    def __init__(self, *, transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 state_file: Path | str | None = None) -> None:
        self._transport, self._clock, self._sleep = transport, clock, sleep
        self._state_file = Path(state_file) if state_file else None
        self.token, self._preferred_port = self._load_identity()
        self._lock = threading.Lock()
        self._sources: dict[str, dict] = {}
        self._chains: dict[str, list[dict]] = {name: [] for name in ROUTES}
        self._vertex: dict[str, VertexGateway] = {}
        self._states: dict[str, _SourceState] = {}
        self._last: dict[str, dict] = {}
        self._server = None
        self._thread: threading.Thread | None = None
        self.port = 0

    # identity ------------------------------------------------------------
    def _load_identity(self) -> tuple[str, int]:
        """Reuse port and token across Studio restarts so a running engine keeps working."""
        if self._state_file and self._state_file.exists():
            try:
                saved = json.loads(self._state_file.read_text(encoding="utf-8"))
                token, port = saved.get("token"), saved.get("port")
                if isinstance(token, str) and len(token) >= 32 and isinstance(port, int) and 0 < port < 65536:
                    return token, port
            except (OSError, ValueError, AttributeError):
                pass
        return secrets.token_hex(32), 0

    def _save_identity(self) -> None:
        if not self._state_file:
            return
        try:
            temporary = self._state_file.with_suffix(".tmp")
            temporary.write_text(json.dumps({"token": self.token, "port": self.port}), encoding="utf-8")
            if os.name != "nt":
                os.chmod(temporary, 0o600)
            os.replace(temporary, self._state_file)
        except OSError:
            log.warning("Model router: identity file not saved")

    # configuration -------------------------------------------------------
    def configure(self, snapshot: dict) -> None:
        """Load ``ConfigStore.router_runtime()``; unchanged sources keep their pause/health."""
        sources = {identifier: dict(source) for identifier, source in (snapshot.get("sources") or {}).items()}
        chains = {name: [dict(entry) for entry in (snapshot.get("chains") or {}).get(name, [])
                         if entry.get("source") in sources] for name in ROUTES}
        with self._lock:
            for identifier, source in sources.items():
                if source["provider"] != "vertex":
                    continue
                gateway = self._vertex.get(identifier)
                if gateway is None:
                    gateway = VertexGateway(transport=self._transport, clock=self._clock, sleep=self._sleep)
                    self._vertex[identifier] = gateway
                models = [entry["model"] for name in ROUTES for entry in chains[name] if entry["source"] == identifier]
                gateway.configure(keys=source.get("keys", []), model=models[0] if models else "",
                                  project=source.get("project", ""), location=source.get("location", "global"))
            for identifier in list(self._vertex):
                if identifier not in sources or sources[identifier]["provider"] != "vertex":
                    del self._vertex[identifier]
            for identifier in list(self._states):
                old = self._sources.get(identifier)
                new = sources.get(identifier)
                if new is None or (old is not None and self._fingerprint(old) != self._fingerprint(new)):
                    del self._states[identifier]  # a changed source starts with a clean record
            for identifier in sources:
                self._states.setdefault(identifier, _SourceState())
            self._sources, self._chains = sources, chains

    @staticmethod
    def _fingerprint(source: dict) -> tuple:
        keys = tuple(sorted((entry["id"], entry["key"]) for entry in source.get("keys", [])))
        return (source.get("provider"), source.get("base_url"), source.get("key"), keys,
                source.get("project"), source.get("location"), source.get("enabled"))

    def sync_from_store(self, store) -> None:
        self.configure(store.router_runtime())

    def has_usable(self, route: str = "default") -> bool:
        with self._lock:
            return any(self._usable(self._sources[entry["source"]]) for entry in self._chains.get(route, []))

    @staticmethod
    def _usable(source: dict) -> bool:
        if not source.get("enabled") or source.get("error"):
            return False
        if source["provider"] == "vertex":
            return bool(source.get("keys"))
        return True

    def _secrets(self) -> tuple[str, ...]:
        with self._lock:
            values = [self.token]
            for source in self._sources.values():
                values.extend(entry["key"] for entry in source.get("keys", []))
                if source.get("key"):
                    values.append(source["key"])
        return tuple(value for value in values if value)

    # lifecycle -----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def root_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def base_url(self) -> str:
        return self.root_url + "/v1"

    def route_url(self, route: str) -> str:
        return self.base_url if route == "default" else f"{self.root_url}/r/{route}/v1"

    def start(self) -> None:
        if self._server is not None:
            return
        server = None
        if self._preferred_port:
            try:
                server = make_server("127.0.0.1", self._preferred_port, self._wsgi, threaded=True)
            except (OSError, SystemExit):  # Werkzeug exits the program when the port is taken
                server = None
        if server is None:
            server = make_server("127.0.0.1", 0, self._wsgi, threaded=True)
        self._server = server
        self.port = server.server_port
        self._save_identity()
        self._thread = threading.Thread(target=server.serve_forever, name="model-router", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()

    # health --------------------------------------------------------------
    def health(self) -> dict:
        with self._lock:
            now = self._clock()
            sources = []
            for identifier, source in self._sources.items():
                state = self._states.get(identifier) or _SourceState()
                if not source.get("enabled"):
                    status = "off"
                elif source.get("error") or (source["provider"] == "vertex" and not source.get("keys")):
                    status = "bad"
                elif state.skip_until > now:
                    status = "paused"
                else:
                    status = "ok"
                sources.append({"id": identifier, "name": source["name"], "provider": source["provider"],
                                "state": status, "paused_for": max(0, math.ceil(state.skip_until - now)),
                                "last_error": source.get("error") or state.last_error,
                                "requests": state.requests, "failures": state.failures,
                                "in_flight": state.in_flight})
            routes = {}
            for name in ROUTES:
                last = self._last.get(name)
                routes[name] = {"chain": [dict(entry) for entry in self._chains[name]],
                                "last": dict(last) if last else None}
        return {"sources": sources, "routes": routes}

    def vertex_health(self, identifier: str) -> list[dict]:
        with self._lock:
            gateway = self._vertex.get(identifier)
        return gateway.health() if gateway is not None else []

    # HTTP ----------------------------------------------------------------
    def _authorized(self, request: Request) -> bool:
        scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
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
            log.error("Model router failure: %s", type(error).__name__)
            response = self._json(openai_error("模型路由内部错误。", 500, "model_router_error"), 500)
        return response(environ, start_response)

    def _dispatch(self, request: Request) -> Response:
        if not self._authorized(request):
            return self._json(openai_error("未授权。", 401, "invalid_api_key"), 401)
        path = request.path.rstrip("/")
        route = "default"
        if path.startswith("/r/"):
            parts = path.split("/", 3)
            if len(parts) < 4 or parts[2] not in ROUTES:
                return self._json(openai_error("接口不存在。", 404, "model_router_error"), 404)
            route, path = parts[2], "/" + parts[3]
        if path == "/v1/models":
            if request.method != "GET":
                return self._json(openai_error("不支持的请求方法。", 405, "model_router_error"), 405)
            with self._lock:
                names = list(dict.fromkeys(entry["model"] for entry in self._chains[route]))
            return self._json({"object": "list", "data": [
                {"id": name, "object": "model", "created": 0, "owned_by": "mirofish"} for name in names]})
        if path != "/v1/chat/completions":
            return self._json(openai_error("接口不存在。", 404, "model_router_error"), 404)
        if request.method != "POST":
            return self._json(openai_error("不支持的请求方法。", 405, "model_router_error"), 405)
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return self._json(openai_error("请求内容必须是 JSON 对象。", 400, "model_router_error"), 400)
        status, payload, retry = self.complete(route, body)
        if status == 200 and body.get("stream") is True:
            options = body.get("stream_options")
            include = isinstance(options, dict) and options.get("include_usage") is True
            return Response("".join(stream_chunks(payload, include)), status=200,
                            mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})
        response = self._json(payload, status)
        if status == 429:
            response.headers["Retry-After"] = str(max(1, min(60, math.ceil(retry or 5))))
        return response

    # routing -------------------------------------------------------------
    def _order(self, route: str) -> list[tuple[dict, dict]]:
        """Chain entries to try: sources not paused first (in order), paused ones last."""
        with self._lock:
            now = self._clock()
            entries = [(entry, self._sources[entry["source"]]) for entry in self._chains.get(route, [])
                       if entry["source"] in self._sources and self._usable(self._sources[entry["source"]])]
            ready = [pair for pair in entries if self._states[pair[0]["source"]].skip_until <= now]
            paused = [pair for pair in entries if self._states[pair[0]["source"]].skip_until > now]
        return ready + paused

    def _record(self, identifier: str, kind: str | None, retry_after: float | None = None) -> None:
        with self._lock:
            state = self._states.get(identifier)
            if state is None:
                return
            if kind is None:
                state.streak, state.skip_until, state.last_error = 0, 0.0, ""
                state.last_ok = self._clock()
                return
            state.failures += 1
            state.last_error = FAILURE_LABELS.get(kind, kind)
            if kind not in PENALIZED:
                return
            state.streak += 1
            pause = SKIP_BASE * 2 ** (state.streak - 1)
            if kind == "rate" and retry_after and retry_after > 0:
                pause = max(retry_after, 5.0)
            state.skip_until = self._clock() + min(pause, SKIP_MAX)

    def complete(self, route: str, body: dict) -> tuple[int, dict, float | None]:
        """Run one chat completion over the route's chain. Returns (status, payload, retry_after)."""
        order = self._order(route)
        if not order:
            return 503, openai_error("没有可用的模型来源，请在模型设置里添加并排好顺序。", 503,
                                     "no_model_source"), None
        failures: list[tuple[str, str]] = []
        rejected: tuple[int, dict] | None = None
        retry_hint: float | None = None
        for position, (entry, source) in enumerate(order):
            last = position == len(order) - 1
            identifier = entry["source"]
            with self._lock:
                state = self._states[identifier]
                state.requests += 1
                state.in_flight += 1
            try:
                if source["provider"] == "vertex":
                    kind, status, payload, retry = self._call_vertex(identifier, entry["model"], body, last)
                else:
                    kind, status, payload, retry = self._call_openai(source, entry["model"], body, last)
            finally:
                with self._lock:
                    state.in_flight = max(0, state.in_flight - 1)
            self._record(identifier, kind, retry)
            if kind is None:
                with self._lock:
                    chain = self._chains.get(route) or [{}]
                    top = (chain[0].get("source"), chain[0].get("model"))
                    self._last[route] = {"source": identifier, "name": source["name"], "model": entry["model"],
                                         "at": self._clock(), "fallback": top != (identifier, entry["model"]),
                                         "skipped": [name for name, _ in failures]}
                if failures:
                    log.info("Model router %s: answered by %s after %d failure(s)", route, source["name"], len(failures))
                if self._state_file:
                    from .operations import record
                    import sqlite3
                    try:
                        record(self._state_file.parent, entry["model"], payload.get("usage"))
                    except (sqlite3.Error, OSError):
                        log.warning("Could not persist model usage")
                return 200, payload, None
            failures.append((source["name"], FAILURE_LABELS.get(kind, kind)))
            log.warning("Model router %s: %s %s, trying next", route, source["name"], FAILURE_LABELS.get(kind, kind))
            if kind == "rejected":
                rejected = (status, payload)
            if kind == "rate" and retry:
                retry_hint = retry if retry_hint is None else min(retry_hint, retry)
        if rejected is not None and all(label == FAILURE_LABELS["rejected"] for _, label in failures):
            return rejected[0], rejected[1], None  # the request itself is wrong everywhere
        summary = "；".join(f"{name}（{label}）" for name, label in failures)
        if all(label == FAILURE_LABELS["rate"] for _, label in failures):
            return 429, openai_error(f"所有模型来源都被限流：{summary}。请稍后重试。", 429,
                                     "all_sources_failed"), retry_hint
        return 502, openai_error(f"所有模型来源都失败了：{summary}。", 502, "all_sources_failed"), None

    def _call_vertex(self, identifier: str, model: str, body: dict, last: bool):
        with self._lock:
            gateway = self._vertex.get(identifier)
        if gateway is None:
            return "config", 502, {}, None
        status, payload = gateway.complete({**body, "model": model}, wait_max=RATE_WAIT_MAX if last else 0.0)
        if status == 200:
            return None, status, payload, None
        code = (payload.get("error") or {}).get("code") if isinstance(payload, dict) else None
        if status == 429:
            return "rate", status, payload, gateway.pool.next_ready_in()
        if code == "upstream_rejected" and 400 <= status < 500:
            return "rejected", status, payload, None
        if status == 400:
            return "config", status, payload, None
        if "认证" in json.dumps(payload, ensure_ascii=False):
            return "auth", status, payload, None
        return "server", status, payload, None

    def _call_openai(self, source: dict, model: str, body: dict, last: bool):
        request_body = {name: value for name, value in body.items() if name not in {"stream", "stream_options"}}
        request_body["model"] = model
        headers = {"Content-Type": "application/json"}
        if source.get("key"):
            headers["Authorization"] = f"Bearer {source['key']}"
        timeout = httpx.Timeout(TIMEOUT_LAST if last else TIMEOUT_WITH_BACKUP, connect=CONNECT_TIMEOUT)
        try:
            with httpx.Client(timeout=timeout, transport=self._transport, follow_redirects=False) as client:
                response = client.post(source["base_url"].rstrip("/") + "/chat/completions",
                                       content=json.dumps(request_body, ensure_ascii=False).encode("utf-8"),
                                       headers=headers)
        except httpx.TimeoutException:
            return "timeout", 504, {}, None
        except httpx.HTTPError:
            return "network", 502, {}, None
        try:
            data = response.json()
        except ValueError:
            data = None
        status = response.status_code
        if 200 <= status < 300:
            if (isinstance(data, dict) and isinstance(data.get("choices"), list) and data["choices"]
                    and isinstance(data["choices"][0], dict) and isinstance(data["choices"][0].get("message"), dict)):
                data.setdefault("id", "chatcmpl-" + uuid.uuid4().hex)
                data.setdefault("object", "chat.completion")
                data.setdefault("created", int(self._clock()))
                data.setdefault("model", model)
                data.setdefault("usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
                data["choices"][0].setdefault("finish_reason", "stop")
                return None, 200, data, None
            return "empty", 502, {}, None
        if status == 429:
            return "rate", status, {}, _retry_after(response.headers, data)
        if status in (401, 403):
            return "auth", status, {}, None
        if status == 404:
            return "config", status, {}, None
        if status >= 500 or status in (408, 409):
            return "server", status, {}, None
        return "rejected", status, self._rejection(status, data), None

    def _rejection(self, status: int, data: Any) -> dict:
        """Upstream 4xx as an OpenAI error; message redacted, ``param``/``code`` kept for callers."""
        error = data.get("error") if isinstance(data, dict) else None
        error = error if isinstance(error, dict) else {}
        message = error.get("message") if isinstance(error.get("message"), str) else ""
        message = redact_text(message, extra_secrets=self._secrets())[:300]
        payload = openai_error(f"模型服务拒绝了请求（HTTP {status}）" + (f"：{message}" if message else ""),
                               status, error.get("code") if isinstance(error.get("code"), str) else "upstream_rejected")
        if isinstance(error.get("param"), str):
            payload["error"]["param"] = error["param"]
        return payload
