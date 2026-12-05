"""New projects are cut into 1500-character chunks; existing projects keep their own size.

A resumed build must re-cut the text exactly as before, otherwise the chunk list (and
build_operation_id) no longer matches the Zep batch it is supposed to continue.
"""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from flask import Flask

from app.api import graph as graph_api
from app.config import Config
from app.models.project import Project, ProjectManager, ProjectStatus
from app.services.graph_builder import GraphBuilderService
from app.services.text_processor import TextProcessor


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))
    return tmp_path / "projects"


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


def _project(chunk_size, status=ProjectStatus.FAILED):
    now = datetime.now().isoformat()
    return Project(project_id="proj-1", name="Project", status=status, created_at=now, updated_at=now,
                   ontology={"entity_types": [], "edge_types": []}, graph_id="graph-1",
                   graph_build_task_id="task-1", zep_batch_id="batch-1", zep_batch_operation_id="operation-1",
                   chunk_size=chunk_size)


@pytest.mark.parametrize(("saved", "batch_status", "expected"), [
    (500, "succeeded", 500),   # old project resumes its Zep batch: must re-cut at 500
    (500, None, 500),          # old project rebuilt: still its own size
    (None, None, 1500),        # brand-new project: the new default
])
def test_build_cuts_with_the_projects_own_size(monkeypatch, saved, batch_status, expected):
    project = _project(saved) if saved else _project(Config.DEFAULT_CHUNK_SIZE, status=ProjectStatus.ONTOLOGY_GENERATED)
    if saved is None:
        project.graph_id = project.zep_batch_id = project.zep_batch_operation_id = None
    targets, cuts = [], []

    class Tasks:
        def get_task(self, _task_id):
            return None

        def create_task(self, _description):
            return "task-new"

        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    class Builder:
        def __init__(self, **_kwargs):
            pass

        def get_batch_summary(self, _batch_id):
            if batch_status is None:
                raise RuntimeError("unreadable")
            return SimpleNamespace(status=batch_status)

    class Thread:
        def __init__(self, *, target, daemon):
            targets.append(target)

        def start(self):
            pass

    def split(text, chunk_size, overlap):
        cuts.append((chunk_size, overlap))
        raise RuntimeError("stop after cutting")

    monkeypatch.setattr(graph_api.Config, "ZEP_API_KEY", "test-key")
    monkeypatch.setattr(graph_api, "TaskManager", Tasks)
    monkeypatch.setattr(graph_api, "GraphBuilderService", Builder)
    monkeypatch.setattr(graph_api.threading, "Thread", Thread)
    monkeypatch.setattr(graph_api, "_delete_cloud_graph_if_present", lambda _gid: None)
    monkeypatch.setattr(graph_api.TextProcessor, "split_text", staticmethod(split))
    monkeypatch.setattr(graph_api.ProjectManager, "get_project", classmethod(lambda _cls, _pid: project))
    monkeypatch.setattr(graph_api.ProjectManager, "get_extracted_text", classmethod(lambda _cls, _pid: "source text"))
    monkeypatch.setattr(graph_api.ProjectManager, "save_project", classmethod(lambda _cls, _p: None))

    app = Flask(__name__)
    with app.test_request_context("/api/graph/build", method="POST", json={"project_id": "proj-1"}):
        result = graph_api.build_graph()
    response = result[0] if isinstance(result, tuple) else result
    assert response.status_code == 200, response.get_json()
    assert project.chunk_size == expected
    assert len(targets) == 1
    try:
        targets[0]()
    except RuntimeError:
        pass
    assert cuts == [(expected, 50)]


def test_1500_character_chunks_stay_within_zep_limits():
    text = ("这是一个用来测试切块长度的句子，里面有足够多的文字。" * 40 + "\n\n") * 60 + "x" * 5000
    chunks = TextProcessor.split_text(text, chunk_size=1500, overlap=50)
    assert chunks and max(len(chunk) for chunk in chunks) <= 1500 < 10_000
    GraphBuilderService.validate_batch_chunks(chunks, batch_size=350)  # raises if any limit is broken
