"""Starting a report: from the button, or by itself when a simulation is done."""

import threading
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from ..models.project import ProjectManager, ProjectStatus
from ..models.task import TaskManager, TaskStatus
from ..utils.errors import Refused
from ..utils.failures import explain_failure
from ..utils.locale import get_locale, set_locale, t
from ..utils.logger import get_logger
from ..utils.zep_lifecycle import graph_lifecycle_lock, register_graph_reader, unregister_graph_reader
from .report_agent import Report, ReportAgent, ReportManager, ReportStatus
from .simulation_manager import SimulationManager
from .simulation_runner import ACTIVE_STATUSES, RunnerStatus, SimulationRunner
from .zep_graph_memory_updater import ZepGraphMemoryManager

logger = get_logger("mirofish.report_jobs")


def active_report_task(simulation_id: str) -> Optional[Dict[str, Any]]:
    return next((task for task in TaskManager().list_tasks(task_type="report_generate")
                 if task.get("metadata", {}).get("simulation_id") == simulation_id
                 and task.get("status") in {TaskStatus.PENDING.value, TaskStatus.PROCESSING.value}), None)


def start_report(simulation_id: str, force: bool = False) -> Dict[str, Any]:
    """Start writing in the background and return what the API answers.

    A finished report is returned as it is unless ``force``. One that failed half way is
    continued: its outline and the chapters it already has were paid for.
    """
    simulation = SimulationManager().get_simulation(simulation_id)
    if simulation is None:
        raise Refused(t("api.simulationNotFound", id=simulation_id), 404)
    project = ProjectManager.get_project(simulation.project_id)
    if project is None:
        raise Refused(t("api.projectNotFound", id=simulation.project_id), 404)
    if not project.graph_id:
        raise Refused(t("api.missingGraphIdEnsure"), 400)
    # Deleting the graph and starting a simulation take the same lock. What is checked here
    # stays true until the report is registered as a reader of the graph.
    with graph_lifecycle_lock(project.graph_id):
        return _start_locked(simulation_id, project.graph_id, force)


def _start_locked(simulation_id: str, graph_id: str, force: bool) -> Dict[str, Any]:
    simulation = SimulationManager().get_simulation(simulation_id)
    project = ProjectManager.get_project(simulation.project_id) if simulation else None
    if project is None or project.graph_id != graph_id:
        raise Refused("项目的图谱刚刚变了，请刷新后再试。")
    if project.status != ProjectStatus.GRAPH_COMPLETED:
        raise Refused("项目的图谱还没有建好，暂时不能写报告。")
    if simulation.graph_id and simulation.graph_id != graph_id:
        raise Refused("图谱在推演之后重建过，请重新准备环境并推演，再写报告。")
    if not project.simulation_requirement:
        raise Refused(t("api.missingSimRequirement"), 400)

    run = SimulationRunner.get_run_state(simulation_id)
    writing_graph = ZepGraphMemoryManager.get_updater(simulation_id) is not None
    if writing_graph or (run is not None and run.runner_status in ACTIVE_STATUSES):
        raise Refused("推演还在进行，或者正在整理图谱。等它结束后再写报告。", ingestion_pending=writing_graph)
    if run is None or run.runner_status not in (RunnerStatus.COMPLETED, RunnerStatus.STOPPED):
        raise Refused("这场推演没有可用的记录，请重新推演后再写报告。")

    # The reply to an earlier request may have been lost: hand out the running task again.
    active = active_report_task(simulation_id)
    if active is not None:
        return {"simulation_id": simulation_id, "report_id": active["metadata"]["report_id"],
                "task_id": active["task_id"], "status": "generating", "reused": True,
                "message": "报告正在生成，已恢复当前任务。"}

    latest = ReportManager.get_report_by_simulation(simulation_id)
    if latest is not None and latest.status == ReportStatus.COMPLETED and not force:
        return {"simulation_id": simulation_id, "report_id": latest.report_id, "status": "completed",
                "message": t("api.reportAlreadyExists"), "already_generated": True}
    if latest is not None and latest.status == ReportStatus.FAILED and latest.graph_id == graph_id:
        report = latest  # carry on
    else:
        report = Report(report_id=f"report_{uuid.uuid4().hex[:12]}", simulation_id=simulation_id, graph_id=graph_id,
                        simulation_requirement=project.simulation_requirement, status=ReportStatus.PENDING,
                        created_at=datetime.now().isoformat())
    report_id = report.report_id
    # The answer says the report is being written, so nobody may find the old failure any more.
    report.status, report.error = ReportStatus.PENDING, None
    ReportManager.save_report(report)

    task_id = TaskManager().create_task(task_type="report_generate", metadata={
        "simulation_id": simulation_id, "graph_id": graph_id, "report_id": report_id})
    register_graph_reader(graph_id, report_id)
    try:
        threading.Thread(target=_write, daemon=True, name=f"report-{report_id}", args=(
            task_id, report_id, simulation_id, graph_id, project.simulation_requirement, get_locale())).start()
    except Exception as error:
        unregister_graph_reader(graph_id, report_id)
        _fail(report_id, explain_failure(error))
        raise
    return {"simulation_id": simulation_id, "report_id": report_id, "task_id": task_id, "status": "generating",
            "message": t("api.reportGenerateStarted"), "already_generated": False}


def _fail(report_id: str, reason: str) -> None:
    report = ReportManager.get_report(report_id)
    if report is not None and report.status != ReportStatus.COMPLETED:
        report.status, report.error = ReportStatus.FAILED, reason
        ReportManager.save_report(report)


def _write(task_id: str, report_id: str, simulation_id: str, graph_id: str, requirement: str, locale: str) -> None:
    """The task ends last. Once it has, the simulation can be run again or the report continued."""
    set_locale(locale)
    tasks = TaskManager()
    try:
        try:
            tasks.update_task(task_id, status=TaskStatus.PROCESSING, progress=0, message=t("api.initReportAgent"))
            agent = ReportAgent(graph_id=graph_id, simulation_id=simulation_id, simulation_requirement=requirement)
            report = agent.generate_report(
                progress_callback=lambda stage, progress, message: tasks.update_task(
                    task_id, progress=progress, message=f"[{stage}] {message}"),
                report_id=report_id)
            ReportManager.save_report(report)
        finally:
            unregister_graph_reader(graph_id, report_id)
        if report.status == ReportStatus.COMPLETED:
            tasks.complete_task(task_id, result={
                "report_id": report_id, "simulation_id": simulation_id, "status": "completed"})
        else:
            tasks.fail_task(task_id, report.error or t("api.reportGenerateFailed"))
    except Exception as error:
        logger.exception("报告生成失败: %s", report_id)
        try:
            _fail(report_id, explain_failure(error))
        finally:
            tasks.fail_task(task_id, explain_failure(error))
