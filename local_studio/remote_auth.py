"""Password login for the mobile app when the workbench runs on a server.

Only active when MIROFISH_REMOTE=1. The password is stored as a scrypt hash;
login tokens are random and only their SHA-256 hashes are kept on disk.

Set or change the password on the server (never through the network):
    python -m local_studio.remote_auth set-password
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path

TOKEN_TTL = 90 * 24 * 3600
MAX_TOKENS = 20
FAILS_PER_IP = 5
FAILS_GLOBAL = 30
LOCK_SECONDS = 15 * 60
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "ignore")).hexdigest()


class RemoteAuth:
    def __init__(self, data_root: Path | str):
        self.path = Path(data_root) / "studio_data" / "remote_auth.json"
        self.lock = threading.Lock()
        self.failures: dict[str, list[float]] = {}

    # ---- storage -------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("tokens", [])
                return data
        except (OSError, ValueError):
            pass
        return {"tokens": []}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent,
                                         prefix=".remote-auth-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            if os.name != "nt":
                os.chmod(temporary, 0o600)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)

    def has_password(self) -> bool:
        return bool(self._load().get("password"))

    def set_password(self, password: str) -> None:
        if len(password) < 10:
            raise AuthError("密码至少 10 位。", 400)
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
        with self.lock:
            data = self._load()
            data["password"] = {"salt": salt.hex(), "hash": digest.hex(), "set_at": int(time.time())}
            data["tokens"] = []  # changing the password signs out every phone
            self._save(data)

    # ---- login ---------------------------------------------------------
    def _recent(self, key: str, now: float) -> list[float]:
        values = [t for t in self.failures.get(key, []) if now - t < LOCK_SECONDS]
        self.failures[key] = values
        return values

    def login(self, password: str, ip: str, device: str = "") -> dict:
        now = time.time()
        with self.lock:
            if (len(self._recent(ip, now)) >= FAILS_PER_IP
                    or len(self._recent("*", now)) >= FAILS_GLOBAL):
                raise AuthError("密码错误次数过多，请 15 分钟后再试。", 429)
            data = self._load()
            stored = data.get("password")
            if not stored:
                raise AuthError("服务器还没有设置访问密码。", 503)
            if not isinstance(password, str) or not password or len(password) > 256:
                ok = False
            else:
                digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(stored["salt"]), **_SCRYPT)
                ok = hmac.compare_digest(digest.hex(), stored["hash"])
            if not ok:
                self.failures.setdefault(ip, []).append(now)
                self.failures.setdefault("*", []).append(now)
                left = max(0, FAILS_PER_IP - len(self._recent(ip, now)))
                raise AuthError(f"密码不对。还可以再试 {left} 次。" if left else "密码错误次数过多，请 15 分钟后再试。",
                                401 if left else 429)
            self.failures.pop(ip, None)
            token = secrets.token_hex(32)  # hex only, so response redaction never touches it
            tokens = [t for t in data["tokens"] if t.get("expires", 0) > now]
            tokens.append({"hash": _hash_token(token), "created": int(now), "expires": int(now + TOKEN_TTL),
                           "device": str(device)[:60]})
            data["tokens"] = tokens[-MAX_TOKENS:]
            self._save(data)
            return {"session": token, "expires": int(now + TOKEN_TTL)}

    def check(self, header: str | None) -> bool:
        if not header or not header.startswith("Bearer "):
            return False
        wanted = _hash_token(header[7:].strip())
        now = time.time()
        for item in self._load().get("tokens", []):
            if item.get("expires", 0) > now and hmac.compare_digest(item.get("hash", ""), wanted):
                return True
        return False

    def logout(self, header: str | None) -> None:
        if not header or not header.startswith("Bearer "):
            return
        wanted = _hash_token(header[7:].strip())
        with self.lock:
            data = self._load()
            kept = [t for t in data["tokens"] if t.get("hash") != wanted]
            # Nothing to remove may also mean that the file could not be read: writing would lose the password.
            if len(kept) < len(data["tokens"]):
                self._save({**data, "tokens": kept})


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] != ["set-password"]:
        print("用法: python -m local_studio.remote_auth set-password")
        return 2
    root = Path(os.environ.get("MIROFISH_DATA_ROOT", Path(__file__).resolve().parents[1]))
    first = getpass.getpass("新的访问密码（至少 10 位，输入时不显示）: ")
    second = getpass.getpass("再输入一次: ")
    if first != second:
        print("两次输入不一致，没有修改。")
        return 1
    try:
        RemoteAuth(root).set_password(first)
    except AuthError as error:
        print(str(error))
        return 1
    print("访问密码已设置。之前登录过的手机需要重新登录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
