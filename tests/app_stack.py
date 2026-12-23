"""真工作台和真引擎，只有模型服务、Zep 和模拟脚本是假的，给模拟器里的手机 App 连。

用法：app_stack.py <空目录> <证书> <私钥>。准备好后打印 ready，一直运行到被结束。
"""
import os
import signal
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HARNESS = REPO / "backend/tests/e2e"
PORT, PASSWORD = 8443, "only-for-the-emulator"

ENGINE = f'''
import runpy, sys
sys.path[:0] = [{str(REPO / "backend")!r}, {str(HARNESS)!r}]
import pytest
from conftest import ENTITIES, RELATIONS
from fake_zep import FakeZep
FakeZep(ENTITIES, RELATIONS).install(pytest.MonkeyPatch())
from app.services.simulation_runner import SimulationRunner
SimulationRunner.SCRIPTS_DIR = {str(HARNESS / "stub_scripts")!r}
runpy.run_path({str(REPO / "backend/run.py")!r}, run_name="__main__")
'''


def link(source, target, *skip):
    target.mkdir(parents=True)
    for item in source.iterdir():
        if item.name not in skip:
            (target / item.name).symlink_to(item)


def main(folder, certificate, key):
    root, data = folder / "root", folder / "data"
    link(REPO, root, "backend", ".git")
    link(REPO / "backend", root / "backend", "run.py", "uploads", "logs")
    (root / "backend/run.py").write_text(ENGINE, encoding="utf-8")
    data.mkdir()
    os.environ.update(MIROFISH_REMOTE="1", MIROFISH_PUBLIC_HOSTS=f"127.0.0.1:{PORT}", MIROFISH_DATA_ROOT=str(data),
                      MIROFISH_VAULT_KEY_FILE=str(folder / "vault.key"), STUB_ROUND_DELAY="2")
    sys.path[:0] = [str(REPO), str(REPO / "backend"), str(HARNESS)]
    from conftest import install_report_routes, install_standard_routes
    from fake_llm import FakeLLM
    from local_studio import server
    from local_studio.config_store import ConfigStore
    from local_studio.engine import EngineManager
    from werkzeug.serving import run_simple

    llm = install_report_routes(install_standard_routes(FakeLLM()))
    llm.route("report-chat", contains="你是一个简洁高效的模拟预测助手", respond="假模型的回答")
    llm.start()
    store = ConfigStore(data)
    store.activate_model(store.save_model({"name": "Fake", "base_url": llm.base_url, "model": "fake", "key": "fake-key"})["id"])
    store.activate_zep(store.save_zep({"name": "Fake", "key": "fake-key"})["id"])
    engine = EngineManager(root, store, data_root=data)
    app = server.create_app(root=root, store=store, engine=engine, port=PORT)
    app.config["STUDIO_REMOTE_AUTH"].set_password(PASSWORD)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    try:
        engine.start()
        print("ready", flush=True)
        run_simple("127.0.0.1", PORT, app, threaded=True, ssl_context=(certificate, key))
    finally:
        engine.stop()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), *sys.argv[2:])
