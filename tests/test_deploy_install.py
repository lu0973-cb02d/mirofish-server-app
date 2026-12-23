"""deploy/server/install.sh 在临时目录里跑：系统命令全部换成假的。

脚本靠 ROOT 前缀改写所有系统路径；PATH 里只放假命令和几个基础工具，
所以即使跑测试的机器装了真的 nginx、systemctl、uv，也不会被调到。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("bash"),
    reason="安装脚本只在 Linux 服务器上运行",
)

REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / "deploy" / "server" / "install.sh"
GET = REPO / "deploy" / "server" / "get.sh"
MANAGE = REPO / "deploy" / "server" / "mirofish"
DOMAIN = "mf.example.com"

REAL_TOOLS = (
    "bash sh env mkdir cp mv rm ln cat sed awk grep tar gzip date chmod install "
    "sha256sum cut tr tail dirname mktemp cmp touch uname python3 rmdir find"
).split()

# 每个假命令先记一笔，行为由 $FAKE 目录里的开关文件控制
FAKES = {
    "id": "echo 0",
    "useradd": "exit 0",
    "chown": "exit 0",
    "ufw": "exit 0",
    "journalctl": "echo '日志内容'",
    "sleep": "exit 0",
    "runuser": 'case "$*" in *set-password) mkdir -p "$ROOT/var/lib/mirofish/data/studio_data"; '
               """echo '{"password": {}}' > "$ROOT/var/lib/mirofish/data/studio_data/remote_auth.json"; exit;; esac\n"""
               '[ ! -f "$FAKE/model_fail" ]',
    "certbot": 'for name; do :; done; cert="$ROOT/etc/letsencrypt/live/$name"; [ ! -f "$FAKE/certbot_fail" ] || exit 1; '
               'mkdir -p "$cert"; touch "$cert/fullchain.pem" "$cert/privkey.pem"',
    "nginx": '[ ! -f "$FAKE/nginx_fail" ]',
    "apt-get": '[ "$1" != install ] || { cp "$FAKE/nginx.stub" "$FAKE/bin/nginx"; '
               'mkdir -p "$ROOT/etc/nginx/sites-enabled"; touch "$ROOT/etc/nginx/sites-enabled/default"; }',
    "systemctl": '[ "$1" != is-active ] || [ -f "$FAKE/active" ]',
    "curl": 'case "$*" in *github.com*/archive/*) for out; do :; done; cp "$FAKE/download.tgz" "$out"; exit;; esac\n'
            '[ "$(cat "$ROOT/opt/mirofish/app/VERSION" 2>/dev/null)" != bad ]',
    "uv": '[ "$1" != sync ] || { mkdir -p .venv/bin && cp "$FAKE/python.stub" .venv/bin/python; }',
    "node": "echo v22.0.0",
    "npm": '[ ! -f "$FAKE/npm_fail" ] || exit 1\n'
           '[ "$1" != run ] || { mkdir -p dist && echo built > dist/index.html; }',
}


class Server:
    def __init__(self, base: Path):
        self.base = base
        self.root = base / "root"
        self.fake = base / "fake"
        self.bin = self.fake / "bin"
        self.bin.mkdir(parents=True)
        # 有些环境给 rm 之类套了一层保护脚本，它会再去 PATH 里找下一个同名程序；
        # 保护脚本照常生效，真正的程序放在后面的目录里供它调用
        self.next_bin = self.fake / "next"
        self.next_bin.mkdir()
        for name in REAL_TOOLS:
            found = [hit for folder in os.get_exec_path() if (hit := shutil.which(name, path=folder))]
            (self.bin / name).symlink_to(found[0])
            if len(found) > 1:
                (self.next_bin / name).symlink_to(found[-1])
        for name, body in FAKES.items():
            script = f'#!/bin/sh\necho "{name} $*" >> "$FAKE/calls"\n{body}\n'
            target = self.fake / "nginx.stub" if name == "nginx" else self.bin / name
            target.write_text(script, encoding="utf-8")
            target.chmod(0o755)
        python = self.fake / "python.stub"
        python.write_text('#!/bin/sh\n[ ! -f "$FAKE/engine_fail" ] || { echo ImportError >&2; exit 1; }\n', encoding="utf-8")
        python.chmod(0o755)
        cert = self.root / "etc/letsencrypt/live" / DOMAIN
        cert.mkdir(parents=True)
        (cert / "fullchain.pem").write_text("x")
        (cert / "privkey.pem").write_text("x")

    def preinstall_nginx(self):
        shutil.copy(self.fake / "nginx.stub", self.bin / "nginx")
        self.path("etc/nginx/sites-enabled").mkdir(parents=True, exist_ok=True)
        self.path("etc/nginx/sites-enabled/default").write_text("用户的默认站点")

    def path(self, relative: str) -> Path:
        return self.root / relative

    def read(self, relative: str) -> str:
        return self.path(relative).read_text(encoding="utf-8")

    def calls(self) -> list[str]:
        log = self.fake / "calls"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def forget_calls(self):
        (self.fake / "calls").unlink(missing_ok=True)

    def bundle(self, version: str, *, dist: bool = True, folder: str = "") -> Path:
        path = self.base / f"{version}.tar.gz"
        files = {
            "VERSION": version,
            "backend/pyproject.toml": "",
            "backend/uv.lock": 'name = "torch"\nversion = "2.9.1+cpu"\n',
            "local_studio/__init__.py": "",
            "mobile/package.json": "{}",
        }
        if dist:
            files["mobile/dist/index.html"] = f"web {version}"
        for source in (REPO / "deploy/server").iterdir():
            files[f"deploy/server/{source.name}"] = source.read_text(encoding="utf-8")
        with tarfile.open(path, "w:gz") as archive:
            for name, text in files.items():
                data = text.encode("utf-8")
                info = tarfile.TarInfo(folder + name)
                info.size, info.mode = len(data), 0o644
                archive.addfile(info, io.BytesIO(data))
        return path

    def environment(self, **extra) -> dict:
        assert self.root != Path("/")
        return {"PATH": f"{self.bin}{os.pathsep}{self.next_bin}", "ROOT": str(self.root), "FAKE": str(self.fake),
                "HEALTH_TIMEOUT": "0", "TMPDIR": str(self.base), "LANG": "C.UTF-8", **extra}

    def command(self, version: str, *flags: str, dist: bool = True) -> list[str]:
        return [str(self.bin / "bash"), str(INSTALL), str(self.bundle(version, dist=dist)), DOMAIN, *flags]

    def install(self, version: str, *flags: str, dist: bool = True, **env):
        return subprocess.run(self.command(version, *flags, dist=dist), env=self.environment(**env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", timeout=30)

    def run(self, *command: str, typed: str | None = None) -> subprocess.CompletedProcess:
        """typed 不是 None 时，像有人坐在终端前那样运行，并输入这些字。"""
        arguments = [str(self.bin / "bash"), *map(str, command)]
        if typed is None:
            return subprocess.run(arguments, env=self.environment(), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, encoding="utf-8", timeout=30)
        import pty

        controller, terminal = pty.openpty()
        try:
            os.write(controller, typed.encode())
            return subprocess.run(arguments, env=self.environment(), stdin=terminal, capture_output=True,
                                  text=True, encoding="utf-8", timeout=30)
        finally:
            os.close(controller)
            os.close(terminal)

    def previous_versions(self) -> list[Path]:
        return sorted(self.path("opt/mirofish").glob("app.prev.*"))

    def start_task(self):
        folder = self.path("var/lib/mirofish/data/backend/uploads/simulations/sim_1")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "run_state.json").write_text(
            json.dumps({"runner_status": "running", "process_pid": os.getpid()}))


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


def installed(server: Server, version: str = "v1") -> Server:
    result = server.install(version)
    assert result.returncode == 0, result.stderr
    (server.fake / "active").touch()
    server.forget_calls()
    return server


def test_fresh_install(server):
    result = server.install("v1")
    assert result.returncode == 0, result.stderr
    assert "安装完成" in result.stdout
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    assert server.read("opt/mirofish/app/web/index.html") == "web v1"
    assert server.read("etc/mirofish/studio.env") == f"MIROFISH_PUBLIC_HOSTS={DOMAIN}:8443\n"
    site = server.read("etc/nginx/sites-available/mirofish")
    assert DOMAIN in site and "__PUBLIC_NAME__" not in site
    assert server.path("etc/nginx/sites-enabled/mirofish").is_symlink()
    assert not server.path("etc/nginx/sites-enabled/default").exists()
    calls = server.calls()
    assert any(c.startswith("runuser -u mirofish") and "recsys_model.py --download" in c
               and f"HF_HOME={server.root}/var/lib/mirofish/huggingface" in c for c in calls)
    assert not any(c.startswith("uv pip") for c in calls)


def test_update_keeps_user_settings(server):
    installed(server)
    server.path("etc/nginx/sites-enabled/default").write_text("后来加的")
    with server.path("etc/mirofish/studio.env").open("a") as handle:
        handle.write("HF_ENDPOINT=https://mirror.example\n")
    with server.path("etc/nginx/sites-available/mirofish").open("a") as handle:
        handle.write("# 手动改的\n")

    result = server.install("v2", MIROFISH_TORCH_INDEX="https://download.pytorch.org/whl/cu128")
    assert result.returncode == 0, result.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v2"
    assert "HF_ENDPOINT=https://mirror.example" in server.read("etc/mirofish/studio.env")
    assert any("HF_ENDPOINT=https://mirror.example" in c for c in server.calls())
    assert any(c.startswith("uv pip install") and "torch==2.9.1" in c for c in server.calls())
    assert server.read("etc/mirofish/torch-index").strip().endswith("cu128")
    [copy] = server.path("etc/nginx").glob("mirofish.conf.user-*")
    assert "# 手动改的" in copy.read_text(encoding="utf-8")
    assert "# 手动改的" not in server.read("etc/nginx/sites-available/mirofish")
    assert server.path("etc/nginx/sites-enabled/default").exists()

    copy.unlink()
    for version in ("v3", "v4"):
        assert server.install(version, "--skip-model").returncode == 0
    assert not list(server.path("etc/nginx").glob("*.user-*"))
    assert [(p / "VERSION").read_text() for p in server.previous_versions()] == ["v2", "v3"]


def test_existing_nginx_keeps_default_site(server):
    server.preinstall_nginx()
    assert server.install("v1", "--skip-model").returncode == 0
    assert server.read("etc/nginx/sites-enabled/default") == "用户的默认站点"
    assert not any(c.startswith(("apt-get", "runuser")) for c in server.calls())


def test_nginx_check_failure_leaves_old_version_alone(server):
    installed(server)
    site = server.read("etc/nginx/sites-available/mirofish") + "# 手动改的\n"
    server.path("etc/nginx/sites-available/mirofish").write_text(site, encoding="utf-8")
    (server.fake / "nginx_fail").touch()

    result = server.install("v2")
    assert result.returncode != 0
    assert "安装完成" not in result.stdout
    assert "nginx 配置检查没有通过" in result.stderr
    assert server.read("etc/nginx/sites-available/mirofish") == site
    assert server.path("etc/nginx/sites-enabled/mirofish").is_symlink()
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    assert not any(c.startswith(("systemctl stop", "systemctl restart", "systemctl reload")) for c in server.calls())
    assert not server.path("opt/mirofish/app.new").exists()


def test_health_failure_rolls_back(server):
    installed(server)
    unit = server.path("etc/systemd/system/mirofish-studio.service")
    unit.write_text("旧的单元文件\n", encoding="utf-8")
    site = server.read("etc/nginx/sites-available/mirofish")

    result = server.install("bad")
    assert result.returncode != 0
    assert "安装完成" not in result.stdout
    assert "日志内容" in result.stderr and "服务运行正常" in result.stderr
    assert "journalctl -u mirofish-studio -n 30 --no-pager" in server.calls()
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    assert unit.read_text(encoding="utf-8") == "旧的单元文件\n"
    assert server.read("etc/nginx/sites-available/mirofish") == site
    assert not server.previous_versions()
    assert [c for c in server.calls() if c.startswith("systemctl restart")] == [
        "systemctl restart mirofish-studio"] * 2
    assert "systemctl reload nginx" not in server.calls()


def test_health_failure_on_first_install(server):
    result = server.install("bad")
    assert result.returncode != 0 and "安装完成" not in result.stdout
    assert not server.path("opt/mirofish/app").exists()
    assert not server.path("etc/systemd/system/mirofish-studio.service").exists()
    assert not server.path("etc/nginx/sites-enabled/mirofish").exists()


def test_running_task_blocks_noninteractive_update(server):
    installed(server)
    server.start_task()

    result = server.install("v2")
    assert result.returncode != 0
    assert "有 1 个任务正在运行" in result.stderr and "--force" in result.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    assert not any(c.startswith(("uv", "systemctl stop")) for c in server.calls())

    forced = server.install("v2", "--force")
    assert forced.returncode == 0, forced.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v2"


def test_an_engine_that_cannot_load_never_replaces_the_running_one(server):
    installed(server)
    (server.fake / "engine_fail").touch()
    server.forget_calls()

    result = server.install("v2")
    assert result.returncode != 0
    assert "ImportError" in result.stderr and "现有服务没有改动" in result.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    assert not any(c.startswith("systemctl") and "is-active" not in c for c in server.calls())


def test_open_interviews_are_mentioned_but_do_not_block(server):
    installed(server)
    server.start_task()
    folder = server.path("var/lib/mirofish/data/backend/uploads/simulations/sim_1")
    (folder / "run_state.json").write_text(json.dumps({"runner_status": "completed", "process_pid": os.getpid()}))
    assert "采访" not in server.install("v2").stderr
    (folder / "env_status.json").write_text(json.dumps({"status": "alive"}))

    result = server.install("v3")
    assert result.returncode == 0 and result.stderr.count("有 1 场推演现在还能采访角色") == 1


def test_a_graphics_card_is_mentioned_unless_a_build_was_chosen(server):
    card = server.bin / "nvidia-smi"
    card.write_text("#!/bin/sh\nexit 0\n")
    card.chmod(0o755)
    server.preinstall_nginx()
    assert "检测到 NVIDIA 显卡" in server.install("v1").stderr
    assert "检测到 NVIDIA 显卡" not in server.install("v2", MIROFISH_TORCH_INDEX="none").stderr


def test_pending_task_counts_only_while_service_runs(server):
    installed(server)
    tasks = server.path("var/lib/mirofish/data/backend/uploads/tasks")
    tasks.mkdir(parents=True)
    (tasks / "a.json").write_text(json.dumps({"status": "processing"}))
    (tasks / "b.json").write_text(json.dumps({"status": "completed"}))
    assert "有 1 个任务" in server.install("v2").stderr
    (server.fake / "active").unlink()
    assert server.install("v2").returncode == 0


def test_graph_writing_counts_although_the_simulation_process_has_exited(server):
    installed(server)
    server.start_task()
    finished = subprocess.Popen(["true"])
    finished.wait()
    run = server.path("var/lib/mirofish/data/backend/uploads/simulations/sim_1/run_state.json")
    run.write_text(json.dumps({"runner_status": "stopping", "process_pid": finished.pid}))

    assert "有 1 个任务正在运行" in server.install("v2").stderr
    # 服务没在运行时，写图谱的线程一定不在了
    (server.fake / "active").unlink()
    assert server.install("v2").returncode == 0


def test_task_started_during_dependency_install_blocks_the_switch(server):
    installed(server)
    uploads = server.path("var/lib/mirofish/data/backend/uploads/tasks")
    uv = server.bin / "uv"
    uv.write_text(uv.read_text(encoding="utf-8")
                  + f"mkdir -p '{uploads}' && echo '{{\"status\": \"processing\"}}' > '{uploads}/a.json'\n",
                  encoding="utf-8")

    result = server.install("v2")
    assert result.returncode != 0 and "有 1 个任务正在运行" in result.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    assert not any(c.startswith("systemctl stop") for c in server.calls())


def test_second_interrupt_does_not_cut_the_rollback_short(server):
    installed(server)
    systemctl = server.bin / "systemctl"
    # 每次停服务时都发一次 Ctrl-C：第一次触发回退，第二次落在回退过程中
    systemctl.write_text(systemctl.read_text(encoding="utf-8") + '[ "$1" != stop ] || kill -INT $PPID\n',
                         encoding="utf-8")

    result = server.install("v2", "--skip-model")
    assert result.returncode != 0
    assert "服务运行正常" in result.stderr
    assert "systemctl restart mirofish-studio" in server.calls()
    assert server.read("opt/mirofish/app/VERSION") == "v1"


@pytest.mark.parametrize("answer,updated", [("y", True), ("", False)])
def test_running_task_asks_in_terminal(server, answer, updated):
    installed(server)
    server.start_task()
    result = server.run(*server.command("v2")[1:], typed=answer + "\n")
    assert (result.returncode == 0) is updated, result.stderr
    assert server.read("opt/mirofish/app/VERSION") == ("v2" if updated else "v1")


def test_web_build_and_model_failures_do_not_stop_install(server):
    result = server.install("v1", "--skip-model", dist=False)
    assert result.returncode == 0, result.stderr
    assert server.read("opt/mirofish/app/web/index.html") == "built\n"

    (server.fake / "npm_fail").touch()
    (server.fake / "model_fail").touch()
    result = server.install("v2", dist=False)
    assert result.returncode == 0, result.stderr
    assert "网页版没有构建成功" in result.stderr and "推荐模型没有下载成功" in result.stderr
    assert "手机 App 不受影响" in server.read("opt/mirofish/app/web/index.html")
    assert "安装完成" in result.stdout


def test_bad_arguments_change_nothing(server):
    bash = str(server.bin / "bash")
    bundle = str(server.bundle("v1"))
    cases = {
        "缺少参数": [bundle],
        "找不到代码压缩包": [str(server.base / "none.tar.gz"), DOMAIN],
        "格式不对": [bundle, "https://mf.example.com"],
        "certbot": [bundle, "other.example.com"],
    }
    for message, arguments in cases.items():
        result = subprocess.run([bash, str(INSTALL), *arguments], env=server.environment(),
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert result.returncode != 0 and message in result.stderr, (arguments, result.stderr)
    assert not server.path("opt").exists() and not server.calls()


def test_the_archive_github_makes_and_the_remembered_domain(server):
    # GitHub 的包多一层目录；更新时不用再写域名
    assert "第一次安装要写域名" in server.run(INSTALL, server.bundle("v1")).stderr
    installed(server)
    result = server.run(INSTALL, server.bundle("v2", folder="mirofish-server-app-main/"))
    assert result.returncode == 0, result.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v2"
    assert server.read("etc/mirofish/studio.env") == f"MIROFISH_PUBLIC_HOSTS={DOMAIN}:8443\n"
    assert not server.path("opt/mirofish/app.inner").exists()


def test_a_missing_certificate_is_requested_when_someone_is_there(server):
    bundle, name = server.bundle("v1"), "new.example.com"
    assert "certbot" in server.run(INSTALL, bundle, name).stderr and not server.calls()
    (server.fake / "certbot_fail").touch()
    result = server.run(INSTALL, bundle, name, typed="")
    assert result.returncode != 0 and "80 端口" in result.stderr
    assert not server.path("opt").exists()
    (server.fake / "certbot_fail").unlink()
    result = server.run(INSTALL, bundle, name, typed="")
    assert result.returncode == 0, result.stderr
    assert f"certbot certonly --standalone -d {name}" in server.calls()
    assert name in server.read("etc/nginx/sites-available/mirofish")


def test_the_password_is_asked_for_once(server):
    def asked():
        return sum("set-password" in call for call in server.calls())

    result = server.install("v1")
    assert "mirofish password" in result.stdout and not asked()
    result = server.run(*server.command("v2")[1:], typed="")
    assert result.returncode == 0 and asked() == 1 and "还没有访问密码" not in result.stdout
    server.run(*server.command("v3")[1:], typed="")
    assert asked() == 1


def test_downloading_from_github(server):
    shutil.copy(server.bundle("v1", folder="mirofish-server-app-abc/"), server.fake / "download.tgz")
    result = server.run(GET, DOMAIN, "--ref", "claude/some-branch", "--skip-model")
    assert result.returncode == 0, result.stderr
    assert server.read("opt/mirofish/app/VERSION") == "v1"
    calls = server.calls()
    assert any("/archive/claude/some-branch.tar.gz" in call for call in calls)
    assert not any("--download" in call for call in calls)
    assert "--ref" in server.run(GET, DOMAIN, "--ref", "a b;c").stderr
    # 只剩测试自己建的目录，下载的东西都清掉了
    assert not [path for path in server.base.iterdir() if path.name.startswith("tmp")]


def test_a_backup_brings_a_new_server_back(server, tmp_path):
    installed(server)
    data = server.path("var/lib/mirofish")
    for name, text in {"data/studio_data/remote_auth.json": '{"password": {}}', "vault/vault.key": "钥匙",
                       "huggingface/model.bin": "可以重新下载"}.items():
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text(text, encoding="utf-8")
    settings = server.path("etc/mirofish/studio.env")
    settings.write_text(settings.read_text() + "HF_ENDPOINT=https://mirror.example\n")
    manage, backup = server.path("usr/local/bin/mirofish"), tmp_path / "全部.tgz"
    server.start_task()
    result = server.run(manage, "backup", backup)
    assert result.returncode == 0 and "1 个任务正在跑" in result.stderr, result.stderr
    assert backup.stat().st_mode & 0o077 == 0
    assert server.run(manage, "backup", backup).returncode != 0

    fresh = Server(tmp_path / "fresh")
    result = fresh.install("v2", "--restore", str(backup))
    assert result.returncode == 0, result.stderr
    assert "还没有访问密码" not in result.stdout
    assert fresh.read("var/lib/mirofish/vault/vault.key") == "钥匙"
    assert "HF_ENDPOINT=https://mirror.example" in fresh.read("etc/mirofish/studio.env")
    assert not fresh.path("var/lib/mirofish/huggingface").exists()
    assert not fresh.path("var/lib/mirofish/restore.tmp").exists()

    # 已经有数据时不覆盖；不是整机备份的文件不接受
    result = fresh.install("v3", "--restore", str(backup))
    assert result.returncode != 0 and "已经有数据" in result.stderr
    assert fresh.read("opt/mirofish/app/VERSION") == "v2"
    # 只移走数据、留下旧钥匙，备份里的 API 密钥就解不开，所以也不放
    fresh.path("var/lib/mirofish/data").rename(tmp_path / "移走的数据")
    result = fresh.install("v3", "--restore", str(backup))
    assert result.returncode != 0 and "vault 都移到别处" in result.stderr
    fresh.path("var/lib/mirofish/vault").rename(tmp_path / "移走的钥匙")
    result = fresh.install("v3", "--restore", str(backup))
    assert result.returncode == 0 and fresh.read("var/lib/mirofish/vault/vault.key") == "钥匙", result.stderr
    assert fresh.path("var/lib/mirofish/data/studio_data/remote_auth.json").is_file()
    other = Server(tmp_path / "other")
    result = other.install("v1", "--restore", str(other.bundle("x")))
    assert result.returncode != 0 and "不是整机备份" in result.stderr and not other.path("opt").exists()


def test_the_management_command_explains_itself(server):
    installed(server)
    manage = server.path("usr/local/bin/mirofish")
    assert manage.stat().st_mode & 0o777 == 0o755
    assert "mirofish <命令>" in server.run(manage).stdout
    assert server.run(manage, "nonsense").returncode == 2
    server.run(manage, "password")
    assert any("set-password" in call for call in server.calls())

    # 普通用户运行时改用 sudo，它不传环境变量；备份文件要归还给这个用户
    (server.bin / "id").write_text("#!/bin/sh\necho 1000\n", encoding="utf-8")
    (server.bin / "sudo").write_text('#!/bin/sh\necho "sudo $*" >> "$FAKE/calls"\n', encoding="utf-8")
    (server.bin / "sudo").chmod(0o755)
    user = server.environment(MIROFISH_TORCH_INDEX="https://torch.example/cu128") | {"ROOT": ""}
    subprocess.run([str(server.bin / "bash"), str(manage), "update", "--force"], env=user, timeout=30, check=True)
    assert server.calls()[-1] == f"sudo MIROFISH_TORCH_INDEX=https://torch.example/cu128 {manage} update --force"
    backup = server.base / "备份.tgz"
    subprocess.run([str(server.bin / "bash"), str(manage), "backup", str(backup)],
                   env=server.environment(SUDO_UID="1000", SUDO_GID="1001"), timeout=30, check=True, capture_output=True)
    assert server.calls()[-1] == f"chown 1000:1001 {backup}"

    # 换回 2.0 以后，那里的安装脚本一读进来就会开始安装
    old = server.path("opt/mirofish/app/deploy/server")
    (old / "get.sh").unlink()
    (old / "install.sh").write_text('touch "$FAKE/started"\n', encoding="utf-8")
    server.forget_calls()
    for command in (["update", "--force", "--skip-model"], ["password"], ["backup"]):
        result = server.run(manage, *command)
        assert result.returncode == 1 and "2.0 或更早" in result.stderr, result.stderr
    assert server.run(manage, "status").returncode == 0 and any("status" in call for call in server.calls())
    assert not (server.fake / "started").exists()
