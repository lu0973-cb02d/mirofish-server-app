"""The graph of a project: building it, dropping it, and deleting the project with everything in it.

Lock order: project, then graph. Whatever starts something new in a project takes the same locks,
so what is checked here stays true until the change is made.
"""

import threading
from contextlib import nullcontext
from typing import Any, ContextManager, Dict, List, Optional

from zep_cloud import NotFoundError
from zep_cloud.core.api_error import ApiError as ZepApiError

from ..config import Config
from ..models.project import Project, ProjectManager, ProjectStatus
from ..models.task import TaskManager, TaskStatus
from ..utils.errors import Explained, Refused
from ..utils.failures import explain_failure
from ..utils.locale import get_locale, set_locale, t
from ..utils.logger import get_logger
from ..utils.zep import is_retryable_zep_error
from ..utils.zep_lifecycle import get_graph_readers, graph_lifecycle_lock
from .graph_builder import BatchSubmission, GraphBuilderService
from .preparation import active_preparation, start_preparation
from .report_agent import ReportManager
from .simulation_manager import SimulationManager
from .simulation_runner import ACTIVE_STATUSES, SimulationRunner
from .text_processor import TextProcessor
from .zep_graph_memory_updater import ZepGraphMemoryManager

logger = get_logger("mirofish.graph_jobs")

_BATCH_SIZE = 350


def _graph_lock(graph_id: Optional[str]) -> ContextManager:
    return graph_lifecycle_lock(graph_id) if graph_id else nullcontext()


def _get_project(project_id: str) -> Project:
    project = ProjectManager.get_project(project_id)
    if project is None:
        raise Refused(t("api.projectNotFound", id=project_id), 404)
    return project


def _is_building(project: Project) -> bool:
    if project.status != ProjectStatus.GRAPH_BUILDING or not project.graph_build_task_id:
        return False
    task = TaskManager().get_task(project.graph_build_task_id)
    return task is not None and task.status in {TaskStatus.PENDING, TaskStatus.PROCESSING}


def _require_idle(project: Project) -> None:
    """Refuse while anything works in the project or with its graph."""
    if _is_building(project):
        raise Refused("图谱正在构建，请等它完成。")
    if active_preparation(project_id=project.project_id):
        raise Refused("正在准备推演环境，请等它完成。")
    if project.graph_id and get_graph_readers(project.graph_id):
        raise Refused("正在写报告，请等它写完。")
    writing = project.graph_id and ZepGraphMemoryManager.get_simulation_ids_for_graph(project.graph_id)
    runs = [SimulationRunner.get_run_state(simulation.simulation_id)
            for simulation in SimulationManager().list_simulations(project.project_id)]
    if writing or any(run is not None and run.runner_status in ACTIVE_STATUSES for run in runs):
        raise Refused("推演还在进行，或者正在整理图谱。请先停止，或等它结束。")


def _delete_cloud_graph(graph_id: Optional[str]) -> None:
    if graph_id:
        try:
            GraphBuilderService().delete_graph(graph_id)
        except NotFoundError:
            logger.info("Zep Cloud graph already absent: %s", graph_id)


def _drop_graph(project: Project) -> Project:
    """Back to the state before the first build, in the cloud and here."""
    _delete_cloud_graph(project.graph_id)
    return ProjectManager.update_project(
        project.project_id, status=ProjectStatus.ONTOLOGY_GENERATED if project.ontology else ProjectStatus.CREATED,
        graph_id=None, graph_build_task_id=None, zep_batch_id=None, zep_batch_operation_id=None, error=None)


def reset_graph(project_id: str) -> Project:
    with ProjectManager.lock(project_id):
        project = _get_project(project_id)
        with _graph_lock(project.graph_id):
            _require_idle(project)
            return _drop_graph(project)


def delete_graph(graph_id: str) -> None:
    projects = ProjectManager.find_projects_by_graph_id(graph_id)
    if not projects:
        raise Refused("没有项目在用这个图谱。", 404)
    for project in projects:
        with ProjectManager.lock(project.project_id):
            if _get_project(project.project_id).graph_id == graph_id:
                reset_graph(project.project_id)


def delete_project(project_id: str) -> Dict[str, Any]:
    """Delete the graph at Zep, the simulations with their archives, the reports, and the project last.

    When a step fails, the project is still listed and can be deleted again.
    """
    with ProjectManager.lock(project_id):
        project = _get_project(project_id)
        with _graph_lock(project.graph_id):
            _require_idle(project)
            result: Dict[str, Any] = {}
            try:
                _delete_cloud_graph(project.graph_id)
            except Exception as error:
                # Without a valid key the graph stays out of reach. That must not keep the project here forever.
                refused = isinstance(error, ZepApiError) and error.status_code in (401, 403)
                if Config.ZEP_API_KEY and not refused:
                    raise Refused(f"云端图谱没有删掉，项目还保留着。{explain_failure(error)}", 502) from error
                result["warning"] = (f"Zep 密钥不可用，云端图谱没有删掉。需要的话请到 Zep 控制台手动删除："
                                     f"{project.graph_id}")
            simulations = SimulationManager().list_simulations(project_id)
            ids = {simulation.simulation_id for simulation in simulations}
            reports = [report for report in ReportManager.list_reports(limit=None) if report.simulation_id in ids]
            for simulation_id in ids:
                SimulationRunner.forget(simulation_id)
            for report in reports:
                ReportManager.delete_report(report.report_id)
            for simulation_id in ids:
                SimulationManager().delete_simulation(simulation_id)
            ProjectManager.delete_project(project_id)
    logger.info("项目已删除: %s, %s 场推演, %s 份报告", project_id, len(simulations), len(reports))
    return {**result, "deleted_simulations": len(simulations), "deleted_reports": len(reports)}


def recover_after_restart() -> List[str]:
    """Called when the engine starts: whatever worked on these projects is gone."""
    cut_off = {ProjectStatus.GRAPH_BUILDING: "图谱构建被中断了。点重试会接着做。",
               ProjectStatus.CREATED: "分析材料时被中断了，请重新新建一次。"}
    projects = [project for project in ProjectManager.list_projects(limit=None) if project.status in cut_off]
    for project in projects:
        ProjectManager.update_project(project.project_id, status=ProjectStatus.FAILED, error=cut_off[project.status])
    return [project.project_id for project in projects]


# ---- building ------------------------------------------------------------

def start_build(project_id: str, *, force: bool = False, graph_name: Optional[str] = None,
                chunk_size: Optional[int] = None, chunk_overlap: Optional[int] = None,
                auto_prepare: bool = False) -> Dict[str, Any]:
    """Start in the background and return what the API answers.

    A finished graph is returned as it is unless ``force``. After an interruption or a timeout the
    data is often at Zep already: then the build goes on with it instead of paying for it twice.
    ``auto_prepare`` goes on with the simulation as soon as the graph is there.
    """
    if not Config.ZEP_API_KEY:
        raise Refused(t("api.zepApiKeyMissing"), 500)
    with ProjectManager.lock(project_id):
        return _start_locked(_get_project(project_id), force, graph_name, chunk_size, chunk_overlap, auto_prepare)


def _start_locked(project: Project, force: bool, graph_name: Optional[str], chunk_size: Optional[int],
                  chunk_overlap: Optional[int], auto_prepare: bool) -> Dict[str, Any]:
    project_id = project.project_id
    if project.status == ProjectStatus.CREATED or not project.ontology:
        raise Refused(t("api.ontologyNotGenerated"), 400)
    building = _is_building(project)
    if building or (project.status == ProjectStatus.GRAPH_COMPLETED and not force):
        return {"project_id": project_id, "task_id": project.graph_build_task_id, "graph_id": project.graph_id,
                "reused": True, "message": t("api.graphBuilding") if building else t("progress.graphBuildComplete")}

    # Without a word about it, cut the text as last time: only then can an earlier upload be continued.
    chunk_size = (project.chunk_size or Config.DEFAULT_CHUNK_SIZE) if chunk_size is None else chunk_size
    if chunk_overlap is None:
        chunk_overlap = Config.DEFAULT_CHUNK_OVERLAP if project.chunk_overlap is None else project.chunk_overlap
    if type(chunk_size) is not int or type(chunk_overlap) is not int or not 0 <= chunk_overlap < chunk_size:
        raise Refused("chunk_size 必须是正整数，chunk_overlap 必须小于 chunk_size。", 400)
    text = ProjectManager.get_extracted_text(project_id)
    if not text:
        raise Refused(t("api.textNotFound"), 400)

    resume = not force and _can_resume(project)
    if not resume:
        if project.status == ProjectStatus.GRAPH_BUILDING and not force:
            error = "构建被中断，Zep 里的数据也没法接着用，请点重试重新构建。"
            ProjectManager.update_project(project_id, status=ProjectStatus.FAILED, error=error)
            raise Refused(error, task_id=project.graph_build_task_id, recoverable=True)
        if project.graph_id:
            # Only touch the cloud after the whole request has been checked.
            with graph_lifecycle_lock(project.graph_id):
                _require_idle(project)
                _drop_graph(project)

    name = graph_name or project.name or "MiroFish Graph"
    task_id = TaskManager().create_task(f"构建图谱: {name}", metadata={"project_id": project_id})
    ProjectManager.update_project(project_id, status=ProjectStatus.GRAPH_BUILDING, graph_build_task_id=task_id,
                                  chunk_size=chunk_size, chunk_overlap=chunk_overlap, error=None)
    threading.Thread(target=_build, daemon=True, name=f"build-{project_id}", args=(
        task_id, project_id, name, text, resume, auto_prepare, get_locale())).start()
    return {"project_id": project_id, "task_id": task_id, "resumed": resume,
            "message": t("api.graphBuildStarted", taskId=task_id)}


def _can_resume(project: Project) -> bool:
    """Whether Zep still has, or has already processed, the data of the last attempt."""
    if project.status not in (ProjectStatus.GRAPH_BUILDING, ProjectStatus.FAILED) or not (
            project.graph_id and project.zep_batch_id and project.zep_batch_operation_id):
        return False
    try:
        status = getattr(GraphBuilderService().get_batch_summary(project.zep_batch_id), "status", None)
    except Exception as error:
        # Zep cannot be reached right now, which says nothing about the data. Deleting it would be a waste.
        if is_retryable_zep_error(error):
            raise
        logger.warning("查询 Zep 批次失败，改为重新构建: %s", type(error).__name__)
        return False
    return status in {"queued", "processing", "succeeded"}


def _build(task_id: str, project_id: str, name: str, text: str, resume: bool, auto_prepare: bool,
           locale: str) -> None:
    set_locale(locale)
    tasks = TaskManager()

    def report(progress: int, message: str) -> None:
        tasks.update_task(task_id, progress=progress, message=message)

    try:
        logger.info("[%s] 开始构建图谱: %s", task_id, project_id)
        tasks.update_task(task_id, status=TaskStatus.PROCESSING, message=t("progress.initGraphService"))
        builder = GraphBuilderService()
        report(5, t("progress.textChunking"))
        project = _get_project(project_id)
        chunks = TextProcessor.split_text(text, chunk_size=project.chunk_size, overlap=project.chunk_overlap)
        builder.validate_batch_chunks(chunks, batch_size=_BATCH_SIZE)
        if resume:
            graph_id, submission = project.graph_id, _last_submission(builder, project, chunks)
        else:
            graph_id, submission = _submit(builder, project, name, chunks, report)
        report(55, t("progress.waitingZepProcess"))
        try:
            builder._wait_for_batch(submission, lambda message, ratio: report(55 + int(ratio * 35), message))
        except TimeoutError as error:
            raise Explained("Zep 一个小时还没有处理完资料。过一会儿再点重试，会接着等，不用重新上传。") from error
        report(95, t("progress.fetchingGraphData"))
        graph = builder.get_graph_data(graph_id)
        result = {"project_id": project_id, "graph_id": graph_id, "node_count": graph.get("node_count", 0),
                  "edge_count": graph.get("edge_count", 0), "chunk_count": len(chunks),
                  "zep_batch_id": submission.batch_id}
        logger.info("[%s] 图谱构建完成: %s", task_id, result)
        with ProjectManager.lock(project_id):
            project = ProjectManager.update_project(project_id, status=ProjectStatus.GRAPH_COMPLETED, error=None)
            if auto_prepare:
                # Before the task ends: whoever waits for it finds the next step already going on.
                result.update(_prepare_next(project))
            tasks.update_task(task_id, status=TaskStatus.COMPLETED, progress=100, result=result,
                              message=t("progress.graphBuildComplete"))
    except Exception as error:
        logger.exception("[%s] 图谱构建失败", task_id)
        reason = explain_failure(error)
        with ProjectManager.lock(project_id):
            ProjectManager.update_project(project_id, status=ProjectStatus.FAILED, error=reason)
            tasks.update_task(task_id, status=TaskStatus.FAILED, error=reason,
                              message=t("progress.buildFailed", error=reason))


def _last_submission(builder: GraphBuilderService, project: Project, chunks: list) -> BatchSubmission:
    operation_id = builder.build_operation_id(project.graph_id, chunks)
    if operation_id != project.zep_batch_operation_id:
        ProjectManager.update_project(project.project_id, zep_batch_id=None, zep_batch_operation_id=None)
        raise Explained("资料的切分方式和上次不同，Zep 里的数据接不上了。再点一次重试会重新构建。")
    return BatchSubmission(batch_id=project.zep_batch_id, operation_id=operation_id, episode_uuids=[],
                           item_count=len(chunks))


def _submit(builder: GraphBuilderService, project: Project, name: str, chunks: list, report) -> tuple:
    """Create the graph and send the text. Every identity is saved before the request that uses it."""
    project_id = project.project_id
    report(10, t("progress.creatingZepGraph"))
    graph_id = builder.create_graph(
        name=name, graph_id_callback=lambda graph: ProjectManager.update_project(project_id, graph_id=graph))
    report(15, t("progress.settingOntology"))
    builder.set_ontology(graph_id, project.ontology)
    report(15, t("progress.addingChunks", count=len(chunks)))
    return graph_id, builder.add_text_batches(
        graph_id, chunks, batch_size=_BATCH_SIZE,
        progress_callback=lambda message, ratio: report(15 + int(ratio * 40), message),
        batch_created_callback=lambda batch, operation: ProjectManager.update_project(
            project_id, zep_batch_id=batch, zep_batch_operation_id=operation))


def _prepare_next(project: Project) -> Dict[str, Any]:
    """Go on with the simulation as the user would. When that fails, the button is still there."""
    result: Dict[str, Any] = {}
    try:
        simulation = SimulationManager().create_simulation(project_id=project.project_id, graph_id=project.graph_id)
        result["simulation_id"] = simulation.simulation_id
        start_preparation(simulation.simulation_id)
    except Exception as error:
        logger.exception("图谱建好后没能自动开始准备: %s", project.project_id)
        result["auto_prepare_error"] = explain_failure(error)
    return result
