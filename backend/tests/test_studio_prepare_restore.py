from types import SimpleNamespace

import pytest

from app import create_app
from app.api import simulation as api
from app.services import preparation


@pytest.fixture
def ask(monkeypatch):
    """Ask for the state of "sim_refresh" while the server has these saved tasks."""
    client = create_app().test_client()

    def ask(tasks):
        manager = SimpleNamespace(list_tasks=lambda **_: tasks, get_task=lambda _: None)
        for module in (api, preparation):
            monkeypatch.setattr(module, "TaskManager", lambda: manager)
        monkeypatch.setattr(api, "check_prepared", lambda _: (False, {}))
        return client.post("/api/simulation/prepare/status", json={"simulation_id": "sim_refresh"}).json["data"]
    return ask


def test_refresh_finds_persisted_preparation_task(ask):
    data = ask([{"task_id": "latest", "status": "processing", "progress": 45,
                 "metadata": {"simulation_id": "sim_refresh"}},
                {"task_id": "older", "status": "failed", "metadata": {"simulation_id": "sim_refresh"}}])
    assert (data["task_id"], data["status"], data["progress"]) == ("latest", "processing", 45)
    assert data["already_prepared"] is False


def test_interrupted_preparation_does_not_remain_not_started(ask, monkeypatch):
    monkeypatch.setattr(api, "SimulationManager", lambda: SimpleNamespace(get_simulation=lambda _: SimpleNamespace(
        status=api.SimulationStatus.PREPARING, error=None)))
    data = ask([])
    assert data["status"] == "failed"
    assert "手动重试" in data["error"]
