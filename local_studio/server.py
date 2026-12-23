"""Single-origin local workbench, configuration API and owned engine proxy."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx
from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.serving import make_server

from .config_store import ConfigStore, _key_hint, _text, require_new_key_for_new_endpoint
from . import connectivity
from .engine import CONFIG_NOT_SYNCED, ConfigApplyUncertain, EngineError, EngineManager

VERSION = "2.1.0"
API_LEVEL = 2
# Oldest mobile app API level this server still serves.
MIN_APP_API = 1

# Paths (after /api/) that must not wait for, or be delayed by, the submission gate:
# slow calls that register no background task. Segments are spelled out strictly
# because httpx would rewrite "..", "#" or "?" into a different engine route.
_SEGMENT = r"[A-Za-z0-9_-]+"
_MODEL_POSTS = re.compile(r"graph/ontology/generate|report/chat|simulation/interview(?:/batch|/all|/history)?")
_CHAT_THREAD = re.compile(rf"report/{_SEGMENT}/chats/{_SEGMENT}")
_PLAIN_POSTS = re.compile(
    rf"report/generate/status|report/tools(?:/{_SEGMENT})+|report/{_SEGMENT}/chats(?:/{_SEGMENT})+"
    r"|simulation/(?:prepare/status|env-status|close-env|stop)")


def needs_submission_gate(method, path):
    """Whether a proxied request must be serialized with configuration changes.

    Unknown writes are gated: a new endpoint may register a background task.
    """
    method = method.upper()
    if method in {"GET", "HEAD", "OPTIONS"} or (method == "DELETE" and _CHAT_THREAD.fullmatch(path)):
        return False
    return not (method == "POST" and (_MODEL_POSTS.fullmatch(path) or _PLAIN_POSTS.fullmatch(path)))


def needs_synced_config(method, path):
    """Ungated calls that still spend a model request on the selected configuration."""
    return method.upper() == "POST" and bool(_MODEL_POSTS.fullmatch(path))


def read_json(path):
    for wait in (0.05, 0.1, 0.2, 0):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except PermissionError:  # Windows, for the instant in which the engine replaces the file
            time.sleep(wait if os.name == "nt" else 0)
        except (OSError, ValueError):
            break
    return {}


def _latest(reports):
    return max(reports, key=lambda r: r.get("created_at") or "", default=None)


def record_inventory(root):
    uploads = root / "backend/uploads"
    projects, simulations, reports = [], [], []
    for path in sorted((uploads / "projects").glob("*/project.json"), reverse=True):
        data = read_json(path)
        if data:
            projects.append({k: data.get(k) for k in
                ("project_id", "name", "status", "created_at", "updated_at")})
    # Current upstream calls the project metadata file project.json; also
    # tolerate metadata.json from older portable builds.
    if not projects:
        for path in (uploads / "projects").glob("*/meta.json"):
            data = read_json(path)
            if data:
                projects.append({k: data.get(k) for k in
                    ("project_id", "name", "status", "created_at", "updated_at")})
    for path in (uploads / "simulations").glob("*/state.json"):
        data = read_json(path)
        run = read_json(path.parent / "run_state.json")
        if data:
            # Being prepared again counts for more than how the last run went.
            status = data.get("status")
            if status != "preparing":
                status = run.get("runner_status", status)
            simulations.append({"simulation_id": data.get("simulation_id", path.parent.name),
                "project_id": data.get("project_id"), "status": status,
                "run_status": run.get("runner_status"), "auto_report": bool(run.get("auto_report")),
                "created_at": data.get("created_at"), "current_round": run.get("current_round", 0),
                "total_rounds": run.get("total_rounds", 0), "completed_at": run.get("completed_at"),
                "error": run.get("error"), "notice": run.get("notice"), "platform": run.get("platform")})
    for path in (uploads / "reports").glob("*/meta.json"):
        data = read_json(path)
        if data:
            report = {k: data.get(k) for k in
                ("report_id", "simulation_id", "status", "created_at", "title")}
            report["stale"] = bool(data.get("stale"))
            reports.append(report)
    for project in projects:
        matching = [s for s in simulations if s["project_id"] == project["project_id"]]
        if matching:
            sim = max(matching, key=lambda s: s.get("created_at") or "")
            project["simulation_id"] = sim["simulation_id"]
            project["simulation_status"] = sim["status"]
            project["simulation_run_status"] = sim["run_status"]
            project["simulation_auto_report"] = sim["auto_report"]
            matches = [r for r in reports if r["simulation_id"] == sim["simulation_id"]]
            fresh = [r for r in matches if not r["stale"]]
            chosen = _latest([r for r in fresh if r.get("status") == "completed"] or fresh)
            if chosen:
                project["report_id"] = chosen["report_id"]
                project["report_status"] = chosen.get("status")
            previous = _latest([r for r in matches if r["stale"] and r.get("status") == "completed"])
            if previous:
                project["previous_report_id"] = previous["report_id"]
    projects.sort(key=lambda p: p.get("created_at") or "", reverse=True)
    return {"projects": projects, "simulations": simulations, "reports": reports}


def create_app(root=None, store=None, engine=None, port=3888):
    root = Path(root or Path(__file__).resolve().parents[1]).resolve()
    data_root = Path(os.environ.get("MIROFISH_DATA_ROOT", root)).resolve()
    store = store or ConfigStore(data_root)
    engine = engine or EngineManager(root, store, data_root=data_root)
    started = time.time()
    app = Flask(__name__, static_folder=None)
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = 55 * 1024 * 1024
    app.config["STUDIO_STORE"] = store
    app.config["STUDIO_ENGINE"] = engine
    from .autobackup import AutoBackup
    app.config["STUDIO_AUTOBACKUP"] = AutoBackup(data_root)
    app.config["STUDIO_DATA_ROOT"] = data_root
    backup_lock = threading.Lock()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{x}" for x in allowed_hosts}
    # Server mode for the mobile app: reached only through the TLS proxy,
    # every API call needs a login token, the desktop web UI is not served.
    remote = os.environ.get("MIROFISH_REMOTE") == "1"
    app_origins: set[str] = set()
    auth = None
    if remote:
        from .remote_auth import AuthError, RemoteAuth
        auth = RemoteAuth(data_root)
        app.config["STUDIO_REMOTE_AUTH"] = auth
        allowed_hosts |= {h.strip() for h in os.environ.get("MIROFISH_PUBLIC_HOSTS", "").split(",") if h.strip()}
        app_origins = {o.strip() for o in os.environ.get(
            "MIROFISH_APP_ORIGINS", "https://localhost,http://localhost,capacitor://localhost").split(",") if o.strip()}
        allowed_origins |= app_origins
        allowed_origins.update("https://" + host for host in allowed_hosts
                               if host in os.environ.get("MIROFISH_PUBLIC_HOSTS", "").split(","))

    def gateway_token():
        return getattr(getattr(engine, "gateway", None), "token", "") or ""

    def sync_gateway():
        """Push the latest Vertex keys to the local gateway; never blocks or fails a request."""
        sync = getattr(engine, "sync_vertex_gateway", None)
        if sync is None:
            return
        try:
            sync()
        except Exception as error:
            logging.getLogger("studio").warning("Vertex gateway sync failed: %s", type(error).__name__)

    def client_ip():
        return request.headers.get("X-Real-IP") or request.remote_addr or "?"

    def ok(data=None):
        return jsonify(success=True, data=data)

    def payload():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise ValueError("请提交有效的配置内容。")
        return value

    @app.before_request
    def local_boundary():
        if request.host not in allowed_hosts:
            return jsonify(success=False, error="请通过本地工作台地址访问。"), 403
        origin = request.headers.get("Origin")
        if origin and origin not in allowed_origins:
            return jsonify(success=False, error="不允许其他网站访问本地配置。"), 403
        if remote:
            if request.method == "OPTIONS":
                return Response(status=204)
            if request.path.startswith(("/studio-api/", "/api/")) and request.path != "/studio-api/auth/login":
                if not auth.check(request.headers.get("Authorization")):
                    return jsonify(success=False, error="登录已失效，请重新登录。", code="auth"), 401
            elif request.path != "/studio-health" and not request.path.startswith("/studio-api/"):
                return jsonify(success=False, error="接口不存在。"), 404
        if request.path.startswith("/studio-api/"):
            if request.headers.get("X-MiroFish-Studio") != "1":
                return jsonify(success=False, error="请从工作台操作。"), 403
            if request.content_length and request.content_length > 1024 * 1024:
                return jsonify(success=False, error="配置请求过大。"), 413
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.path.startswith("/api/"):
            if request.headers.get("X-MiroFish-Studio") != "1":
                return jsonify(success=False, error="请从工作台操作。"), 403

    @app.after_request
    def privacy_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        origin = request.headers.get("Origin")
        if remote and origin in app_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, X-MiroFish-Studio"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            response.headers["Access-Control-Max-Age"] = "7200"   # 浏览器最多缓存 2 小时，减少预检往返
        if request.path.startswith(("/studio-api/", "/api/")):
            response.headers["Cache-Control"] = "no-store"
            if response.is_json:
                from .redaction import redact_payload
                data = response.get_json()
                error_response = response.status_code >= 400 or (isinstance(data, dict) and data.get("success") is False)
                response.set_data(app.json.dumps(redact_payload(data, root=root,
                    extra_secrets=(getattr(engine, "token", ""), gateway_token()),
                    strip_sensitive_fields=error_response)))
        return response

    @app.errorhandler(Exception)
    def safe_error(error):
        if isinstance(error, HTTPException):
            return jsonify(success=False, error="请求无效或页面不存在。"), error.code
        if isinstance(error, (ValueError, EngineError)):
            return jsonify(success=False, error=str(error)), 409 if isinstance(error, EngineError) else 400
        # Exception/provider bodies can contain credentials and are never sent
        # to the browser or a plaintext diagnostic log.
        logging.getLogger("studio").error("Operation failed: %s", type(error).__name__)
        return jsonify(success=False, error="操作未完成，请检查配置或稍后重试。"), 500

    if remote:
        @app.post("/studio-api/auth/login")
        def auth_login():
            data = request.get_json(silent=True) or {}
            try:
                return ok(auth.login(data.get("password", ""), client_ip(), data.get("device", "")))
            except AuthError as error:
                return jsonify(success=False, error=str(error), code="auth"), error.status

        @app.post("/studio-api/auth/logout")
        def auth_logout():
            auth.logout(request.headers.get("Authorization"))
            return ok({"message": "已退出登录。"})

        @app.get("/studio-api/auth/me")
        def auth_me():
            return ok({"remote": True})

    @app.get("/studio-health")
    def health():
        return jsonify(service="MiroFish Studio", version=VERSION, api_level=API_LEVEL,
                       min_app_api=MIN_APP_API)

    @app.get("/studio-api/config")
    def config():
        return ok(store.public())

    @app.get("/studio-api/status")
    def status():
        from .operations import snapshot
        cfg = store.public()
        state = engine.status()
        records = record_inventory(data_root)
        current = next((m for m in cfg["models"] if m["id"] == cfg["active_model_id"]), {})
        current_zep = next((m for m in cfg["zep"] if m["id"] == cfg["active_zep_id"]), {})
        vertex_pool = None
        if current.get("provider") == "vertex":
            vertex_pool = getattr(engine, "vertex_health", lambda: [])()
        pool_health = {}
        try:
            from .zep_pool import get_health
            pool_health = get_health(data_root)
        except (ImportError, OSError, ValueError):
            pass
        return ok({"version": VERSION, "api_level": API_LEVEL, "min_app_api": MIN_APP_API, "engine": state, "operations": snapshot(data_root),
            "counts": {k: len(v) for k, v in records.items()},
            "active_model": {k: current.get(k, "") for k in ("name", "model", "base_url", "provider")},
            "vertex_pool": vertex_pool,
            "router": getattr(engine, "router_health", lambda: None)(),
            "zep": {"active_name": current_zep.get("name", "未配置"), "auto_rotate": cfg["auto_zep"],
                    "available": sum(bool(z.get("enabled") and z.get("has_key")) for z in cfg["zep"]),
                    "total": len(cfg["zep"]), "health": pool_health},
            "busy": state.get("busy", False), "uptime_seconds": int(time.time() - started),
            "automatic_backup": app.config["STUDIO_AUTOBACKUP"].status(),
            "paths": {"data": str(data_root / "backend/uploads"), "backups": str(data_root / "record_backups")}})

    @app.post("/studio-api/models")
    def save_model():
        data = payload()
        with engine.lock:
            active_edit = bool(data.get("id") and data["id"] == store.public()["active_model_id"])
            if active_edit:
                engine.ensure_idle()
            before = store._snapshot()
            try:
                result = store.save_model(data)
                if active_edit and engine.status().get("healthy"):
                    engine.model_snapshot()
                    engine.apply_config()
            except ConfigApplyUncertain:
                raise
            except Exception:
                store._restore(before)
                raise
            finally:
                sync_gateway()
            return ok(result)

    @app.post("/studio-api/routing")
    def save_routing():
        """Default order plus per-work orders. Applies live: the router reads it on the next call."""
        result = store.save_routing(payload())
        sync_gateway()
        return ok(result)

    @app.delete("/studio-api/models/<identifier>")
    def delete_model(identifier):
        with engine.lock:
            if identifier == store.public()["active_model_id"] and engine.status().get("healthy"):
                raise EngineError("当前模型正被引擎使用，请先切换预设或停止引擎。")
            deleted = store.delete_model(identifier)
            sync_gateway()
            return ok(deleted)

    @app.post("/studio-api/models/<identifier>/activate")
    def activate_model(identifier):
        with engine.lock:
            engine.ensure_idle()
            before = store._snapshot()
            try:
                result = store.activate_model(identifier)
                engine.model_snapshot()
                engine.apply_config()
            except ConfigApplyUncertain:
                raise
            except Exception:
                store._restore(before)
                raise
            finally:
                sync_gateway()
            return ok(result)

    def draft_provider(data):
        if data.get("id"):
            saved = next((m for m in store.public()["models"] if m["id"] == data["id"]), None)
            return saved["provider"] if saved else "openai"
        return data.get("provider", "openai")

    def vertex_test_profile(data):
        """Saved keys (enabled, or the ones named in key_ids) plus unsaved add_keys, in memory only."""
        saved = None
        if data.get("id"):
            saved = store.vertex_runtime(data["id"], only_enabled_keys=False, require_enabled=False)
            if saved is None:
                raise ValueError("所选配置不是 Vertex 配置，或已不存在。")
        wanted = data.get("key_ids")
        if wanted is not None and (not isinstance(wanted, list) or any(not isinstance(v, str) for v in wanted)):
            raise ValueError("key_ids 必须是密钥编号列表。")
        keys = [{"id": k["id"], "key": k["key"], "key_hint": k["key_hint"]} for k in (saved["keys"] if saved else [])
                if (k["id"] in wanted if wanted is not None else k["enabled"])]
        extra = data.get("add_keys", [])
        if not isinstance(extra, list):
            raise ValueError("add_keys 必须是密钥列表。")
        extra = [_text(v, "API Key", maximum=16384, empty=False) for v in extra]
        if isinstance(data.get("key"), str) and data["key"].strip():
            extra.append(data["key"].strip())
        known = {k["key"] for k in keys}
        for raw in extra:
            if raw not in known:
                known.add(raw)
                keys.append({"id": f"draft_{len(keys) + 1}", "key": raw, "key_hint": _key_hint(raw)})
        pick = lambda field, default: data[field] if field in data else (saved or {}).get(default, "")
        return {"model": pick("model", "model"), "vertex_project": pick("vertex_project", "project"),
                "vertex_location": pick("vertex_location", "location") or "global", "keys": keys}

    def model_draft():
        data = payload()
        profile = store.runtime_model(data["id"]) if data.get("id") else {}
        new_key = data.get("key")
        if "base_url" in data and profile.get("key") and not (isinstance(new_key, str) and new_key.strip()):
            require_new_key_for_new_endpoint(profile.get("base_url"), data["base_url"])
        for field in ("base_url", "model", "name"):
            if field in data:
                profile[field] = data[field]
        if data.get("key"):
            profile["key"] = data["key"]
        return profile

    @app.post("/studio-api/models/discover")
    def discover_models():
        if draft_provider(payload()) == "vertex":
            try:
                keys = [k["key"] for k in vertex_test_profile(payload()).get("keys", [])]
            except ValueError:  # ConfigError is a ValueError
                keys = []
            return ok(connectivity.discover_vertex_models(keys))  # upstream first, built-in fallback
        return ok(connectivity.discover_models(model_draft()))

    @app.post("/studio-api/models/test")
    def test_model():
        data = payload()
        if draft_provider(data) == "vertex":
            return ok(connectivity.test_vertex(vertex_test_profile(data)))
        return ok(connectivity.test_model(model_draft()))

    @app.post("/studio-api/zep")
    def save_zep():
        data = payload()
        with engine.lock:
            # The Zep pool reloads saved connections, so updates to existing
            # credentials wait until background work has finished.
            if data.get("id"):
                engine.ensure_idle()
            before = store._snapshot()
            try:
                result = store.save_zep(data)
                if data.get("id") == before["active_zep_id"] and engine.status().get("healthy"):
                    engine.apply_config()
            except ConfigApplyUncertain:
                raise
            except Exception:
                store._restore(before)
                raise
            return ok(result)

    @app.delete("/studio-api/zep/<identifier>")
    def delete_zep(identifier):
        with engine.lock:
            if engine.status().get("healthy"):
                raise EngineError("删除 Zep 连接前请停止引擎，以免影响已有图谱。可先将它停用。")
            return ok(store.delete_zep(identifier))

    @app.post("/studio-api/zep/<identifier>/activate")
    def activate_zep(identifier):
        with engine.lock:
            engine.ensure_idle()
            before = store._snapshot()
            try:
                result = store.activate_zep(identifier)
                engine.apply_config()
            except ConfigApplyUncertain:
                raise
            except Exception:
                store._restore(before)
                raise
            return ok(result)

    @app.post("/studio-api/zep/test")
    def test_zep():
        data = payload()
        profile = store.runtime_zep(data["id"]) if data.get("id") else {}
        if data.get("key"):
            profile["key"] = data["key"]
        return ok(connectivity.test_zep(profile))

    @app.post("/studio-api/settings")
    def settings():
        value = payload().get("auto_zep")
        if not isinstance(value, bool):
            raise ValueError("自动轮换设置无效。")
        with engine.lock:
            store.set_auto_zep(value)
        return ok(store.public())

    @app.post("/studio-api/engine/<action>")
    def engine_action(action):
        if action == "start":
            return ok(engine.start())
        if action == "stop":
            return ok(engine.stop())
        if action == "restart":
            with engine.lock:
                engine.stop()
                return ok(engine.start())
        raise ValueError("未知引擎操作。")

    @app.post("/studio-api/quit")
    def quit_studio():
        shutdown = app.config.get("STUDIO_SHUTDOWN")
        if remote:
            raise EngineError("服务器上的工作台由系统服务管理，不能从手机退出。可以停止推演引擎。")
        if shutdown is None:
            raise EngineError("当前启动方式不支持退出，请先停止引擎。")
        engine.stop()
        def finish():
            app.config["STUDIO_AUTOBACKUP"].stop()
            shutdown()
        threading.Thread(target=finish, daemon=True).start()
        return ok({"message": "工作台已退出，配置与记录已保留。再次使用时双击桌面入口。"})

    @app.get("/studio-api/records")
    def records():
        return ok(record_inventory(data_root))

    @app.get("/studio-api/backups")
    def backups():
        import record_backup
        return ok([{"name": p.name, "size": p.stat().st_size, "kind": backup_kind(p.name),
                    "created_at": datetime.fromtimestamp(p.stat().st_mtime).isoformat()}
                   for p in record_backup.list_backups(root=data_root)])

    def backup_kind(name):
        if name.startswith("records-pre-restore-"):
            return "pre-restore"
        return "auto" if name.startswith("records-auto-") else "manual"

    def checked_backup_name(name):
        if not isinstance(name, str) or not re.fullmatch(r"records-[\w-]+\.zip", name):
            raise ValueError("请选择工作台中的有效备份。")
        return name

    def backup_path(name):
        path = (data_root / "record_backups" / name).resolve()
        if path.parent != (data_root / "record_backups").resolve() or not path.is_file():
            raise ValueError("备份不存在。")
        return path

    # ``path`` so that traversal attempts reach the name check instead of a bare 404.
    @app.delete("/studio-api/backups/<path:name>")
    def backup_delete(name):
        import record_backup
        checked_backup_name(name)
        # The guard also keeps the automatic pruning thread from racing this unlink.
        with backup_lock, record_backup.backup_guard(root=data_root):
            backup_path(name).unlink()
        return ok({"deleted": name})

    @app.post("/studio-api/backups/create")
    def backup_create():
        import record_backup
        with backup_lock:
            path = record_backup.create_backup(root=data_root)
            manifest = record_backup.verify_backup(path)
            return ok({"name": path.name, "file_count": manifest["file_count"],
                       "message": "备份已创建并通过完整性校验。"})

    @app.post("/studio-api/backups/restore")
    def backup_restore():
        import record_backup
        name = checked_backup_name(payload().get("name", ""))
        with engine.lock, backup_lock:
            state = engine.status()
            if state.get("state") != "stopped" or state.get("healthy") or state.get("owned"):
                raise EngineError("请先停止引擎，再恢复记录。")
            path = backup_path(name)
            record_backup.verify_backup(path)
            before = record_backup.create_backup("pre-restore", root=data_root)
            manifest, _ = record_backup.restore_backup(path, root=data_root)
            return ok({"file_count": manifest["file_count"], "previous_backup": before.name,
                "restore_notes": manifest.get("restore_notes", []),
                "missing_zep_profile_ids": manifest.get("missing_zep_profile_ids", []),
                "zep_bindings_restored": manifest.get("zep_bindings_restored", False),
                "message": "本地记录已恢复，恢复前的记录已另行备份。云端图谱仍需原 Zep 连接；中断的推演不会自动续跑。"})

    @app.get("/studio-api/logs")
    def logs():
        # Show operational lines only, never model prompts, provider responses,
        # authentication headers or arbitrary backend log tails.
        lines = []
        log_path = data_root / "studio_data/engine.log"
        if log_path.exists():
            with log_path.open("rb") as f:
                f.seek(max(0, log_path.stat().st_size - 64000))
                text = f.read().decode("utf-8", errors="replace")
            for line in text.splitlines():
                match = re.search(r'"(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD) [^\r\n]* HTTP/1\.[01]" (\d{3})', line)
                if match:
                    lines.append(f"{match.group(1)} 请求 · HTTP {match.group(2)}")
                elif "启动完成" in line or "MiroFish Backend" in line:
                    lines.append("推演引擎已启动")
                elif "采访环境仍可用" in line:
                    lines.append("推演已结束，采访环境保留中")
        return ok({"lines": lines[-70:]})

    @app.route("/api/<path:path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    def proxy(path):
        state = engine.status()
        if not state.get("healthy"):
            return jsonify(success=False, error="推演引擎尚未就绪，请返回工作台启动。"), 503
        if needs_submission_gate(request.method, path):
            # Configuration changes and request submission share one gate. It is
            # held until the engine has accepted a background task into TaskManager.
            with engine.lock:
                engine.ensure_config_current()
                return forward(path)
        if needs_synced_config(request.method, path) and not state.get("configuration_synced"):
            raise ConfigApplyUncertain(CONFIG_NOT_SYNCED)
        return forward(path)

    def forward(path):
        try:
            upstream = engine.request(request.method, "/api/" + path,
                params=list(request.args.items(multi=True)), content=request.get_data(),
                headers={k: v for k, v in request.headers if k.lower() in
                         {"content-type", "accept", "accept-language"}}, timeout=300)
        except httpx.HTTPError:
            return jsonify(success=False, error="引擎暂时没有响应。已提交的任务可能仍在运行，请先查看进度，不要重复提交。"), 502
        headers = {k: v for k, v in upstream.headers.items() if k.lower() in
                   {"content-type", "content-disposition"}}
        return Response(upstream.content, status=upstream.status_code, headers=headers)

    @app.get("/")
    @app.get("/<path:path>")
    def frontend(path=""):
        # A control-panel installer can carry the UI separately while using
        # an existing MiroFish source directory for records and the engine.
        # Keep the source-tree path as the default for development/full builds.
        dist = Path(os.environ.get("MIROFISH_STUDIO_FRONTEND_ROOT", root / "frontend/dist")).resolve()
        candidate = (dist / path).resolve()
        if candidate.is_relative_to(dist.resolve()) and candidate.is_file():
            return send_from_directory(dist, path)
        if path.startswith(("studio-api/", "api/")):
            return jsonify(success=False, error="接口不存在。"), 404
        if not (dist / "index.html").is_file():
            return "工作台界面尚未构建，请运行安装修复。", 503
        return send_from_directory(dist, "index.html")

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=3888)
    parser.add_argument("--no-auto-start", action="store_true")
    args = parser.parse_args()
    app = create_app(port=args.port)
    server = make_server("127.0.0.1", args.port, app, threaded=True)
    app.config["STUDIO_SHUTDOWN"] = server.shutdown
    # Bring the Vertex gateway up before any engine start when a Vertex model is active.
    try:
        app.config["STUDIO_ENGINE"].sync_vertex_gateway()
    except Exception as error:
        logging.getLogger("studio").warning("Vertex gateway start deferred: %s", type(error).__name__)
    if not args.no_auto_start:
        def auto_start():
            try:
                app.config["STUDIO_ENGINE"].start()
            except Exception as error:
                logging.getLogger("studio").info("Auto-start deferred: %s", type(error).__name__)
        threading.Thread(target=auto_start, daemon=True).start()
    automatic_backup = app.config["STUDIO_AUTOBACKUP"]
    automatic_backup.start()
    try:
        server.serve_forever()
    finally:
        automatic_backup.stop()


if __name__ == "__main__":
    main()
