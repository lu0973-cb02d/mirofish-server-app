"""Atomic, Windows-user-bound credential storage for the local Studio.

Only ``runtime_*`` and ``zep_candidates`` return secrets; they are backend-only
interfaces. ``public`` and every mutation return an explicit public whitelist.
"""

from __future__ import annotations

import base64
import copy
import ctypes
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit


class ConfigError(ValueError):
    """A safe, user-readable configuration error without credential contents."""


class _SecretStorageError(ConfigError):
    """Distinguish a vault failure from a skippable malformed legacy profile."""


class SecretCodec(Protocol):
    def encrypt(self, plaintext: str) -> str: ...
    def decrypt(self, ciphertext: str) -> str: ...


class DPAPICodec:
    """Current-user Windows DPAPI, without any plaintext fallback."""

    _PREFIX = "dpapi:v1:"

    def __init__(self) -> None:
        if os.name != "nt":
            raise ConfigError("密钥保险箱需要 Windows DPAPI；当前环境不支持安全保存。")

    @staticmethod
    def _transform(raw: bytes, *, decrypt: bool) -> bytes:
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        source_buffer = ctypes.create_string_buffer(raw)
        source = DATA_BLOB(len(raw), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
        destination = DATA_BLOB()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
        function.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(DATA_BLOB)]
        function.restype = wintypes.BOOL
        try:
            # CRYPTPROTECT_UI_FORBIDDEN; omitting LOCAL_MACHINE binds to this user.
            if not function(ctypes.byref(source), None, None, None, None, 1,
                            ctypes.byref(destination)):
                raise ConfigError("Windows 无法保护或解锁密钥，请使用原来的 Windows 用户账户。")
            return ctypes.string_at(destination.pbData, destination.cbData)
        finally:
            ctypes.memset(source_buffer, 0, len(raw))
            if destination.pbData:
                ctypes.memset(destination.pbData, 0, destination.cbData)
                kernel32.LocalFree(destination.pbData)

    def encrypt(self, plaintext: str) -> str:
        try:
            return self._PREFIX + base64.b64encode(
                self._transform(plaintext.encode("utf-8"), decrypt=False)
            ).decode("ascii")
        except ConfigError:
            raise
        except Exception:
            raise ConfigError("Windows 密钥加密失败，未保存配置。") from None

    def decrypt(self, ciphertext: str) -> str:
        if not isinstance(ciphertext, str) or not ciphertext.startswith(self._PREFIX):
            raise ConfigError("密钥保险箱格式无效，未读取任何明文密钥。")
        try:
            raw = base64.b64decode(ciphertext[len(self._PREFIX):], validate=True)
            return self._transform(raw, decrypt=True).decode("utf-8")
        except ConfigError:
            raise
        except Exception:
            raise ConfigError("密钥解锁失败，请使用原来的 Windows 用户账户。") from None


class KeyFileCodec:
    """Linux server vault: Fernet encryption with a key file readable only by the service user.

    The key file lives outside the records directory, so record backups never
    contain it. Anyone with root on the server can still read both files; this
    protects against copied configs and backups, not against the server owner.
    """

    _PREFIX = "fernet:v1:"

    def __init__(self, key_file: Path | str) -> None:
        from cryptography.fernet import Fernet

        path = Path(key_file)
        try:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(Fernet.generate_key())
            if os.name != "nt" and path.stat().st_mode & 0o077:
                raise ConfigError("密钥文件权限过宽，请改为仅服务账号可读（600）。")
            self._fernet = Fernet(path.read_bytes().strip())
        except ConfigError:
            raise
        except Exception:
            raise ConfigError("无法读取服务器密钥文件，未读取任何明文密钥。") from None

    def encrypt(self, plaintext: str) -> str:
        try:
            return self._PREFIX + self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
        except Exception:
            raise ConfigError("密钥加密失败，未保存配置。") from None

    def decrypt(self, ciphertext: str) -> str:
        if not isinstance(ciphertext, str) or not ciphertext.startswith(self._PREFIX):
            raise ConfigError("密钥保险箱格式无效，未读取任何明文密钥。")
        try:
            return self._fernet.decrypt(ciphertext[len(self._PREFIX):].encode("ascii")).decode("utf-8")
        except Exception:
            raise ConfigError("密钥解锁失败，服务器密钥文件可能已更换。") from None


def default_codec() -> SecretCodec:
    """DPAPI on Windows; on a server, an explicitly configured key file. Never plaintext."""
    if os.name == "nt":
        return DPAPICodec()
    key_file = os.environ.get("MIROFISH_VAULT_KEY_FILE", "").strip()
    if not key_file:
        raise ConfigError("服务器未配置密钥文件（MIROFISH_VAULT_KEY_FILE），无法安全保存密钥。")
    return KeyFileCodec(key_file)


PROVIDER_PRESETS = (
    {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1", "model": ""},
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    {"id": "qwen", "name": "阿里云百炼", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    {"id": "gemini", "name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "model": ""},
    {"id": "openrouter", "name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "model": ""},
    {"id": "ollama", "name": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": ""},
    {"id": "vertex", "name": "Google Vertex AI (API Key)", "base_url": "https://aiplatform.googleapis.com",
     "model": "gemini-3.8-flash", "provider": "vertex"},
    {"id": "custom", "name": "自定义兼容接口", "base_url": "", "model": ""},
)

# Vertex AI (API-key mode) is reached through the local gateway, never directly by the engine.
VERTEX_BASE_URL = "https://aiplatform.googleapis.com"
VERTEX_MODEL_PATTERN = re.compile(r"^gemini-[A-Za-z0-9._-]+$")
VERTEX_PROJECT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
VERTEX_LOCATION_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
VERTEX_MAX_KEYS = 50
# Built-in picker list when Google does not return one. Source: Vertex AI model
# pages (docs.cloud.google.com/vertex-ai/generative-ai/docs/models and
# learn/model-versions), checked 2026-11-29. Text/chat models only; models past
# their Vertex retirement date (2.5 series on 2026-10-20, 3.6 Flash on
# 2026-11-19) are left out. Newest first.
VERTEX_MODEL_CANDIDATES = (
    "gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon",
    "gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite", "gemini-3.1-pro-preview", "gemini-3-flash-preview",
)
# Upstream list entries that are not chat models (image, speech, live, video,
# embeddings) or need a separate allowlist; hidden from the picker.
VERTEX_NON_CHAT = re.compile(r"(image|tts|live|audio|embedding|omni|transcribe|robotics|nano-banana|cyber)", re.I)

# Kinds of work that can pick their own ordered model chain. A kind without its
# own chain follows ``default``. The engine reaches each kind through its own
# route on the local model router (``/r/<kind>/v1``).
ROUTE_TASKS = (
    {"id": "simulation", "name": "推演", "desc": "推演里各个角色发帖、评论、互动"},
    {"id": "report", "name": "报告生成", "desc": "写分析报告和报告里的检索小结"},
    {"id": "chat", "name": "对话", "desc": "报告助手问答和推演后的角色采访"},
    {"id": "prep", "name": "环境准备", "desc": "生成人设和推演参数"},
    {"id": "graph", "name": "图谱/本体", "desc": "从资料里提取本体和图谱结构"},
)
ROUTE_TASK_IDS = tuple(task["id"] for task in ROUTE_TASKS)
ROUTE_MAX_ITEMS = 8

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_ID = re.compile(r"^[a-zA-Z0-9_-]{1,96}$")


def _text(value: Any, label: str, *, maximum: int = 256, empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{label}必须是文字。")
    result = value.strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in result):
        raise ConfigError(f"{label}不能包含换行或控制字符。")
    if len(result) > maximum or (not empty and not result):
        raise ConfigError(f"请填写有效的{label}。")
    return result


def _boolean(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ConfigError(f"{label}必须是开关值。")
    return value


def normalize_base_url(value: Any) -> str:
    """Accept OpenAI-compatible origins/paths, correcting pasted endpoint suffixes."""
    address = _text(value, "Base URL", maximum=2048, empty=False)
    if any(character.isspace() for character in address) or "\\" in address:
        raise ConfigError("Base URL 不能包含空格或反斜杠。")
    try:
        parsed = urlsplit(address)
        if (parsed.scheme.lower() not in {"https", "http"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or "?" in address or "#" in address):
            raise ValueError
        _ = parsed.port
        path = parsed.path.rstrip("/")
        for suffix in ("/chat/completions", "/models"):
            if path.lower().endswith(suffix):
                path = path[:-len(suffix)].rstrip("/")
                break
        return urlunsplit((parsed.scheme.lower(), parsed.netloc, path, "", ""))
    except ValueError:
        raise ConfigError("请填写 http:// 或 https:// 开头的接口地址，不要包含账户、密码、查询参数或片段。") from None


def runs_here(base_url: str) -> bool:
    """A model server on this very machine. It usually takes no key."""
    return urlsplit(base_url).hostname in {"localhost", "127.0.0.1", "::1"}


def require_new_key_for_new_endpoint(saved_url: Any, new_url: Any) -> None:
    """A saved key only ever goes to the scheme, host and port it was saved for."""
    def endpoint(value):
        parsed = urlsplit(normalize_base_url(value))
        port = parsed.port if parsed.port is not None else {"http": 80, "https": 443}[parsed.scheme]
        return parsed.scheme, parsed.hostname.lower(), port

    if endpoint(saved_url) != endpoint(new_url):
        raise ConfigError("接口地址换了主机，请重新填写 API Key。已保存的密钥只会发给原来的地址。")


def _key_hint(key: str) -> str:
    # Short test/local tokens must not be disclosed in their entirety.
    return "••••" + (key[-4:] if len(key) > 4 else "") if key else ""


class ConfigStore:
    def __init__(self, root: Path | str, *, codec: SecretCodec | None = None) -> None:
        self.root = Path(root).resolve()
        self.directory = self.root / "studio_data"
        self.path = self.directory / "config.json"
        self.codec = codec if codec is not None else default_codec()
        with _LOCKS_GUARD:
            self._thread_lock = _LOCKS.setdefault(os.path.normcase(str(self.path)), threading.RLock())

    @contextmanager
    def _locked(self):
        with self._thread_lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            handle = (self.directory / ".config.lock").open("a+b")
            acquired = False
            try:
                if handle.seek(0, os.SEEK_END) == 0:
                    handle.write(b"0")
                    handle.flush()
                deadline = time.monotonic() + 10
                while not acquired:
                    handle.seek(0)
                    try:
                        if os.name == "nt":
                            import msvcrt
                            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        acquired = True
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise ConfigError("配置正在由另一个操作保存，请稍后重试。") from None
                        time.sleep(0.05)
                yield
            finally:
                if acquired:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()

    @staticmethod
    def _empty() -> dict:
        return {"version": 1, "active_model_id": "", "active_zep_id": "",
                "auto_zep": True, "models": [], "zep": []}

    def _load(self) -> dict:
        if not self.path.exists():
            return self._empty()
        try:
            if self.path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
                raise ValueError
            if type(data.get("auto_zep")) is not bool:
                raise ValueError
            for field in ("active_model_id", "active_zep_id"):
                if not isinstance(data.get(field), str):
                    raise ValueError
            for kind in ("models", "zep"):
                if not isinstance(data.get(kind), list):
                    raise ValueError
                seen = set()
                for item in data[kind]:
                    if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                            or not _ID.fullmatch(item["id"]) or item["id"] in seen
                            or type(item.get("enabled")) is not bool
                            or not isinstance(item.get("key_enc"), str)
                            or not isinstance(item.get("key_hint"), str)
                            or any(name in item for name in ("key", "api_key", "password"))):
                        raise ValueError
                    if item["key_hint"] and (not item["key_hint"].startswith("••••")
                                              or len(item["key_hint"]) not in {4, 8}):
                        raise ValueError
                    _text(item["key_hint"], "密钥提示", maximum=8)
                    seen.add(item["id"])
                    _text(item.get("name"), "配置名称", maximum=120, empty=False)
                    if kind == "models":
                        normalize_base_url(item.get("base_url"))
                        _text(item.get("model"), "模型名称")
                        self._validate_vertex_item(item)
                    else:
                        _text(item.get("group"), "项目分组", maximum=120)
            if "routing" in data:
                self._check_routing(data["routing"], data["models"])
            return data
        except (OSError, UnicodeError, ValueError, TypeError):
            raise ConfigError("配置文件格式无效或无法读取。原文件已保留，请先修复配置文件。") from None

    @staticmethod
    def _validate_vertex_item(item: dict) -> None:
        """Strict on-disk shape of a model entry; legacy entries have no provider and are OpenAI."""
        provider = item.get("provider", "openai")
        if provider not in {"openai", "vertex"}:
            raise ValueError
        if provider == "openai":
            return
        if (item.get("base_url") != VERTEX_BASE_URL or not isinstance(item.get("model"), str)
                or not VERTEX_MODEL_PATTERN.fullmatch(item["model"])):
            raise ValueError
        project, location = item.get("vertex_project", ""), item.get("vertex_location", "global")
        if (not isinstance(project, str) or (project and not VERTEX_PROJECT_PATTERN.fullmatch(project))
                or not isinstance(location, str) or not VERTEX_LOCATION_PATTERN.fullmatch(location)):
            raise ValueError
        keys = item.get("keys")
        if not isinstance(keys, list) or len(keys) > VERTEX_MAX_KEYS:
            raise ValueError
        seen = set()
        for entry in keys:
            if (not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
                    or not _ID.fullmatch(entry["id"]) or entry["id"] in seen
                    or type(entry.get("enabled")) is not bool
                    or not isinstance(entry.get("key_enc"), str) or not entry["key_enc"]
                    or not isinstance(entry.get("key_hint"), str)
                    or any(name in entry for name in ("key", "api_key", "password"))):
                raise ValueError
            if entry["key_hint"] and (not entry["key_hint"].startswith("••••")
                                      or len(entry["key_hint"]) not in {4, 8}):
                raise ValueError
            seen.add(entry["id"])
        # The legacy single-key fields mirror the first key so generic checks keep working.
        if (item["key_enc"] != (keys[0]["key_enc"] if keys else "")
                or item["key_hint"] != (keys[0]["key_hint"] if keys else "")):
            raise ValueError

    # routing -------------------------------------------------------------
    @staticmethod
    def _check_chain(chain: Any, models: list, label: str) -> list:
        """Validate one ordered chain of ``{"source", "model"}`` items and return a clean copy."""
        if not isinstance(chain, list):
            raise ConfigError(f"{label}必须是列表。")
        if len(chain) > ROUTE_MAX_ITEMS:
            raise ConfigError(f"{label}最多放 {ROUTE_MAX_ITEMS} 个模型。")
        by_id = {item["id"]: item for item in models}
        result, seen = [], set()
        for entry in chain:
            if not isinstance(entry, dict) or set(entry) - {"source", "model"}:
                raise ConfigError(f"{label}里有格式不对的条目。")
            source = entry.get("source")
            if not isinstance(source, str) or source not in by_id:
                raise ConfigError(f"{label}里引用的模型来源不存在，请刷新后重试。")
            model = _text(entry.get("model", ""), "模型名称")
            if by_id[source].get("provider", "openai") == "vertex" and model \
                    and not VERTEX_MODEL_PATTERN.fullmatch(model):
                raise ConfigError("Vertex 只能使用 Gemini 系列模型。")
            effective = model or by_id[source]["model"]
            if (source, effective) in seen:
                raise ConfigError(f"{label}里同一个模型重复出现了。")
            seen.add((source, effective))
            result.append({"source": source, "model": model})
        return result

    @classmethod
    def _check_routing(cls, routing: Any, models: list) -> dict:
        if not isinstance(routing, dict) or set(routing) - {"default", *ROUTE_TASK_IDS}:
            raise ConfigError("分析顺序的格式不正确。")
        clean = {"default": cls._check_chain(routing.get("default", []), models, "默认顺序")}
        names = {task["id"]: task["name"] for task in ROUTE_TASKS}
        for task in ROUTE_TASK_IDS:
            chain = routing.get(task)
            if chain is None:
                continue
            chain = cls._check_chain(chain, models, f"“{names[task]}”的顺序")
            if chain:  # an empty custom chain means "follow the default order"
                clean[task] = chain
        return clean

    @staticmethod
    def _effective_routing(data: dict) -> dict:
        """Routing as used at runtime; older files fall back to the single active model."""
        routing = data.get("routing")
        if isinstance(routing, dict):
            default = [dict(item) for item in routing.get("default", [])]
            tasks = {task: [dict(item) for item in routing[task]] if routing.get(task) else None
                     for task in ROUTE_TASK_IDS}
        else:
            default = [{"source": data["active_model_id"], "model": ""}] if data["active_model_id"] else []
            tasks = {task: None for task in ROUTE_TASK_IDS}
        return {"default": default, "tasks": tasks}

    @classmethod
    def _sync_active(cls, data: dict) -> None:
        """Materialize routing and keep ``active_model_id`` = first enabled source of the default order."""
        if not isinstance(data.get("routing"), dict):
            data["routing"] = {"default": cls._effective_routing(data)["default"]}
        known = {item["id"]: item for item in data["models"]}
        for name in list(data["routing"]):
            data["routing"][name] = [item for item in data["routing"][name] if item["source"] in known]
            if name != "default" and not data["routing"][name]:
                del data["routing"][name]
        first = next((item["source"] for item in data["routing"]["default"]
                      if known[item["source"]]["enabled"]), "")
        data["active_model_id"] = first

    def save_routing(self, payload: Any) -> dict:
        """Replace the default order and every per-work order in one atomic save."""
        with self._locked():
            data = self._load()
            routing = self._check_routing(payload, data["models"])
            if data["models"] and not routing["default"]:
                raise ConfigError("默认顺序里至少要放一个模型。")
            data["routing"] = routing
            self._sync_active(data)
            self._save(data)
            return self._public_routing(data)

    @classmethod
    def _public_routing(cls, data: dict) -> dict:
        routing = cls._effective_routing(data)
        return {"default": routing["default"], "tasks": routing["tasks"]}

    def router_runtime(self) -> dict:
        """Backend-only, in-memory plaintext snapshot for the local model router.

        ``chains`` holds every kind of work (and ``default``) already resolved to an
        ordered list of ``{"source", "model"}``. A source whose key cannot be unlocked
        is still listed, with ``error`` set, so one broken entry never stops the rest.
        """
        with self._locked():
            data = self._load()
            routing = self._effective_routing(data)
            by_id = {item["id"]: item for item in data["models"]}
            chains = {"default": [], **{task: [] for task in ROUTE_TASK_IDS}}
            used = set()
            for name in chains:
                chain = routing["default"] if name == "default" else (routing["tasks"][name] or routing["default"])
                for entry in chain:
                    item = by_id.get(entry["source"])
                    if item is None:
                        continue
                    chains[name].append({"source": item["id"], "model": entry["model"] or item["model"]})
                    used.add(item["id"])
            sources = {}
            for identifier in used:
                item = by_id[identifier]
                provider = item.get("provider", "openai")
                source = {"id": identifier, "name": item["name"], "provider": provider,
                          "enabled": item["enabled"], "error": ""}
                try:
                    if provider == "vertex":
                        keys = []
                        for entry in item["keys"]:
                            if not entry["enabled"]:
                                continue
                            plain = self.codec.decrypt(entry["key_enc"])
                            _text(plain, "API Key", maximum=16384, empty=False)
                            keys.append({"id": entry["id"], "key": plain, "key_hint": entry["key_hint"]})
                        source.update(project=item.get("vertex_project", ""),
                                      location=item.get("vertex_location", "global"), keys=keys)
                    else:
                        key = self.codec.decrypt(item["key_enc"]) if item["key_enc"] else ""
                        _text(key, "API Key", maximum=16384)
                        source.update(base_url=item["base_url"], key=key)
                except Exception:
                    source.update(error="密钥解锁失败", keys=[], key="", base_url=item.get("base_url", ""))
                sources[identifier] = source
            return {"sources": sources, "chains": chains}

    def _save(self, data: dict) -> None:
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n",
                                             dir=self.directory, prefix=".config-", suffix=".tmp",
                                             delete=False) as handle:
                temporary = Path(handle.name)
                if os.name != "nt":
                    os.chmod(temporary, 0o600)
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise ConfigError("配置保存失败，原配置仍被保留。请检查目录写入权限。") from None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _public_item(item: dict, kind: str) -> dict:
        fields = ("id", "name", "base_url", "model", "enabled") if kind == "models" else (
            "id", "name", "group", "enabled")
        result = {name: item[name] for name in fields}
        result.update(has_key=bool(item["key_enc"]), key_hint=item["key_hint"] if item["key_enc"] else "")
        if kind == "models":
            result["provider"] = item.get("provider", "openai")
            if result["provider"] == "vertex":
                keys = item["keys"]
                result.update(vertex_project=item.get("vertex_project", ""),
                              vertex_location=item.get("vertex_location", "global"),
                              keys=[{"id": k["id"], "key_hint": k["key_hint"], "enabled": k["enabled"]}
                                    for k in keys],
                              has_key=any(k["enabled"] for k in keys),
                              key_hint=keys[0]["key_hint"] if keys else "")
        return result

    def public(self) -> dict:
        with self._locked():
            data = self._load()
            return {"version": 1, "active_model_id": data["active_model_id"],
                    "active_zep_id": data["active_zep_id"], "auto_zep": data["auto_zep"],
                    "models": [self._public_item(item, "models") for item in data["models"]],
                    "zep": [self._public_item(item, "zep") for item in data["zep"]],
                    "routing": self._public_routing(data),
                    "route_tasks": copy.deepcopy(list(ROUTE_TASKS)),
                    "presets": copy.deepcopy(list(PROVIDER_PRESETS))}

    @staticmethod
    def _selected_revision(data: dict) -> str:
        """Hash only the inputs the engine process itself holds; names/hints do not apply.

        Models are not part of it: the engine only knows the local model router, which
        picks up model, key and order changes live, so they never need an engine apply.
        """
        selected = {"llm": "model-router-v1"}
        for kind, active_field, fields in (
            ("zep", "active_zep_id", ("id", "group", "enabled", "key_enc")),
        ):
            selected[active_field] = data[active_field]
            item = next((item for item in data[kind] if item["id"] == data[active_field]), None)
            selected[kind] = {field: item[field] for field in fields} if item else None
        encoded = json.dumps(selected, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def runtime_revision(self) -> str:
        """Public-safe configuration fingerprint, computed without decrypting keys."""
        with self._locked():
            return self._selected_revision(self._load())

    def runtime_selection(self, expected_revision: str | None = None) -> dict:
        """Backend-only atomic snapshot of both selected profiles and their revision."""
        with self._locked():
            data = self._load()
            revision = self._selected_revision(data)
            if expected_revision is not None and expected_revision != revision:
                raise ConfigError("所选配置已变化，本次请求未应用。请刷新后重新启用预设。")
            zep = self._find(data, "zep", data["active_zep_id"])
            if not zep["enabled"]:
                raise ConfigError("所选配置已停用。")
            # ``model`` is the first enabled source of the default order: only used when
            # the engine runs without the local model router (direct, no fallback).
            model = next((item for item in data["models"] if item["id"] == data["active_model_id"]
                          and item["enabled"]), None)
            return {"revision": revision, "model": self._runtime_item(model, "models") if model else None,
                    "zep": self._runtime_item(zep, "zep")}

    def _snapshot(self) -> dict:
        """Internal encrypted rollback point, never a browser response."""
        with self._locked():
            return copy.deepcopy(self._load())

    def _restore(self, snapshot: dict) -> None:
        with self._locked():
            self._save(snapshot)

    @staticmethod
    def _find(data: dict, kind: str, identifier: Any) -> dict:
        if not isinstance(identifier, str) or not identifier:
            what = "模型" if kind == "models" else " Zep 连接"
            raise ConfigError(f"请先把一个{what}设为当前。" if data[kind] else f"请先添加一个{what}。")
        item = next((item for item in data[kind] if item["id"] == identifier), None)
        if item is None:
            raise ConfigError("所选配置不存在，可能已被删除，请刷新后重试。")
        return item

    def _prepare(self, payload: Any, kind: str, existing: dict | None = None) -> dict:
        if not isinstance(payload, dict):
            raise ConfigError("配置内容格式不正确。")
        previous = existing or {}
        name = _text(payload.get("name", previous.get("name", "")), "配置名称", maximum=120, empty=False)
        result = {"id": previous.get("id") or ("model_" if kind == "models" else "zep_") + uuid.uuid4().hex,
                  "name": name, "enabled": _boolean(payload.get("enabled", previous.get("enabled", True)), "启用状态"),
                  "key_enc": previous.get("key_enc", ""), "key_hint": previous.get("key_hint", "")}
        if kind == "models":
            provider = payload.get("provider", previous.get("provider", "openai"))
            if provider not in {"openai", "vertex"}:
                raise ConfigError("不支持的模型服务商。")
            if previous and previous.get("provider", "openai") != provider:
                raise ConfigError("不能更改已有配置的服务商，请新建一组配置。")
            if provider == "vertex":
                return self._prepare_vertex(payload, previous, result)
            result["base_url"] = normalize_base_url(payload.get("base_url", previous.get("base_url", "")))
            result["model"] = _text(payload.get("model", previous.get("model", "")), "模型名称")
        else:
            result["group"] = _text(payload.get("group", previous.get("group", "")), "项目分组", maximum=120)
        clear_key = _boolean(payload.get("clear_key", False), "清除密钥")
        key = _text(payload.get("key", ""), "API Key", maximum=16384)
        if clear_key and key:
            raise ConfigError("不能同时填写新密钥和清除密钥。")
        if kind == "models" and previous.get("key_enc") and not key and not clear_key:
            require_new_key_for_new_endpoint(previous["base_url"], result["base_url"])
        if clear_key:
            result.update(key_enc="", key_hint="")
        elif key:
            try:
                encrypted = self.codec.encrypt(key)
                if not isinstance(encrypted, str) or not encrypted or encrypted == key:
                    raise ValueError
            except Exception:
                raise _SecretStorageError("密钥加密失败，未保存配置。") from None
            result.update(key_enc=encrypted, key_hint=_key_hint(key))
        return result

    def _encrypt_key(self, key: str) -> str:
        try:
            encrypted = self.codec.encrypt(key)
            if not isinstance(encrypted, str) or not encrypted or encrypted == key:
                raise ValueError
            return encrypted
        except Exception:
            raise _SecretStorageError("密钥加密失败，未保存配置。") from None

    def _prepare_vertex(self, payload: dict, previous: dict, result: dict) -> dict:
        """Vertex entry: fixed base URL, Gemini-only model and a list of encrypted keys."""
        result["provider"] = "vertex"
        result["base_url"] = VERTEX_BASE_URL
        model = _text(payload.get("model", previous.get("model", "")), "模型名称")
        if not VERTEX_MODEL_PATTERN.fullmatch(model):
            raise ConfigError("Vertex 只能使用 Gemini 系列模型。")
        result["model"] = model
        project = _text(payload.get("vertex_project", previous.get("vertex_project", "")),
                        "Vertex 项目 ID", maximum=128)
        if project and not VERTEX_PROJECT_PATTERN.fullmatch(project):
            raise ConfigError("Vertex 项目 ID 格式不正确。")
        location = _text(payload.get("vertex_location", previous.get("vertex_location", "global")),
                         "Vertex 区域", maximum=40) or "global"
        if not VERTEX_LOCATION_PATTERN.fullmatch(location):
            raise ConfigError("Vertex 区域格式不正确，例如 global 或 us-central1。")
        result.update(vertex_project=project, vertex_location=location)

        keys = [dict(entry) for entry in previous.get("keys", [])]
        clear_key = _boolean(payload.get("clear_key", False), "清除密钥")
        additions = payload.get("add_keys", [])
        if not isinstance(additions, list):
            raise ConfigError("add_keys 必须是密钥列表。")
        additions = [_text(value, "API Key", maximum=16384, empty=False) for value in additions]
        single = _text(payload.get("key", ""), "API Key", maximum=16384)
        if single:
            additions.append(single)
        if clear_key and additions:
            raise ConfigError("不能同时填写新密钥和清除密钥。")
        removals = payload.get("remove_key_ids", [])
        if not isinstance(removals, list) or any(not isinstance(value, str) for value in removals):
            raise ConfigError("remove_key_ids 必须是密钥编号列表。")
        toggles = payload.get("key_enabled", {})
        if not isinstance(toggles, dict):
            raise ConfigError("key_enabled 必须是 {密钥编号: 开关} 形式。")
        for value in toggles.values():
            _boolean(value, "密钥启用状态")
        if clear_key:
            keys = []
        removed = set(removals)
        keys = [entry for entry in keys if entry["id"] not in removed]
        for entry in keys:
            if entry["id"] in toggles:
                entry["enabled"] = toggles[entry["id"]]
        if additions:
            try:
                known = {self.codec.decrypt(entry["key_enc"]) for entry in keys}
            except Exception:
                raise ConfigError("密钥解锁失败，请重新保存密钥或使用原来的 Windows 用户账户。") from None
            for key in additions:
                if key in known:
                    continue
                known.add(key)
                keys.append({"id": "key_" + uuid.uuid4().hex[:12], "key_enc": self._encrypt_key(key),
                             "key_hint": _key_hint(key), "enabled": True})
        if len(keys) > VERTEX_MAX_KEYS:
            raise ConfigError(f"一个配置最多保存 {VERTEX_MAX_KEYS} 把密钥。")
        result["keys"] = keys
        result.update(key_enc=keys[0]["key_enc"] if keys else "", key_hint=keys[0]["key_hint"] if keys else "")
        return result

    @staticmethod
    def _ready(item: dict | None, kind: str) -> bool:
        """Switched on, complete, and with what it takes to sign in."""
        if not item or not item["enabled"]:
            return False
        if kind == "zep":
            return bool(item["key_enc"])
        if item.get("provider") == "vertex":
            return bool(item["model"]) and any(key["enabled"] for key in item["keys"])
        return bool(item["model"] and (item["key_enc"] or runs_here(item["base_url"])))

    def _save_item(self, payload: Any, kind: str) -> dict:
        if not isinstance(payload, dict):
            raise ConfigError("配置内容格式不正确。")
        with self._locked():
            data = self._load()
            existing = self._find(data, kind, payload["id"]) if payload.get("id") else None
            was_ready = self._ready(existing, kind)
            item = self._prepare(payload, kind, existing)
            if existing is not None:
                data[kind][data[kind].index(existing)] = item
            else:
                data[kind].append(item)
            # With nothing selected, what has just become usable is put to use. Otherwise the user selects.
            now_ready = self._ready(item, kind) and not was_ready
            if kind == "models":
                self._sync_active(data)
                if now_ready and not data["routing"]["default"]:
                    data["routing"]["default"] = [{"source": item["id"], "model": ""}]
                    self._sync_active(data)
            elif now_ready and not data["active_zep_id"]:
                data["active_zep_id"] = item["id"]
            # Disabling an active Zep profile must never silently select another key.
            elif not item["enabled"] and data["active_zep_id"] == item["id"]:
                data["active_zep_id"] = ""
            self._save(data)
            return self._public_item(item, kind)

    def save_model(self, payload: dict) -> dict:
        return self._save_item(payload, "models")

    def save_zep(self, payload: dict) -> dict:
        return self._save_item(payload, "zep")

    def _delete(self, identifier: str, kind: str) -> bool:
        with self._locked():
            data = self._load()
            item = self._find(data, kind, identifier)
            if kind == "models":
                self._sync_active(data)  # materialize routing before the entry disappears
            data[kind].remove(item)
            if kind == "models":
                self._sync_active(data)
            elif data["active_zep_id"] == identifier:
                data["active_zep_id"] = ""
            self._save(data)
            return True

    def delete_model(self, identifier: str) -> bool:
        return self._delete(identifier, "models")

    def delete_zep(self, identifier: str) -> bool:
        return self._delete(identifier, "zep")

    def _activate(self, identifier: str, kind: str) -> dict:
        with self._locked():
            data = self._load()
            item = self._find(data, kind, identifier)
            if not item["enabled"]:
                raise ConfigError("请先启用这组配置。")
            if kind == "models" and not item["model"]:
                raise ConfigError("请先获取并选择模型，或手动填写模型名称。")
            if kind == "zep" and not item["key_enc"]:
                raise ConfigError("请先填写 Zep API Key。")
            if kind == "models" and item.get("provider", "openai") == "vertex" and not any(
                    k["enabled"] for k in item["keys"]):
                raise ConfigError("请先添加并启用至少一把 Vertex API Key。")
            if kind == "models":
                # "Use this model" = move it to the top of the default order.
                self._sync_active(data)
                chain = data["routing"]["default"]
                current = next((entry for entry in chain if entry["source"] == identifier), None)
                if current is not None:
                    chain.remove(current)
                chain.insert(0, current or {"source": identifier, "model": ""})
                del chain[ROUTE_MAX_ITEMS:]
                self._sync_active(data)
            else:
                data["active_zep_id"] = identifier
            self._save(data)
            return self._public_item(item, kind)

    def activate_model(self, identifier: str) -> dict:
        return self._activate(identifier, "models")

    def activate_zep(self, identifier: str) -> dict:
        return self._activate(identifier, "zep")

    def set_auto_zep(self, enabled: bool) -> bool:
        enabled = _boolean(enabled, "自动轮换")
        with self._locked():
            data = self._load()
            data["auto_zep"] = enabled
            self._save(data)
        return enabled

    def _runtime_item(self, item: dict, kind: str) -> dict:
        result = self._public_item(item, kind)
        result.pop("has_key")
        result.pop("key_hint")
        key_enc = item["key_enc"]
        if kind == "models" and item.get("provider", "openai") == "vertex":
            # Backend callers only see the first enabled key here; the whole pool goes
            # through ``vertex_runtime`` to the in-process gateway.
            first = next((k for k in item["keys"] if k["enabled"]), None)
            key_enc = first["key_enc"] if first else ""
        try:
            result["key"] = self.codec.decrypt(key_enc) if key_enc else ""
            _text(result["key"], "API Key", maximum=16384)
        except Exception:
            raise ConfigError("密钥解锁失败，请重新保存密钥或使用原来的 Windows 用户账户。") from None
        return result

    def _runtime(self, identifier: str | None, kind: str) -> dict:
        with self._locked():
            data = self._load()
            active_field = "active_model_id" if kind == "models" else "active_zep_id"
            item = self._find(data, kind, identifier if identifier is not None else data[active_field])
            if not item["enabled"]:
                raise ConfigError("所选配置已停用。")
            return self._runtime_item(item, kind)

    def runtime_model(self, id: str | None = None) -> dict:
        return self._runtime(id, "models")

    def runtime_zep(self, id: str | None = None) -> dict:
        return self._runtime(id, "zep")

    def vertex_runtime(self, identifier: str | None = None, *, only_enabled_keys: bool = True,
                       require_enabled: bool = True) -> dict | None:
        """Backend-only plaintext key list of a Vertex entry (default: the active one).

        Returns None when the entry is not a Vertex entry. The result only lives in memory.
        """
        with self._locked():
            data = self._load()
            target = identifier if identifier is not None else data["active_model_id"]
            if not target:
                return None
            item = next((m for m in data["models"] if m["id"] == target), None)
            if item is None or item.get("provider", "openai") != "vertex":
                return None
            if require_enabled and not item["enabled"]:
                return None
            keys = []
            for entry in item["keys"]:
                if only_enabled_keys and not entry["enabled"]:
                    continue
                try:
                    plain = self.codec.decrypt(entry["key_enc"])
                    _text(plain, "API Key", maximum=16384, empty=False)
                except Exception:
                    raise ConfigError("密钥解锁失败，请重新保存密钥或使用原来的 Windows 用户账户。") from None
                keys.append({"id": entry["id"], "key": plain, "key_hint": entry["key_hint"],
                             "enabled": entry["enabled"]})
            return {"id": item["id"], "model": item["model"], "project": item.get("vertex_project", ""),
                    "location": item.get("vertex_location", "global"), "keys": keys}

    def active_vertex(self) -> dict | None:
        return self.vertex_runtime()

    def zep_candidates(self) -> list[dict]:
        with self._locked():
            data = self._load()
            items = [item for item in data["zep"] if item["enabled"] and item["key_enc"]]
            items.sort(key=lambda item: item["id"] != data["active_zep_id"])
            return [self._runtime_item(item, "zep") for item in items]

    @staticmethod
    def _read_env(path: Path) -> dict[str, str]:
        values = {}
        if not path.exists():
            return values
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=\s*(.*)$", raw)
            if not match:
                continue
            name, value = match.groups()
            value = value.strip()
            if value[:1] in {"'", '"'}:
                quote = value[0]
                end = value.rfind(quote)
                value = value[1:end] if end > 0 else value[1:]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
            values[name] = value
        return values

    def import_legacy(self) -> dict:
        """Import once, deduplicating exact credentials; never alter the old files."""
        with self._locked():
            already_configured = self.path.exists()
            data = self._load()
            counts = {"models": 0, "zep": 0, "skipped": 0, "already_imported": False}
            if data.get("_legacy_imported") is True:
                counts["already_imported"] = True
                return counts
            original_model_id = data["active_model_id"]
            original_zep_id = data["active_zep_id"]
            try:
                env = self._read_env(self.root / ".env")
                legacy_path = self.root / "manager_config.json"
                legacy = json.loads(legacy_path.read_text(encoding="utf-8-sig")) if legacy_path.exists() else {}
                if not isinstance(legacy, dict):
                    raise ValueError
            except (OSError, UnicodeError, ValueError):
                raise ConfigError("旧配置无法读取。旧文件已保留，未进行迁移。") from None

            def add(payload: dict, kind: str) -> dict | None:
                try:
                    candidate = self._prepare(payload, kind)
                except _SecretStorageError:
                    raise
                except ConfigError:
                    counts["skipped"] += 1
                    return None
                key = _text(payload.get("key", ""), "API Key", maximum=16384)
                for present in data[kind]:
                    same_key = self._runtime_item(present, kind)["key"] == key
                    if same_key and (kind == "zep" or (
                            present["base_url"] == candidate["base_url"] and present["model"] == candidate["model"])):
                        return present
                data[kind].append(candidate)
                counts[kind] += 1
                return candidate

            models = legacy.get("keys", {})
            if isinstance(models, dict):
                for name, entry in models.items():
                    if not isinstance(entry, dict):
                        counts["skipped"] += 1
                        continue
                    item = add({"name": name, "base_url": entry.get("base_url", entry.get("base", "")),
                                "model": entry.get("model", ""), "key": entry.get("key", ""),
                                "enabled": entry.get("enabled", True)}, "models")
                    if item and name == legacy.get("provider") and not data["active_model_id"]:
                        data["active_model_id"] = item["id"]
            if env.get("LLM_BASE_URL"):
                item = add({"name": "当前模型（旧配置）", "base_url": env["LLM_BASE_URL"],
                            "model": env.get("LLM_MODEL_NAME", ""), "key": env.get("LLM_API_KEY", "")}, "models")
                if item and not original_model_id:
                    data["active_model_id"] = item["id"]
            profiles = legacy.get("zep_profiles", [])
            if isinstance(profiles, list):
                for entry in profiles:
                    if not isinstance(entry, dict):
                        counts["skipped"] += 1
                        continue
                    item = add({"name": entry.get("name", "旧 Zep 配置"), "key": entry.get("key", ""),
                                "enabled": entry.get("enabled", True), "group": entry.get("group", "")}, "zep")
                    if item and item["name"] == legacy.get("active_zep") and not data["active_zep_id"]:
                        data["active_zep_id"] = item["id"]
            if env.get("ZEP_API_KEY"):
                item = add({"name": "当前 Zep（旧配置）", "key": env["ZEP_API_KEY"]}, "zep")
                if item and not original_zep_id:
                    data["active_zep_id"] = item["id"]
            if not already_configured and type(legacy.get("auto_zep")) is bool:
                data["auto_zep"] = legacy["auto_zep"]
            data["_legacy_imported"] = True
            self._save(data)
            return counts
