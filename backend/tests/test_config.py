"""Which .env file counts, and what it may not change."""

import os
import shutil
import subprocess
import sys

import pytest

from app import config


@pytest.mark.parametrize("studio, model", [("data", "chosen"), ("", "stray")])
def test_an_env_file_in_a_folder_above_does_not_replace_the_studio_selection(tmp_path, studio, model):
    app = tmp_path / "core" / "backend" / "app"
    app.mkdir(parents=True)
    shutil.copy(config.__file__, app)
    (tmp_path / ".env").write_text("LLM_MODEL_NAME=stray\n", encoding="utf-8")
    answer = subprocess.run([sys.executable, "-c", "import config; print(config.Config.LLM_MODEL_NAME)"], cwd=app,
                            env={**os.environ, "LLM_MODEL_NAME": "chosen", "MIROFISH_STUDIO_ROOT": studio},
                            capture_output=True, text=True, check=True)
    assert answer.stdout.strip() == model
