"""docker stop signals only the first process; the simulations it started have to hear of it too."""
import signal
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

CHILD = """
import pathlib, signal, sys, time
def save(*_):
    pathlib.Path(sys.argv[1]).write_text("saved")
    sys.exit()
signal.signal(signal.SIGTERM, save)
print("ready", flush=True)
while True: time.sleep(0.05)
"""
PARENT = """
import signal, subprocess, sys, time
from local_studio import workspace
signal.signal(signal.SIGTERM, workspace.stop)
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]], start_new_session=True)
while True: time.sleep(0.05)
"""


def test_a_stopped_container_lets_its_simulations_save(tmp_path):
    saved = tmp_path / "saved"
    process = subprocess.Popen([sys.executable, "-c", PARENT, CHILD, str(saved)],
                               stdout=subprocess.PIPE, text=True, cwd=Path(__file__).resolve().parents[1])
    try:
        assert process.stdout.readline() == "ready\n"
        process.send_signal(signal.SIGTERM)
        assert process.wait(10) == 0
        assert saved.read_text() == "saved"
    finally:
        process.kill()
        process.stdout.close()
