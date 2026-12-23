"""New projects are cut into 1500-character chunks; existing projects keep their own size.

A resumed build must re-cut the text exactly as before, otherwise the chunk list (and
build_operation_id) no longer matches the Zep batch it is supposed to continue.
"""

import json

import pytest

from app.config import Config
from app.models.project import ProjectManager
from app.services.graph_builder import GraphBuilderService
from app.services.text_processor import TextProcessor


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))
    return tmp_path / "projects"


@pytest.mark.parametrize("overlap", [0, 50, 60, 99])
def test_a_large_overlap_still_moves_on(overlap):
    # The only full stop falls into the part that the next chunk repeats.
    text = "甲" * 59 + "。" + "乙" * 200 + "尾"
    chunks = TextProcessor.split_text(text, chunk_size=100, overlap=overlap)
    assert chunks[0].startswith("甲") and chunks[-1].endswith("尾")
    assert max(map(len, chunks)) <= 100 and sum(map(len, chunks)) >= len(text)


def test_default_is_1500_with_unchanged_overlap():
    assert Config.DEFAULT_CHUNK_SIZE == 1500
    assert Config.DEFAULT_CHUNK_OVERLAP == 50


def test_new_project_uses_1500_but_saved_old_projects_keep_500(projects_dir):
    new = ProjectManager.create_project(name="新项目")
    assert new.chunk_size == 1500
    assert ProjectManager.get_project(new.project_id).chunk_size == 1500

    old = ProjectManager.create_project(name="旧项目")
    meta = projects_dir / old.project_id / "project.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["chunk_size"] = 500  # what every project saved before this change holds
    meta.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert ProjectManager.get_project(old.project_id).chunk_size == 500

    data.pop("chunk_size")  # a very old file without the field was also cut at 500
    meta.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert ProjectManager.get_project(old.project_id).chunk_size == 500


def test_1500_character_chunks_stay_within_zep_limits():
    text = ("这是一个用来测试切块长度的句子，里面有足够多的文字。" * 40 + "\n\n") * 60 + "x" * 5000
    chunks = TextProcessor.split_text(text, chunk_size=1500, overlap=50)
    assert chunks and max(len(chunk) for chunk in chunks) <= 1500 < 10_000
    GraphBuilderService.validate_batch_chunks(chunks, batch_size=350)  # raises if any limit is broken
