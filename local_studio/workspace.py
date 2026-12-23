"""Publish bundled web assets to the workspace volume before serving."""
import shutil
import signal
import sys
from pathlib import Path

import psutil

from .server import main


def stop(*_):
    """Docker only signals this process: pass it on, so that running simulations are saved as systemd would."""
    children = psutil.Process().children(recursive=True)
    for child in children:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(children)
    sys.exit()


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "ui", root / "web", dirs_exist_ok=True)
    signal.signal(signal.SIGTERM, stop)
    main()
