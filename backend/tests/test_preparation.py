"""Preparing a simulation: when it may start, and what a restart leaves behind."""

import json
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import Config
from app.models.project import ProjectManager, ProjectStatus
from app.models.task import TaskManager
from app.services import preparation
from app.services.simulation_manager import SimulationManager, SimulationStatus
from app.services.simulation_runner import RunnerStatus, SimulationRunner, SimulationRunState


@pytest.fixture
def world(tmp_path, monkeypatch):
    simulations = tmp_path / "simulations"
    simulations.mkdir()
    monkeypatch.setattr(Config, "OASIS_SIMULATION_DATA_DIR", str(simulations))
    monkeypatch.setattr(SimulationManager, "SIMULATION_DATA_DIR", str(simulations))
    monkeypatch.setattr(SimulationRunner, "RUN_STATE_DIR", str(simulations))
    monkeypatch.setattr(SimulationRunner, "_run_states", {})
    monkeypatch.setattr(ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setattr(TaskManager, "_instance", None)
    world = SimpleNamespace(client=create_app().test_client(), root=simulations, parked=[])
    monkeypatch.setattr(preparation.threading, "Thread", lambda *, target, args, daemon, name: SimpleNamespace(
        start=lambda: world.parked.append(lambda: target(*args))))

    def project(**changes):
        ident = ProjectManager.create_project("改革").project_id
        saved = dict(status=ProjectStatus.GRAPH_COMPLETED, graph_id="graph-1", simulation_requirement="推演")
        return ProjectManager.update_project(ident, **{**saved, **changes}).project_id

    def simulation(project_id, files=(), run=None, **changes):
        state = SimulationManager().create_simulation(project_id=project_id, graph_id="graph-1")
        for name, value in changes.items():
            setattr(state, name, value)
        SimulationManager()._save_simulation_state(state)
        for name in files:
            (simulations / state.simulation_id / name).write_text("{}", encoding="utf-8")
        if run:
            SimulationRunner._save_run_state(SimulationRunState(state.simulation_id, runner_status=run))
        return state.simulation_id

    def post(path, **body):
        response = world.client.post(f"/api/simulation/{path}", json=body)
        return response.json.get("data") or response.json, response.status_code
    world.project, world.simulation, world.post = project, simulation, post
    return world


ALL = ("simulation_config.json", "twitter_profiles.csv", "reddit_profiles.json")
READY = dict(status=SimulationStatus.READY, config_generated=True)


def test_only_the_files_of_the_chosen_platforms_are_needed(world):
    project = world.project()
    both = world.simulation(project, ALL, **READY)
    one = world.simulation(project, ALL[:2], enable_reddit=False, **READY)
    half = world.simulation(project, ALL[:2], **READY)
    assert preparation.check_prepared(both)[0] and preparation.check_prepared(one)[0]
    ready, info = preparation.check_prepared(half)
    assert not ready and info["missing_files"] == ["reddit_profiles.json"]
    assert preparation.check_prepared(half, "twitter")[0]
    assert not preparation.check_prepared("sim_none")[0]
    assert not (world.root / "sim_none").exists()


def test_a_page_that_asks_twice_gets_the_same_simulation_while_it_is_prepared(world):
    project = world.project()
    first, _ = world.post("create", project_id=project)
    world.post("prepare", simulation_id=first["simulation_id"])
    again, _ = world.post("create", project_id=project)
    other, _ = world.post("create", project_id=project, enable_twitter=False)
    assert again["simulation_id"] == first["simulation_id"] != other["simulation_id"]
    task = TaskManager().list_tasks("simulation_prepare")[0]["task_id"]
    TaskManager().complete_task(task, {})
    assert world.post("create", project_id=project)[0]["simulation_id"] != first["simulation_id"]


@pytest.mark.parametrize("body, status", [
    ({}, 400), ({"project_id": "proj_none"}, 404), ({"enable_twitter": False, "enable_reddit": False}, 400),
    ({"enable_twitter": "yes"}, 400), ({"graph_id": "graph-old"}, 409)])
def test_a_simulation_needs_a_project_a_platform_and_the_current_graph(world, body, status):
    if body and "project_id" not in body:
        body = {"project_id": world.project(), **body}
    assert world.post("create", **body)[1] == status


@pytest.mark.parametrize("changes", [{"status": ProjectStatus.GRAPH_BUILDING}, {"graph_id": None}])
def test_nothing_starts_before_the_graph_is_done(world, changes):
    project = world.project(**changes)
    assert world.post("create", project_id=project)[1] == 400
    assert world.post("prepare", simulation_id=world.simulation(project))[1] in (400, 409)
    assert world.parked == []


def test_a_running_simulation_is_not_prepared_again_under_its_feet(world):
    simulation = world.simulation(world.project(), ALL, run=RunnerStatus.RUNNING, **READY)
    data, status = world.post("prepare", simulation_id=simulation, force_regenerate=True)
    assert status == 409 and "正在进行" in data["error"]


def test_a_simulation_is_not_started_while_it_is_prepared(world):
    simulation = world.simulation(world.project(), ALL, **READY)
    assert world.post("prepare", simulation_id=simulation, force_regenerate=True)[1] == 200
    data, status = world.post("start", simulation_id=simulation)
    assert status in (400, 409), data


def test_after_a_rebuild_of_the_graph_the_characters_come_from_the_new_one(world, monkeypatch):
    simulation = world.simulation(world.project(graph_id="graph-2"), ALL, **READY)
    data, status = world.post("prepare", simulation_id=simulation)
    assert status == 200 and data["already_prepared"] is False
    assert SimulationManager().get_simulation(simulation).graph_id == "graph-2"
    assert len(world.parked) == 1


def test_a_restart_ends_what_was_being_prepared(world):
    project = world.project()
    cut = world.simulation(project, status=SimulationStatus.PREPARING)
    untouched = world.simulation(project, ALL, status=SimulationStatus.PREPARING, config_generated=True)
    done = world.simulation(project, ALL, **READY)
    assert set(preparation.recover_after_restart()) == {cut, untouched}
    states = {name: json.loads((world.root / name / "state.json").read_text(encoding="utf-8"))
              for name in (cut, untouched, done)}
    assert states[cut]["status"] == "failed" and "接着写" in states[cut]["error"]
    assert states[untouched]["status"] == states[done]["status"] == "ready"
    assert preparation.recover_after_restart() == []


def test_a_run_for_one_platform_means_that_platform(world, monkeypatch):
    started = {}
    simulation = world.simulation(world.project(), ALL[:2], enable_reddit=False, **READY)
    (world.root / simulation / "simulation_config.json").write_text(json.dumps({"agent_configs": [
        {"agent_id": 0, "activity_level": 1.0}]}), encoding="utf-8")
    one = world.client.get(f"/api/simulation/{simulation}/estimate").json["data"]
    assert one == world.client.get(f"/api/simulation/{simulation}/estimate?platform=twitter").json["data"]
    monkeypatch.setattr(SimulationRunner, "start_simulation", lambda **options: started.update(options) or
                        SimulationRunState(simulation, platform=options["platform"]))
    data, status = world.post("start", simulation_id=simulation)
    assert status == 200 and data["platform"] == started["platform"] == "twitter"
    assert world.post("start", simulation_id=simulation, platform="reddit")[1] == 400
    assert world.post("start", simulation_id=simulation, platform="weibo")[1] == 400


@pytest.mark.parametrize("content", ["", '{"simulation_id": "sim_'])
def test_a_damaged_state_file_does_not_stop_the_engine_from_starting(world, content):
    project = world.project()
    good = world.simulation(project, status=SimulationStatus.PREPARING)
    damaged = world.root / "sim_damaged"
    damaged.mkdir()
    (damaged / "state.json").write_text(content, encoding="utf-8")  # older versions wrote it in place
    create_app()
    assert [item.simulation_id for item in SimulationManager().list_simulations()] == [good]
    assert SimulationManager().get_simulation(good).status == SimulationStatus.FAILED
