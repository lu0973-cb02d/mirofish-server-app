"""Each kind of work reaches its own model order on the Studio's local model router."""

import importlib.util
import sys
from pathlib import Path

import pytest

from app.config import Config
from app.utils.llm_client import LLMClient

ROUTER = "http://127.0.0.1:47001"


@pytest.fixture
def routed(monkeypatch):
    monkeypatch.setenv("MIROFISH_LLM_ROUTER", ROUTER + "/")
    monkeypatch.setattr(Config, "LLM_API_KEY", "router-fixture-token")
    monkeypatch.setattr(Config, "LLM_BASE_URL", ROUTER + "/v1")
    monkeypatch.setattr(Config, "LLM_MODEL_NAME", "mirofish-auto")


@pytest.mark.parametrize("task", Config.LLM_TASKS)
def test_every_kind_of_work_has_its_own_router_address(routed, task):
    settings = Config.llm_for(task)
    assert settings == {"api_key": "router-fixture-token", "base_url": f"{ROUTER}/r/{task}/v1",
                        "model": "mirofish-auto"}
    client = LLMClient(task=task)
    assert str(client.client.base_url).rstrip("/") == f"{ROUTER}/r/{task}/v1"


def test_without_router_every_kind_of_work_keeps_the_single_model(monkeypatch):
    monkeypatch.delenv("MIROFISH_LLM_ROUTER", raising=False)
    monkeypatch.setattr(Config, "LLM_API_KEY", "direct-fixture-key")
    monkeypatch.setattr(Config, "LLM_BASE_URL", "https://direct.invalid/v1")
    assert Config.llm_for("report")["base_url"] == "https://direct.invalid/v1"
    assert str(LLMClient().client.base_url).rstrip("/") == "https://direct.invalid/v1"
    with pytest.raises(ValueError):
        Config.llm_for("unknown")


def test_backend_features_pick_their_kind_of_work(routed, monkeypatch):
    from app.services.ontology_generator import OntologyGenerator
    from app.services.oasis_profile_generator import OasisProfileGenerator
    from app.services.simulation_config_generator import SimulationConfigGenerator
    from app.services import report_agent, zep_tools

    assert OntologyGenerator().llm_client.base_url.endswith("/r/graph/v1")
    assert OasisProfileGenerator().base_url.endswith("/r/prep/v1")
    assert SimulationConfigGenerator().base_url.endswith("/r/prep/v1")

    class FakeTools:
        def __init__(self, llm_client=None):
            self.llm_client = llm_client
    monkeypatch.setattr(report_agent, "ZepToolsService", FakeTools)
    writer = report_agent.ReportAgent(graph_id="g", simulation_id="s", simulation_requirement="r")
    assistant = report_agent.ReportAgent(graph_id="g", simulation_id="s", simulation_requirement="r", llm_task="chat")
    assert writer.llm.base_url.endswith("/r/report/v1")
    assert assistant.llm.base_url.endswith("/r/chat/v1")
    assert assistant.zep_tools.llm_client is assistant.llm  # its sub-questions follow the same order

    tools = zep_tools.ZepToolsService.__new__(zep_tools.ZepToolsService)
    tools._llm_client = None
    assert tools.llm.base_url.endswith("/r/report/v1")


def _llm_route():
    path = Path(__file__).resolve().parents[1] / "scripts" / "llm_route.py"
    spec = importlib.util.spec_from_file_location("fixture_llm_route", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_simulation_scripts_use_the_simulation_order_then_chat_for_interviews(routed):
    route = _llm_route()
    assert route.route_base_url("simulation", "https://fallback.invalid/v1") == f"{ROUTER}/r/simulation/v1"
    from camel.models import ModelFactory
    from camel.types import ModelPlatformType
    model = ModelFactory.create(model_platform=ModelPlatformType.OPENAI, model_type="mirofish-auto",
                                api_key="router-fixture-token", url=route.route_base_url("simulation"))
    assert str(model._client.base_url).rstrip("/") == f"{ROUTER}/r/simulation/v1"
    assert route.switch_model_route(model, "chat") is True
    for client in (model._client, model._async_client):
        assert str(client.base_url).rstrip("/") == f"{ROUTER}/r/chat/v1"


def test_simulation_scripts_without_router_keep_their_address(monkeypatch):
    monkeypatch.delenv("MIROFISH_LLM_ROUTER", raising=False)
    route = _llm_route()
    assert route.route_base_url("simulation", "https://fallback.invalid/v1") == "https://fallback.invalid/v1"
    assert route.switch_model_route(object(), "chat") is False
