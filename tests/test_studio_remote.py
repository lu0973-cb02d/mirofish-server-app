"""Server mode for the mobile app: login gate, CORS, lockout, Linux key vault."""

from __future__ import annotations

import os
import stat
import types

import pytest

from local_studio import remote_auth, server
from local_studio.config_store import ConfigError, ConfigStore, KeyFileCodec

from tests.test_studio_server import FakeEngine, FixtureCodec

PUBLIC = "https://mf.example.test:8443"
APP = "https://localhost"
H = {"X-MiroFish-Studio": "1"}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.setenv("MIROFISH_REMOTE", "1")
    monkeypatch.setenv("MIROFISH_PUBLIC_HOSTS", "mf.example.test:8443")
    monkeypatch.setattr(remote_auth, "_SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1, "dklen": 32})
    store = ConfigStore(tmp_path, codec=FixtureCodec())
    monkeypatch.setattr("local_studio.config_store.ConfigStore", lambda root: store)
    app = server.create_app(root=tmp_path, store=store, engine=FakeEngine(store))
    app.config["TESTING"] = True
    app.config["STUDIO_REMOTE_AUTH"].set_password("correct-horse-battery")
    return types.SimpleNamespace(app=app, client=app.test_client(), root=tmp_path)


def req(r, path, method="GET", headers=None, body=None, base=PUBLIC):
    return r.client.open(path, method=method, base_url=base, headers={**H, **(headers or {})}, json=body)


def login(r, password="correct-horse-battery", ip="1.2.3.4"):
    return req(r, "/studio-api/auth/login", "POST", {"Origin": APP, "X-Real-IP": ip},
               {"password": password, "device": "test"})


def test_api_requires_login(remote):
    assert req(remote, "/studio-api/config").status_code == 401
    assert req(remote, "/api/simulation/history").status_code == 401


def test_login_then_access_and_logout(remote):
    res = login(remote)
    assert res.status_code == 200
    session = res.get_json()["data"]["session"]
    assert len(session) == 64
    auth = {"Authorization": "Bearer " + session}
    assert req(remote, "/studio-api/config", headers=auth).status_code == 200
    assert req(remote, "/studio-api/auth/logout", "POST", auth).status_code == 200
    assert req(remote, "/studio-api/config", headers=auth).status_code == 401


def test_logging_out_while_the_file_cannot_be_read_keeps_the_password(remote, monkeypatch):
    def refused(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    session = login(remote).get_json()["data"]["session"]
    with monkeypatch.context() as patch:
        patch.setattr(type(remote.root), "read_text", refused)
        remote.app.config["STUDIO_REMOTE_AUTH"].logout("Bearer " + session)
    assert login(remote).status_code == 200


def test_token_stored_only_as_hash(remote):
    session = login(remote).get_json()["data"]["session"]
    text = (remote.root / "studio_data/remote_auth.json").read_text(encoding="utf-8")
    assert session not in text and "correct-horse-battery" not in text


def test_wrong_password_locks_after_five(remote):
    for _ in range(5):
        assert login(remote, "nope-nope-nope").status_code in (401, 429)
    assert login(remote).status_code == 429          # locked even with the right password
    assert login(remote, ip="5.6.7.8").status_code == 200  # other addresses unaffected


def test_cors_only_for_app_origin(remote):
    pre = req(remote, "/studio-api/config", "OPTIONS", {"Origin": APP})
    assert pre.status_code == 204 and pre.headers["Access-Control-Allow-Origin"] == APP
    assert pre.headers["Access-Control-Max-Age"] == "7200"   # 少一次跨洋往返
    bad = req(remote, "/studio-api/config", "OPTIONS", {"Origin": "https://evil.example"})
    assert bad.status_code == 403


def test_unknown_host_rejected_and_desktop_ui_hidden(remote):
    assert req(remote, "/studio-api/auth/login", "POST", base="https://other.example").status_code == 403
    assert req(remote, "/").status_code == 404


def test_password_change_signs_out_everyone(remote):
    session = login(remote).get_json()["data"]["session"]
    remote.app.config["STUDIO_REMOTE_AUTH"].set_password("another-long-secret")
    assert req(remote, "/studio-api/config", headers={"Authorization": "Bearer " + session}).status_code == 401


def test_quit_refused_in_remote_mode(remote):
    session = login(remote).get_json()["data"]["session"]
    res = req(remote, "/studio-api/quit", "POST", {"Authorization": "Bearer " + session})
    assert res.status_code == 409


def test_local_mode_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("MIROFISH_REMOTE", raising=False)
    store = ConfigStore(tmp_path, codec=FixtureCodec())
    app = server.create_app(root=tmp_path, store=store, engine=FakeEngine(store))
    client = app.test_client()
    assert client.get("/studio-api/config", base_url="http://127.0.0.1:3888", headers=H).status_code == 200
    assert client.post("/studio-api/auth/login", base_url="http://127.0.0.1:3888", headers=H).status_code in (404, 405)


def test_keyfile_codec_roundtrip(tmp_path):
    key = tmp_path / "vault" / "vault.key"
    codec = KeyFileCodec(key)
    secret = "fixture-secret-value-123"
    blob = codec.encrypt(secret)
    assert blob.startswith("fernet:v1:") and secret not in blob
    assert KeyFileCodec(key).decrypt(blob) == secret
    if os.name != "nt":
        assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_keyfile_codec_rejects_loose_permissions(tmp_path):
    key = tmp_path / "vault.key"
    KeyFileCodec(key)
    os.chmod(key, 0o644)
    with pytest.raises(ConfigError):
        KeyFileCodec(key)


def test_keyfile_codec_wrong_key_fails_closed(tmp_path):
    blob = KeyFileCodec(tmp_path / "a.key").encrypt("x")
    with pytest.raises(ConfigError):
        KeyFileCodec(tmp_path / "b.key").decrypt(blob)


@pytest.mark.skipif(os.name == "nt", reason="Linux venv symlink layout")
def test_linux_engine_uses_venv_python_not_resolved_base(tmp_path):
    # 回归：解析符号链接会跳过虚拟环境，引擎报 No module named 'flask'
    from local_studio.engine import EngineManager
    base = tmp_path / "base-python"; base.write_text("")
    venv_bin = tmp_path / "backend/.venv/bin"; venv_bin.mkdir(parents=True)
    (venv_bin / "python").symlink_to(base)
    manager = EngineManager.__new__(EngineManager)
    manager.root = tmp_path
    assert manager._python_path() == (venv_bin / "python").absolute()
    assert manager._python_path() != base.resolve()
