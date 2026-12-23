"""在一次性的 Ubuntu 上把安装、更新、换回、备份、放回和卸载真的做一遍。

由 .github/workflows/server-install.yml 运行。它会装 nginx、建系统用户、改系统服务，不要在自己的服务器上运行。
要执行的命令尽量直接取自 README，写错了这里会失败。模型服务是假的，不花钱。

用法：sudo python3 tests/server_install_check.py <旧版压缩包> <仓库> <提交>
"""

from __future__ import annotations

import io
import json
import os
import pty
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend/tests/e2e"))
from fake_llm import FakeLLM  # noqa: E402

OLD, REPOSITORY, COMMIT = sys.argv[1:4]
NAME = "mirofish.example.com"
PASSWORD, NEW_PASSWORD = "one-time-machine-1", "one-time-machine-2"
CERT = Path(f"/etc/letsencrypt/live/{NAME}")
STATE = Path("/var/lib/mirofish")
README = (REPO / "README.md").read_text(encoding="utf-8")
VERSION = re.search(r'^VERSION = "(.+)"', (REPO / "local_studio/server.py").read_text(encoding="utf-8"), re.M)[1]
ONE_LINE = (f"curl -fsSL https://raw.githubusercontent.com/{REPOSITORY}/{COMMIT}/deploy/server/get.sh"
            f" | bash -s -- {NAME} --ref {COMMIT} --skip-model")


def step(text: str) -> None:
    print(f"\n######## {text}", flush=True)


def shell(command: str, *, fails: bool = False, **options) -> str:
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", command], text=True, encoding="utf-8",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options)
    print(result.stdout, flush=True)
    assert (result.returncode != 0) is fails, f"返回 {result.returncode}：{command}"
    return result.stdout


def in_terminal(command: str, *answers: tuple[str, str]) -> str:
    """像有人坐在终端前那样运行：看到提示才输入。"""
    waiting, seen, everything = list(answers), "", ""
    pid, terminal = pty.fork()
    if pid == 0:
        os.execvp("bash", ["bash", "-euo", "pipefail", "-c", command])
    while True:
        try:
            chunk = os.read(terminal, 65536).decode(errors="replace")
        except OSError:
            break
        if not chunk:
            break
        print(chunk, end="", flush=True)
        seen, everything = seen + chunk, everything + chunk
        if waiting and waiting[0][0] in seen:
            os.write(terminal, (waiting.pop(0)[1] + "\n").encode())
            seen = ""
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert code == 0 and not waiting, (code, waiting)
    return everything


def from_readme(heading: str) -> str:
    """README 里某一节的第一段命令。"""
    return re.search(rf"^### {heading}\n.*?```bash\n(.*?)```", README, re.S | re.M)[1]


class Client:
    def __init__(self, password: str):
        self.tls = ssl.create_default_context(cafile=str(CERT / "fullchain.pem"))
        self.token = ""
        self.token = self.post("/studio-api/auth/login", {"password": password, "device": "check"})["session"]

    def request(self, path: str, body: bytes | None = None, kind: str = "application/json"):
        headers = {"X-MiroFish-Studio": "1", "Content-Type": kind}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(f"https://{NAME}:8443{path}", data=body, headers=headers)
        try:
            with urllib.request.urlopen(request, context=self.tls, timeout=300) as response:
                return json.loads(response.read())["data"]
        except urllib.error.HTTPError as error:
            raise AssertionError(f"{path} 返回 {error.code}：{error.read().decode()}") from None

    def get(self, path: str):
        return self.request(path)

    def post(self, path: str, value: dict | None = None):
        return self.request(path, json.dumps(value or {}).encode())

    def upload(self, path: str, fields: dict, name: str, content: bytes):
        mark = uuid.uuid4().hex
        parts = [f'--{mark}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                 for key, value in fields.items()]
        parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                     "Content-Type: text/plain\r\n\r\n".encode() + content + b"\r\n")
        return self.request(path, b"".join(parts) + f"--{mark}--\r\n".encode(), f"multipart/form-data; boundary={mark}")


def running_version() -> str:
    tls = ssl.create_default_context(cafile=str(CERT / "fullchain.pem"))
    with urllib.request.urlopen(f"https://{NAME}:8443/studio-health", context=tls, timeout=10) as response:
        return json.loads(response.read())["version"]


def wait_running() -> None:
    shell("curl -fsS --retry 30 --retry-delay 1 --retry-connrefused http://127.0.0.1:3888/studio-health")


def prepare() -> None:
    # 检查机自带 nginx 和 Node，新服务器上没有
    shell("export DEBIAN_FRONTEND=noninteractive; apt-get update -qq; apt-get purge -y -qq 'nginx*' >/dev/null;"
          ' rm -f "$(command -v node)"; ! command -v nginx && ! command -v node')
    CERT.mkdir(parents=True)
    Path("/etc/letsencrypt/renewal-hooks/deploy").mkdir(parents=True)
    shell(f"openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN={NAME} -addext subjectAltName=DNS:{NAME}"
          f" -keyout {CERT}/privkey.pem -out {CERT}/fullchain.pem 2>&1 | tail -n 1")
    with open("/etc/hosts", "a", encoding="utf-8") as hosts:
        hosts.write(f"127.0.0.1 {NAME}\n")


def old_version(folder: Path) -> None:
    """2.0.0 的安装脚本在这两个 Ubuntu 上有两处过不去，先替它绕开：nginx 太旧，不认识单独的 http2 指令；
    系统自带 Python 3.12 时，uv 不会建它要改权限的 python 目录。"""
    Path("/opt/mirofish/python").mkdir(parents=True)
    source = folder / "old"
    source.mkdir()
    with tarfile.open(OLD) as archive:
        archive.extractall(source)
    site = source / "deploy/server/nginx-mirofish.conf"
    text = site.read_text(encoding="utf-8")
    site.write_text(text.replace("8443 ssl;", "8443 ssl http2;").replace("    http2 on;\n", ""), encoding="utf-8")
    shell(f"tar -czf {folder}/old.tgz -C {source} . && bash {source}/deploy/server/install.sh {folder}/old.tgz {NAME}")
    wait_running()


def broken_version(folder: Path) -> Path:
    """工作台一启动就退出的版本。"""
    path = folder / "broken.tgz"
    with tarfile.open(path, "w:gz") as archive:
        def leave_out(info):
            return None if Path(info.name).name in (".git", "node_modules", ".venv") else info
        archive.add(REPO, "mirofish", filter=leave_out)
        data = b"raise SystemExit('broken on purpose')\n"
        info = tarfile.TarInfo("mirofish/local_studio/server.py")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return path


def start_engine(client: Client) -> None:
    client.post("/studio-api/engine/start")
    deadline = time.time() + 180
    while not client.get("/studio-api/status")["engine"].get("healthy"):
        assert time.time() < deadline, "引擎没有启动起来"
        time.sleep(2)


def uninstall() -> None:
    shell(from_readme("卸载") + "\nrm -rf /var/lib/mirofish\nuserdel mirofish")
    left = [path for path in ("/opt/mirofish", "/etc/mirofish", STATE, "/usr/local/bin/mirofish",
                              "/etc/systemd/system/mirofish-studio.service") if Path(path).exists()]
    assert not left, left


def main() -> None:
    folder = Path("/root/mirofish-check")
    folder.mkdir()
    model = FakeLLM()
    model.route("ontology", contains="本体", respond={
        "entity_types": [{"name": name, "description": name, "attributes": [], "examples": []}
                         for name in ("Student", "Professor", "Person", "Organization")],
        "edge_types": [{"name": "TALKS_TO", "description": "x", "source_targets": [
            {"source": "Student", "target": "Professor"}], "attributes": []}],
        "analysis_summary": "检查用"})
    model.route("anything", respond="好")
    model.start()

    step("2.0.0 已经装在服务器上，设了密码，存了模型来源")
    prepare()
    old_version(folder)
    shell(f"cd /opt/mirofish/app && sudo -u mirofish env MIROFISH_DATA_ROOT={STATE}/data"
          " backend/.venv/bin/python -m local_studio.remote_auth set-password",
          input=f"{PASSWORD}\n{PASSWORD}\n")
    client = Client(PASSWORD)
    for kind, value in {"models": {"name": "假模型", "base_url": model.base_url, "model": "fake-model",
                                   "key": "sk-check-model-key", "enabled": True},
                        "zep": {"name": "假 Zep", "key": "z-check-zep-key", "enabled": True}}.items():
        saved = client.post(f"/studio-api/{kind}", value)
        client.post(f"/studio-api/{kind}/{saved['id']}/activate")

    step(f"用一条命令更新到 {VERSION}")
    shell(ONE_LINE)
    assert running_version() == VERSION
    config = client.get("/studio-api/config")
    assert [item["name"] for item in config["models"]] == ["假模型"], "登录状态和设置应该还在"

    step("在系统服务的限制下启动推演引擎，经过 nginx 上传资料并生成本体")
    start_engine(client)
    project = client.upload("/api/graph/ontology/generate", {
        "simulation_requirement": "学生怎么看新的选课方案", "project_name": "安装检查"},
        "背景.txt", ("教务处公布了新的选课方案，学生和老师都在讨论。" * 200).encode())
    assert any(route.name == "ontology" and route.hits for route in model.routes), "没有用上设置好的模型"
    print(json.dumps(project, ensure_ascii=False)[:300])
    page = shell(f"curl -fsS --cacert {CERT}/fullchain.pem https://{NAME}:8443/")
    assert "/assets/" in page, "网页版没有构建出来"

    step("新版本启动不了时换回原来的")
    output = shell(f"bash deploy/server/install.sh {broken_version(folder)} --skip-model", fails=True, cwd=REPO)
    assert "已换回原来的版本，服务运行正常" in output and running_version() == VERSION

    step("用 mirofish 命令更新、改密码、备份")
    shell(f"mirofish update --ref {COMMIT} --skip-model && mirofish status")
    in_terminal("mirofish password", ("新的访问密码", NEW_PASSWORD), ("再输入一次", NEW_PASSWORD))
    client = Client(NEW_PASSWORD)
    backup = folder / "backup.tgz"
    shell(f"mirofish backup {backup}")

    step("照 README 换回上一个版本")
    previous = sorted(Path("/opt/mirofish").glob("app.prev.*"))[-1].name.removeprefix("app.prev.")
    shell(from_readme("回到旧版本").replace("<时间>", previous))
    wait_running()
    assert running_version() == VERSION and client.get("/studio-api/config")["models"]

    step("照 README 卸载，再从备份装回来")
    uninstall()
    in_terminal(f"{ONE_LINE} --restore {backup}")
    client = Client(NEW_PASSWORD)
    start_engine(client)
    client.post("/studio-api/models/test", {"id": client.get("/studio-api/config")["models"][0]["id"]})
    projects = client.get("/api/graph/project/list")
    assert "安装检查" in json.dumps(projects, ensure_ascii=False), projects

    step("全新安装，按提示设置密码")
    uninstall()
    output = in_terminal(ONE_LINE, ("新的访问密码", PASSWORD), ("再输入一次", PASSWORD))
    assert f"安装完成：https://{NAME}:8443" in output and "还没有访问密码" not in output
    assert Client(PASSWORD).get("/studio-api/config")["models"] == []
    shutil.rmtree(folder)
    print("\n全部通过")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("只在 GitHub 的一次性机器上运行：它会改系统服务，还会删掉 /var/lib/mirofish。")
    main()
