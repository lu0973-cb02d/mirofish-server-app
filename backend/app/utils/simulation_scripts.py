"""The parts of ``backend/scripts`` that the engine shares with the simulation process.

That folder is not a package: its files run on their own, next to OASIS.
"""

import importlib.util
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"mirofish_script_{name}", SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


activity_schedule = _load("activity_schedule")
failure_text = _load("failure_text")
