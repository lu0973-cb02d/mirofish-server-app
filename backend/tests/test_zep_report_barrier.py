"""A report starts only when the run is over and its graph is complete, and keeps the graph to itself."""

from types import SimpleNamespace

import pytest

from app.api import graph as graph_api
from app.models.project import ProjectStatus
from app.services import report_jobs as jobs
from app.services.report_agent import ReportStatus
from app.services.simulation_runner import RunnerStatus
from app.utils.zep_lifecycle import get_graph_readers, unregister_graph_reader


@pytest.fixture
def case(monkeypatch):
    """A finished run without a report. The background thread is parked instead of started."""
    case = SimpleNamespace(
        simulation=SimpleNamespace(simulation_id="sim-1", project_id="proj-1", graph_id="graph-1"),
        project=SimpleNamespace(graph_id="graph-1", status=ProjectStatus.GRAPH_COMPLETED, simulation_requirement="问题"),
        run=SimpleNamespace(runner_status=RunnerStatus.COMPLETED), updater=None, report=None, parked=[], written=[])

    class Tasks:
        def list_tasks(self, **_kwargs):
            return []

        def create_task(self, **_kwargs):
            return "task-1"

        update_task = complete_task = fail_task = lambda self, *_args, **_kwargs: None

    class Agent:
        def __init__(self, **_kwargs):
            pass

        def generate_report(self, *, progress_callback, report_id):
            progress_callback("mock", 100, "done")
            case.written.append(report_id)
            return SimpleNamespace(report_id=report_id, status=ReportStatus.COMPLETED, error=None)

    monkeypatch.setattr(jobs, "SimulationManager", lambda: SimpleNamespace(get_simulation=lambda _id: case.simulation))
    monkeypatch.setattr(jobs.ProjectManager, "get_project", lambda _id: case.project)
    monkeypatch.setattr(jobs.SimulationRunner, "get_run_state", lambda _id: case.run)
    monkeypatch.setattr(jobs.ZepGraphMemoryManager, "get_updater", lambda _id: case.updater)
    monkeypatch.setattr(jobs.ReportManager, "get_report_by_simulation", lambda _id: case.report)
    monkeypatch.setattr(jobs.ReportManager, "save_report", lambda _report: None)
    monkeypatch.setattr(jobs, "TaskManager", Tasks)
    monkeypatch.setattr(jobs, "ReportAgent", Agent)
    monkeypatch.setattr(jobs.threading, "Thread", lambda target, args, **_options: SimpleNamespace(
        start=lambda: case.parked.append(lambda: target(*args))))
    yield case
    for reader in get_graph_readers("graph-1"):
        unregister_graph_reader("graph-1", reader)


@pytest.mark.parametrize("report", [None, SimpleNamespace(report_id="old", status=ReportStatus.COMPLETED)])
@pytest.mark.parametrize("status", [RunnerStatus.RUNNING, RunnerStatus.STOPPING, RunnerStatus.COMPLETED])
def test_a_report_waits_until_the_run_is_in_the_graph(case, status, report):
    case.run.runner_status, case.updater, case.report = status, object(), report
    with pytest.raises(jobs.ReportRefused) as refused:
        jobs.start_report("sim-1")
    assert refused.value.status == 409 and refused.value.details == {"ingestion_pending": True}
    assert not case.parked


@pytest.mark.parametrize("change, message", [
    (("run", None), "没有可用的记录"),
    (("run", SimpleNamespace(runner_status=RunnerStatus.FAILED)), "没有可用的记录"),
    (("run", SimpleNamespace(runner_status=RunnerStatus.RUNNING)), "推演还在进行"),
    (("simulation", SimpleNamespace(project_id="proj-1", graph_id="graph-0")), "重建过"),
    (("project", SimpleNamespace(graph_id="graph-1", status=ProjectStatus.GRAPH_BUILDING)), "还没有建好"),
])
def test_a_report_needs_records_and_their_graph(case, change, message):
    setattr(case, *change)
    with pytest.raises(jobs.ReportRefused, match=message):
        jobs.start_report("sim-1")
    assert get_graph_readers("graph-1") == []


def test_a_stopped_run_can_be_reported_on(case):
    case.run.runner_status = RunnerStatus.STOPPED
    assert jobs.start_report("sim-1")["status"] == "generating"


def test_the_graph_cannot_be_deleted_while_a_report_reads_it(case, monkeypatch):
    monkeypatch.setattr(graph_api.ZepGraphMemoryManager, "get_simulation_ids_for_graph", lambda _id: [])
    monkeypatch.setattr(graph_api, "SimulationManager", lambda: SimpleNamespace(list_simulations=lambda: []))

    report_id = jobs.start_report("sim-1")["report_id"]
    assert get_graph_readers("graph-1") == [report_id]
    with pytest.raises(graph_api.GraphInUseError, match=f"report:{report_id}"):
        graph_api._delete_cloud_graph_if_present("graph-1")

    case.parked[0]()  # the report is written
    assert case.written == [report_id] and get_graph_readers("graph-1") == []


def test_a_report_that_blows_up_still_releases_the_graph(case, monkeypatch):
    monkeypatch.setattr(jobs, "ReportAgent", lambda **_options: 1 / 0)
    jobs.start_report("sim-1")
    case.parked[0]()
    assert get_graph_readers("graph-1") == []


def test_a_failed_report_is_continued_but_not_on_another_graph(case):
    case.report = SimpleNamespace(report_id="half", status=ReportStatus.FAILED, graph_id="graph-1")
    assert jobs.start_report("sim-1")["report_id"] == "half"
    case.report.graph_id = "graph-0"
    assert jobs.start_report("sim-1")["report_id"] != "half"
