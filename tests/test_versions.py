"""The Windows build refuses to ship a panel and a service with different versions; find that out earlier."""
import json
import re
from pathlib import Path

from local_studio.server import VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_every_part_carries_the_same_version():
    for name in ("package.json", "desktop/package.json", "desktop/package-lock.json", "mobile/package.json"):
        assert json.loads((ROOT / name).read_text(encoding="utf-8"))["version"] == VERSION, name
    for name, pattern in {"desktop/preload.cjs": r"version: '([^']+)'", "desktop/setup.html": r"STUDIO · ([\d.]+)",
                          "backend/pyproject.toml": r'(?m)^version = "([^"]+)"',
                          "backend/uv.lock": r'name = "mirofish-backend"\nversion = "([^"]+)"',
                          "NOTICE.md": r"工作台版本：`([^`]+)`", "RELEASE_NOTES.md": r"^# MiroFish Studio (\S+)"}.items():
        assert re.search(pattern, (ROOT / name).read_text(encoding="utf-8")).group(1) == VERSION, name
