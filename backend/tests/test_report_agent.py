"""The report writer against what models and half written files really give it."""

from types import SimpleNamespace

import pytest
from zep_cloud.core.api_error import ApiError

from app.services.report_agent import Report, ReportAgent, ReportManager, ReportStatus
from app.services.zep_tools import ZepToolsService


def agent_answering(answer):
    agent = ReportAgent.__new__(ReportAgent)
    agent.graph_id, agent.simulation_requirement = "graph", "推演"
    agent.zep_tools = SimpleNamespace(get_simulation_context=lambda **_: {})
    agent.llm = SimpleNamespace(chat_json=lambda **_: answer, chat=lambda **_: answer)
    return agent


@pytest.mark.parametrize("answer", [
    {}, {"sections": []}, {"title": None, "sections": None}, {"outline": {"sections": [{"title": "一"}]}},
    {"sections": [{"title": None}, {}]},
])
def test_an_outline_without_chapters_is_replaced_by_the_default_one(answer):
    outline = agent_answering(answer).plan_outline()
    assert len(outline.sections) == 3 and outline.title and all(section.title for section in outline.sections)


def test_an_outline_with_null_fields_stays_usable():
    outline = agent_answering({"title": None, "summary": None, "sections": [{"title": "一"}]}).plan_outline()
    assert outline.title and outline.summary == "" and [section.title for section in outline.sections] == ["一"]


@pytest.mark.parametrize("call", [
    '{"tool": "quick_search", "params": {"query": "q"}}',
    '{"name": "quick_search", "parameters": null}',
    '{"name": "quick_search", "parameters": "q"}',
    '{"parameters": {"query": "q"}}',
])
def test_a_tool_call_in_another_shape_does_not_break_the_chat(monkeypatch, call):
    answers = [f"<tool_call>{call}</tool_call>", "回答"]
    agent = agent_answering(None)
    agent.llm = SimpleNamespace(chat=lambda **_: answers.pop(0) if len(answers) > 1 else answers[0])
    agent.simulation_id = "sim"
    agent.zep_tools = SimpleNamespace(quick_search=lambda **_: SimpleNamespace(to_text=lambda: "结果"))
    monkeypatch.setattr(ReportManager, "get_report_by_simulation", classmethod(lambda _cls, _sid: None))
    monkeypatch.setattr(agent, "_get_tools_description", lambda: "")
    assert agent.chat("问题")["response"] in ("回答", "")
    for parsed in agent._parse_tool_calls(f"<tool_call>{call}</tool_call>"):
        assert parsed["name"] == "quick_search" and isinstance(parsed["parameters"], dict)


@pytest.mark.parametrize("failures, status", [(3, "failed"), (2, "completed")])
def test_a_section_without_any_answer_from_the_graph_is_not_a_report(tmp_path, monkeypatch, failures, status):
    monkeypatch.setattr(ReportManager, "REPORTS_DIR", str(tmp_path))
    call = '<tool_call>{"name": "quick_search", "parameters": {"query": "q"}}</tool_call>'
    answers = [call] * 3 + ["Final Answer: 正文"]
    searches = []

    def quick_search(**_):
        searches.append(1)
        if len(searches) <= failures:
            raise ApiError(status_code=401, body="unauthorized")
        return SimpleNamespace(to_text=lambda: "事实")

    agent = agent_answering(None)
    agent.simulation_id, agent.console_logger = "sim", None
    agent.llm = SimpleNamespace(chat=lambda **_: answers.pop(0),
                                chat_json=lambda **_: {"title": "报告", "sections": [{"title": "一"}]})
    agent.zep_tools.quick_search = quick_search
    monkeypatch.setattr(agent, "_get_tools_description", lambda: "", raising=False)
    report = agent.generate_report(report_id="report_1")
    assert report.status.value == status and len(searches) == 3
    if status == "failed":
        assert "Zep 密钥" in report.error and ReportManager.get_written_sections("report_1") == []


@pytest.mark.parametrize("damaged", ["meta.json", "progress.json"])
def test_a_half_written_report_file_does_not_stop_the_engine_from_starting(tmp_path, monkeypatch, damaged):
    monkeypatch.setattr(ReportManager, "REPORTS_DIR", str(tmp_path))
    for name, status in (("report_1", ReportStatus.GENERATING), ("report_2", ReportStatus.COMPLETED)):
        ReportManager.save_report(Report(report_id=name, simulation_id="sim", graph_id="graph",
                                         simulation_requirement="推演", status=status))
    ReportManager.update_progress("report_1", "generating", 40, "写作中")
    # What a killed process or a full disk left behind with older versions.
    (tmp_path / "report_1" / damaged).write_bytes('{"status": "gener'.encode() + "写".encode()[:1])
    ReportManager.fail_interrupted()
    assert "report_2" in [report.report_id for report in ReportManager.list_reports()]


@pytest.mark.parametrize("platform, label", [("reddit", "Reddit"), ("twitter", "Twitter")])
def test_an_interview_after_a_single_platform_run_names_only_that_platform(monkeypatch, platform, label):
    from app.services.simulation_runner import SimulationRunner
    monkeypatch.setattr(SimulationRunner, "get_run_state",
                        classmethod(lambda _cls, _sid: SimpleNamespace(platforms=(platform,))))
    monkeypatch.setattr(SimulationRunner, "interview_agents_batch", classmethod(lambda _cls, **_: {
        "success": True, "result": {"results": {f"{platform}_0": {"response": "我支持这个决定。"}}}}))
    tools = ZepToolsService.__new__(ZepToolsService)
    monkeypatch.setattr(tools, "_load_agent_profiles", lambda _sid: [{"username": "甲"}])
    monkeypatch.setattr(tools, "_select_agents_for_interview", lambda **_: ([{"username": "甲"}], [0], ""))
    monkeypatch.setattr(tools, "_generate_interview_summary", lambda **_: "")
    result = tools.interview_agents("sim", "看法", custom_questions=["你怎么看"])
    answer = result.interviews[0].response
    assert answer == f"【{label}平台回答】\n我支持这个决定。"
