"""Building, dropping and deleting the graph of a project, against files on disk and a stand-in for Zep."""

import json
import threading
from types import SimpleNamespace

import pytest
from openai import APIConnectionError
from zep_cloud import NotFoundError
from zep_cloud.core.api_error import ApiError as ZepApiError

from app import create_app
from app.api import simulation as simulation_api
from app.config import Config
from app.models.project import ProjectManager, ProjectStatus
from app.models.task import TaskManager, TaskStatus
from app.services import graph_jobs
from app.services.graph_builder import BatchSubmission
from app.services.report_agent import Report, ReportManager, ReportStatus
from app.services.simulation_manager import SimulationManager
from app.services.simulation_runner import RunnerStatus, SimulationRunner, SimulationRunState

RealThread = threading.Thread  # the fixture replaces the name in the threading module


class Zep:
    """What the builder does at Zep. ``fail[name]`` is raised by the call of that name."""

    def __init__(self):
        self.calls, self.fail, self.batch_status, self.during = [], {}, "succeeded", {}

    def __call__(self, api_key=None):
        return self

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if name in self.during:
            self.during[name]()
        if name in self.fail:
            raise self.fail[name]

    def delete_graph(self, graph_id):
        self._call("delete", graph_id)

    def get_batch_summary(self, batch_id):
        self._call("summary", batch_id)
        return SimpleNamespace(status=self.batch_status)

    def validate_batch_chunks(self, chunks, batch_size):
        pass

    def create_graph(self, *, name, graph_id_callback):
        self._call("create", name)
        graph_id_callback("graph-new")
        return "graph-new"

    def set_ontology(self, graph_id, ontology):
        self._call("ontology", graph_id)

    @staticmethod
    def build_operation_id(graph_id, chunks):
        return f"{graph_id}:{len(chunks)}"

    def add_text_batches(self, graph_id, chunks, *, batch_size, progress_callback, batch_created_callback):
        self._call("send", graph_id, len(chunks))
        operation = self.build_operation_id(graph_id, chunks)
        batch_created_callback("batch-new", operation)
        return BatchSubmission("batch-new", operation, [], len(chunks))

    def _wait_for_batch(self, submission, progress_callback):
        self._call("wait", submission.batch_id)

    def get_graph_data(self, graph_id):
        self._call("read", graph_id)
        return {"node_count": 3, "edge_count": 2}


class World:
    def __init__(self, client, zep, root):
        self.client, self.zep, self.root = client, zep, root
        self.parked, self.prepared = [], []

    def project(self, status=ProjectStatus.GRAPH_COMPLETED, graph_id="graph-1", name="教务改革", **changes):
        project = ProjectManager.create_project(name)
        ProjectManager.save_extracted_text(project.project_id, "资料原文。" * 400)
        saved = dict(status=status, graph_id=graph_id, ontology={"entity_types": [], "edge_types": []},
                     simulation_requirement="推演这件事", zep_batch_id=None, zep_batch_operation_id=None)
        return ProjectManager.update_project(project.project_id, **{**saved, **changes}).project_id

    def simulation(self, project_id, run=None):
        simulation = SimulationManager().create_simulation(project_id=project_id, graph_id="graph-1")
        if run:
            SimulationRunner._save_run_state(SimulationRunState(simulation.simulation_id, runner_status=run))
        return simulation.simulation_id

    def report(self, simulation_id, report_id):
        ReportManager.save_report(Report(report_id=report_id, simulation_id=simulation_id, graph_id="graph-1",
                                         simulation_requirement="推演这件事", status=ReportStatus.COMPLETED))

    def build(self, project_id, **options):
        response = self.client.post("/api/graph/build", json={"project_id": project_id, **options})
        return response.json, response.status_code

    def work(self):
        """Run what was handed to a background thread."""
        while self.parked:
            self.parked.pop(0)()

    @staticmethod
    def saved(project_id):
        return ProjectManager.get_project(project_id)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "OASIS_SIMULATION_DATA_DIR", str(tmp_path / "simulations"))
    monkeypatch.setattr(ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setattr(SimulationManager, "SIMULATION_DATA_DIR", str(tmp_path / "simulations"))
    monkeypatch.setattr(SimulationRunner, "RUN_STATE_DIR", str(tmp_path / "simulations"))
    monkeypatch.setattr(SimulationRunner, "_run_states", {})
    monkeypatch.setattr(ReportManager, "REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(TaskManager, "_instance", None)
    monkeypatch.setattr(Config, "ZEP_API_KEY", "zep-test-key")
    zep = Zep()
    world = World(create_app().test_client(), zep, tmp_path)
    monkeypatch.setattr(graph_jobs, "GraphBuilderService", zep)
    monkeypatch.setattr(graph_jobs, "start_preparation", world.prepared.append)
    monkeypatch.setattr(graph_jobs.threading, "Thread", lambda *, target, args, daemon, name: SimpleNamespace(
        start=lambda: world.parked.append(lambda: target(*args))))
    return world


def zep_error(status):
    return ZepApiError(status_code=status, body={"message": "SECRET-BODY"})


# ---- building

def test_a_build_goes_from_the_text_to_a_finished_graph(world):
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None, chunk_size=500)
    body, status = world.build(project_id)
    assert status == 200 and body["data"]["resumed"] is False
    assert world.saved(project_id).status == ProjectStatus.GRAPH_BUILDING
    world.work()
    task = world.client.get(f"/api/graph/task/{body['data']['task_id']}").json["data"]
    assert (task["status"], task["progress"]) == ("completed", 100)
    assert task["result"]["node_count"] == 3 and "simulation_id" not in task["result"]
    assert [name for name, *_ in world.zep.calls] == ["create", "ontology", "send", "wait", "read"]
    saved = world.saved(project_id)
    assert (saved.status, saved.graph_id, saved.zep_batch_id) == (ProjectStatus.GRAPH_COMPLETED, "graph-new", "batch-new")


def test_a_second_request_gets_the_running_task(world):
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None)
    first, _ = world.build(project_id)
    second, status = world.build(project_id, force=True)
    assert status == 200 and second["data"]["reused"] is True
    assert second["data"]["task_id"] == first["data"]["task_id"] and len(world.parked) == 1


def test_a_finished_graph_is_returned_unless_forced(world):
    project_id = world.project()
    body, status = world.build(project_id)
    assert status == 200 and body["data"]["reused"] is True and body["data"]["graph_id"] == "graph-1"
    assert world.zep.calls == [] and world.parked == []
    body, status = world.build(project_id, force=True)
    assert status == 200 and world.zep.calls == [("delete", "graph-1")] and len(world.parked) == 1


@pytest.mark.parametrize("name", ["force", "auto_prepare"])
def test_switches_must_be_json_booleans(world, name):
    body, status = world.build(world.project(), **{name: "false"})
    assert status == 400 and name in body["error"]


def test_a_build_needs_the_key_the_ontology_and_the_text(world, monkeypatch):
    assert world.build("proj_missing")[1] == 404
    assert world.build(world.project(ProjectStatus.FAILED, graph_id=None, ontology=None))[1] == 400
    monkeypatch.setattr(Config, "ZEP_API_KEY", None)
    body, status = world.build(world.project())
    assert status == 500 and "Zep" in body["error"]
    assert world.parked == []


def test_an_interrupted_build_without_a_batch_can_be_started_again(world):
    project_id = world.project(ProjectStatus.GRAPH_BUILDING, graph_build_task_id="task-lost")
    body, status = world.build(project_id)
    assert status == 409 and body["recoverable"] is True
    assert world.saved(project_id).status == ProjectStatus.FAILED
    body, status = world.build(project_id)
    assert status == 200 and world.zep.calls == [("delete", "graph-1")]


@pytest.mark.parametrize("status", [ProjectStatus.GRAPH_BUILDING, ProjectStatus.FAILED])
@pytest.mark.parametrize("batch", ["queued", "processing", "succeeded"])
def test_what_zep_already_has_is_used_and_not_paid_for_again(world, status, batch):
    # Zep often finishes after we have stopped waiting, or while the server was down.
    project_id = world.project(status, chunk_size=500, zep_batch_id="batch-1", zep_batch_operation_id="graph-1:5",
                               error="Zep 一个小时还没有处理完资料")
    world.zep.batch_status = batch
    body, code = world.build(project_id)
    assert code == 200 and body["data"]["resumed"] is True
    assert world.saved(project_id).error is None
    world.work()
    assert [name for name, *_ in world.zep.calls] == ["summary", "wait", "read"]
    assert world.saved(project_id).status == ProjectStatus.GRAPH_COMPLETED


@pytest.mark.parametrize("saved, batch, asked, expected", [
    (500, "succeeded", {}, (500, 50)),  # going on with a batch: only the same pieces fit
    (500, "failed", {}, (500, 50)),     # an old project keeps its own size when it is rebuilt
    (None, "failed", {}, (1500, 50)),   # damaged file
    (500, "failed", {"chunk_size": 800, "chunk_overlap": 0}, (800, 0)),
])
def test_the_text_is_cut_as_the_project_says(world, monkeypatch, saved, batch, asked, expected):
    project_id = world.project(ProjectStatus.FAILED, chunk_size=saved, zep_batch_id="batch-1",
                               zep_batch_operation_id="graph-1:5")
    world.zep.batch_status, cuts = batch, []
    monkeypatch.setattr(graph_jobs.TextProcessor, "split_text",
                        lambda text, chunk_size, overlap: cuts.append((chunk_size, overlap)) or ["段"] * 5)
    assert world.build(project_id, **asked)[1] == 200
    world.work()
    assert cuts == [expected]
    assert world.saved(project_id).status == ProjectStatus.GRAPH_COMPLETED


@pytest.mark.parametrize("asked", [{"chunk_size": 0}, {"chunk_size": "500"}, {"chunk_size": 100, "chunk_overlap": 100}])
def test_sizes_that_make_no_sense_are_refused_before_anything_is_dropped(world, asked):
    project_id = world.project()
    body, status = world.build(project_id, force=True, **asked)
    assert status == 400 and "chunk_size" in body["error"] and world.zep.calls == []


def test_a_batch_that_failed_is_rebuilt(world):
    project_id = world.project(ProjectStatus.FAILED, zep_batch_id="batch-1", zep_batch_operation_id="op")
    world.zep.batch_status = "failed"
    body, status = world.build(project_id)
    assert status == 200 and body["data"]["resumed"] is False
    assert ("delete", "graph-1") in world.zep.calls


def test_a_batch_zep_does_not_know_is_rebuilt(world):
    project_id = world.project(ProjectStatus.FAILED, zep_batch_id="batch-1", zep_batch_operation_id="op")
    world.zep.fail["summary"] = NotFoundError(body={})
    assert world.build(project_id)[0]["data"]["resumed"] is False
    assert ("delete", "graph-1") in world.zep.calls


def test_nothing_is_dropped_while_zep_cannot_be_reached(world):
    project_id = world.project(ProjectStatus.FAILED, zep_batch_id="batch-1", zep_batch_operation_id="op")
    world.zep.fail["summary"] = zep_error(503)
    body, status = world.build(project_id)
    assert status == 500 and "Zep" in body["error"] and "SECRET" not in json.dumps(body)
    assert ("delete", "graph-1") not in world.zep.calls and world.parked == []
    assert world.saved(project_id).zep_batch_id == "batch-1"


def test_a_forced_rebuild_never_resumes(world):
    project_id = world.project(ProjectStatus.FAILED, zep_batch_id="batch-1", zep_batch_operation_id="op")
    assert world.build(project_id, force=True)[0]["data"]["resumed"] is False
    assert world.zep.calls == [("delete", "graph-1")]


def test_a_failed_build_says_why_in_the_project_and_the_task(world):
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None)
    world.zep.fail["send"] = zep_error(401)
    body, _ = world.build(project_id)
    world.work()
    task = world.client.get(f"/api/graph/task/{body['data']['task_id']}").json["data"]
    assert task["status"] == "failed" and "Zep" in task["error"] and "SECRET" not in json.dumps(task)
    saved = world.saved(project_id)
    assert (saved.status, saved.error) == (ProjectStatus.FAILED, task["error"])


def test_waiting_too_long_keeps_the_batch_for_the_next_try(world):
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None)
    world.zep.fail["wait"] = TimeoutError("Zep batch batch-new did not finish")
    world.build(project_id)
    world.work()
    saved = world.saved(project_id)
    assert "重试" in saved.error and saved.zep_batch_id == "batch-new"
    world.zep.fail.clear()
    assert world.build(project_id)[0]["data"]["resumed"] is True


def test_a_name_given_during_the_build_survives_it(world):
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None)
    world.build(project_id)
    world.zep.during["wait"] = lambda: world.client.post(f"/api/graph/project/{project_id}/rename",
                                                         json={"name": "新名字"})
    world.work()
    saved = world.saved(project_id)
    assert (saved.name, saved.status) == ("新名字", ProjectStatus.GRAPH_COMPLETED)


# ---- going on with the simulation by itself

def test_the_next_step_is_there_before_the_build_is_reported_finished(world):
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None)
    body, _ = world.build(project_id, auto_prepare=True)
    task_id, seen = body["data"]["task_id"], []
    world.zep.during["read"] = lambda: seen.append(TaskManager().get_task(task_id).status)
    world.work()
    result = TaskManager().get_task(task_id).result
    assert seen == [TaskStatus.PROCESSING] and world.prepared == [result["simulation_id"]]
    assert SimulationManager().get_simulation(result["simulation_id"]).graph_id == "graph-new"


def test_a_graph_is_kept_when_the_next_step_does_not_start(world, monkeypatch):
    def refuse(_simulation_id):
        raise APIConnectionError(request=None)
    monkeypatch.setattr(graph_jobs, "start_preparation", refuse)
    project_id = world.project(ProjectStatus.ONTOLOGY_GENERATED, graph_id=None)
    body, _ = world.build(project_id, auto_prepare=True)
    world.work()
    task = TaskManager().get_task(body["data"]["task_id"])
    assert task.status == TaskStatus.COMPLETED and task.result["auto_prepare_error"]
    assert world.saved(project_id).status == ProjectStatus.GRAPH_COMPLETED


# ---- dropping the graph

def test_reset_deletes_the_cloud_graph_and_forgets_it(world):
    project_id = world.project(zep_batch_id="batch-1", zep_batch_operation_id="op")
    response = world.client.post(f"/api/graph/project/{project_id}/reset")
    assert response.status_code == 200 and world.zep.calls == [("delete", "graph-1")]
    saved = world.saved(project_id)
    assert (saved.status, saved.graph_id, saved.zep_batch_id) == (ProjectStatus.ONTOLOGY_GENERATED, None, None)


def test_a_graph_that_could_not_be_deleted_is_not_forgotten(world):
    project_id = world.project()
    world.zep.fail["delete"] = zep_error(500)
    assert world.client.post(f"/api/graph/project/{project_id}/reset").status_code == 500
    assert world.saved(project_id).graph_id == "graph-1"


def test_a_graph_that_is_already_gone_can_be_forgotten(world):
    project_id = world.project()
    world.zep.fail["delete"] = NotFoundError(body={})
    assert world.client.delete("/api/graph/delete/graph-1").status_code == 200
    assert world.saved(project_id).graph_id is None
    assert world.client.delete("/api/graph/delete/graph-1").status_code == 404


def _run(world, project_id, monkeypatch):
    world.simulation(project_id, run=RunnerStatus.RUNNING)


def _tidy(world, project_id, monkeypatch):
    simulation_id = world.simulation(project_id, run=RunnerStatus.COMPLETED)
    monkeypatch.setattr(graph_jobs.ZepGraphMemoryManager, "get_simulation_ids_for_graph", lambda _id: [simulation_id])


def _prepare(world, project_id, monkeypatch):
    TaskManager().create_task("simulation_prepare", {"simulation_id": "sim-1", "project_id": project_id})


def _write(world, project_id, monkeypatch):
    monkeypatch.setattr(graph_jobs, "get_graph_readers", lambda _id: {"report:1"})


def _build(world, project_id, monkeypatch):
    ProjectManager.update_project(project_id, status=ProjectStatus.GRAPH_BUILDING,
                                  graph_build_task_id=TaskManager().create_task("build"))


@pytest.mark.parametrize("path", ["/project/{}/reset", "/project/{}"])
@pytest.mark.parametrize("work, reason", [
    (_run, "推演还在进行"), (_tidy, "整理图谱"), (_prepare, "正在准备"), (_write, "正在写报告"), (_build, "正在构建")])
def test_a_project_at_work_cannot_be_reset_or_deleted(world, monkeypatch, path, work, reason):
    project_id = world.project()
    work(world, project_id, monkeypatch)
    method = "POST" if path.endswith("reset") else "DELETE"
    response = world.client.open(f"/api/graph{path.format(project_id)}", method=method)
    assert response.status_code == 409 and reason in response.json["error"]
    assert world.zep.calls == [] and world.saved(project_id).graph_id == "graph-1"


def test_a_run_cannot_start_between_deleting_the_graph_and_forgetting_it(world, monkeypatch):
    project_id = world.project()
    simulation_id = world.simulation(project_id)
    deleting, go_on, started, answers = threading.Event(), threading.Event(), [], {}

    def delete():
        deleting.set()
        assert go_on.wait(timeout=3)
    world.zep.during["delete"] = delete
    monkeypatch.setattr(simulation_api, "check_prepared", lambda *_args: (True, {}))
    monkeypatch.setattr(simulation_api.SimulationRunner, "start_simulation", lambda **_options: started.append(True))

    def ask(name, path, **payload):
        answers[name] = world.client.application.test_client().post(path, json=payload).status_code
    reset = RealThread(target=ask, args=("reset", f"/api/graph/project/{project_id}/reset"))
    start = RealThread(target=ask, args=("start", "/api/simulation/start"), kwargs={
        "simulation_id": simulation_id, "enable_graph_memory_update": True})
    reset.start()
    assert deleting.wait(timeout=3)
    start.start()
    start.join(timeout=0.05)
    assert start.is_alive()
    go_on.set()
    reset.join(timeout=3)
    start.join(timeout=3)
    assert answers == {"reset": 200, "start": 409} and started == []


# ---- deleting a project

def test_deleting_a_project_takes_everything_with_it(world):
    project_id, other = world.project(), world.project(graph_id="graph-2")
    simulation_id, kept = world.simulation(project_id, run=RunnerStatus.COMPLETED), world.simulation(other)
    world.report(simulation_id, "report_mine")
    world.report(kept, "report_other")
    response = world.client.delete(f"/api/graph/project/{project_id}")
    assert response.status_code == 200
    assert response.json["data"] == {"deleted_simulations": 1, "deleted_reports": 1}
    assert world.zep.calls == [("delete", "graph-1")]
    assert world.saved(project_id) is None and world.saved(other) is not None
    assert {path.name for path in (world.root / "simulations").iterdir()} == {kept}
    assert ReportManager.get_report("report_mine") is None and ReportManager.get_report("report_other") is not None
    assert world.client.delete(f"/api/graph/project/{project_id}").status_code == 404


def test_a_project_stays_when_its_cloud_graph_cannot_be_deleted_now(world):
    project_id = world.project()
    simulation_id = world.simulation(project_id)
    world.zep.fail["delete"] = zep_error(503)
    response = world.client.delete(f"/api/graph/project/{project_id}")
    assert response.status_code == 502 and "项目还保留着" in response.json["error"]
    assert world.saved(project_id).graph_id == "graph-1"
    assert SimulationManager().get_simulation(simulation_id) is not None


@pytest.mark.parametrize("problem", ["no key", 401, 403])
def test_a_project_can_be_deleted_without_a_valid_zep_key(world, monkeypatch, problem):
    project_id = world.project()
    if problem == "no key":
        monkeypatch.setattr(Config, "ZEP_API_KEY", None)
        world.zep.fail["delete"] = ValueError("ZEP_API_KEY 未配置")
    else:
        world.zep.fail["delete"] = zep_error(problem)
    response = world.client.delete(f"/api/graph/project/{project_id}")
    assert response.status_code == 200 and "graph-1" in response.json["data"]["warning"]
    assert world.saved(project_id) is None


# ---- names

@pytest.mark.parametrize("name, saved", [("  新 \n 名字 ", "新 名字"), ("长" * 60, "长" * 60)])
def test_a_project_can_be_renamed(world, name, saved):
    project_id = world.project()
    response = world.client.post(f"/api/graph/project/{project_id}/rename", json={"name": name})
    assert response.status_code == 200 and response.json["data"]["name"] == saved
    assert world.saved(project_id).name == saved


@pytest.mark.parametrize("name", ["", "   ", None, 5, "长" * 61])
def test_a_name_needs_between_1_and_60_characters(world, name):
    project_id = world.project()
    assert world.client.post(f"/api/graph/project/{project_id}/rename", json={"name": name}).status_code == 400
    assert world.saved(project_id).name == "教务改革"
    assert world.client.post("/api/graph/project/proj_missing/rename", json={"name": "名字"}).status_code == 404


def test_zep_wait_is_long_enough_for_real_batches():
    from app.utils import zep
    assert zep.ZEP_INGESTION_WAIT_TIMEOUT_SECONDS >= 1800


@pytest.mark.parametrize("status, graph_id, ontology, reason", [
    (ProjectStatus.GRAPH_BUILDING, "graph-1", {"entity_types": [], "edge_types": []}, "重试"),
    (ProjectStatus.CREATED, None, None, "重新新建"),
])
def test_work_cut_off_by_a_restart_is_shown_as_failed(world, status, graph_id, ontology, reason):
    project_id = world.project(status, graph_id=graph_id, ontology=ontology, graph_build_task_id="task-lost")
    finished = world.project()
    damaged = world.root / "projects" / "proj_damaged"
    damaged.mkdir()
    (damaged / "project.json").write_text('{"project_id": "proj_', encoding="utf-8")
    create_app()
    saved = world.saved(project_id)
    assert saved.status == ProjectStatus.FAILED and reason in saved.error
    assert world.saved(finished).status == ProjectStatus.GRAPH_COMPLETED
    assert {project.project_id for project in ProjectManager.list_projects()} == {project_id, finished}
