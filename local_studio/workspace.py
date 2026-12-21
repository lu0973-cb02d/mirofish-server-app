"""Publish bundled web assets to the workspace volume before serving."""
import shutil
from pathlib import Path

from .server import main

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "ui", root / "web", dirs_exist_ok=True)
    main()
