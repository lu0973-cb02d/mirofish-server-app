"""Preparing a simulation: from the button, or by itself when the graph is done."""

import json
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from ..config import Config
from ..models.project import Project, ProjectManager, ProjectStatus
from ..models.task import TaskManager, TaskStatus
from ..utils.errors import Refused
from ..utils.failures import explain_failure
from ..utils.locale import get_locale, set_locale, t
from ..utils.logger import get_logger
from ..utils.zep_lifecycle import graph_lifecycle_lock
from .simulation_manager import PROFILE_FILES, SimulationManager, SimulationStatus
from .simulation_runner import ACTIVE_STATUSES, SimulationRunner

logger = get_logger("mirofish.preparation")

# Where each stage lies on the progress bar. Writing the characters takes most of the time.
_STAGES = {
    "reading": (0, 10, "progress.readingGraphEntities"),
    "generating_profiles": (10, 85, "progress.generatingProfiles"),
    "generating_config": (85, 100, "progress.generatingSimConfig"),
}


def check_prepared(simulation_id: str, platform: str = "parallel") -> Tuple[bool, Dict[str, Any]]:
    """Whether everything a run on ``platform`` needs is there, and what there is."""
    directory = os.path.join(Config.OASIS_SIMULATION_DATA_DIR, simulation_id)
    try:
        with open(os.path.join(directory, "state.json"), encoding="utf-8") as handle:
            state = json.load(handle)
    except FileNotFoundError:
        return False, {"reason": "没有这场推演"}
    except (OSError, ValueError) as error:
        return False, {"reason": f"读取状态文件失败: {error}"}
    platforms = [name for name in PROFILE_FILES if state.get(f"enable_{name}", True)]
    if platform != "parallel":
        platforms = [platform]
    required = ["simulation_config.json", *(PROFILE_FILES[name] for name in platforms)]
    missing = [name for name in required if not os.path.exists(os.path.join(directory, name))]
    if missing or not state.get("config_generated"):
        return False, {"reason": "准备还没有完成", "missing_files": missing, "status": state.get("status")}
    return True, {
        "existing_files": ["state.json", *required],
        **{name: state.get(name) for name in ("status", "entities_count", "profiles_count", "entity_types",
                                              "config_generated", "created_at", "updated_at")},
    }


def active_preparation(**owner: str) -> Optional[Dict[str, Any]]:
    """The unfinished task of a ``simulation_id`` or a ``project_id``."""
    return next((task for task in TaskManager().list_tasks(task_type="simulation_prepare")
                 if owner.items() <= task.get("metadata", {}).items()
                 and task.get("status") in {TaskStatus.PENDING.value, TaskStatus.PROCESSING.value}), None)


def start_preparation(simulation_id: str, *, force: bool = False, entity_types: Optional[List[str]] = None,
                      use_llm: bool = True, parallel: int = 5) -> Dict[str, Any]:
    """Start in the background and return what the API answers.

    A finished preparation is returned as it is unless ``force``. One that failed half way is
    continued in either case: the characters it already has were paid for.
    """
    simulation = SimulationManager().get_simulation(simulation_id)
    if simulation is None:
        raise Refused(t("api.simulationNotFound", id=simulation_id), 404)
    project = ProjectManager.get_project(simulation.project_id)
    if project is None:
        raise Refused(t("api.projectNotFound", id=simulation.project_id), 404)
    if not project.graph_id:
        raise Refused(t("api.graphNotBuilt"), 400)
    options = {"defined_entity_types": entity_types, "use_llm_for_profiles": use_llm,
               "parallel_profile_count": parallel}
    # Deleting the graph and starting a run take the same lock. What is checked here stays true
    # until the task is registered.
    with graph_lifecycle_lock(project.graph_id):
        return _start_locked(simulation_id, project.graph_id, force, options)


def _start_locked(simulation_id: str, graph_id: str, force: bool, options: Dict[str, Any]) -> Dict[str, Any]:
    manager = SimulationManager()
    simulation = manager.get_simulation(simulation_id)
    project = ProjectManager.get_project(simulation.project_id) if simulation else None
    if project is None or project.graph_id != graph_id:
        raise Refused("项目的图谱刚刚变了，请刷新后再试。")

    # Comes before ``force`` and before the finished files: two workers must never write the same ones.
    active = active_preparation(simulation_id=simulation_id)
    if active is not None:
        return {"simulation_id": simulation_id, "task_id": active["task_id"], "status": "preparing",
                "message": "准备任务正在进行，已返回当前任务。", "already_prepared": False, "reused": True,
                "expected_entities_count": simulation.entities_count, "entity_types": simulation.entity_types}
    if not force and simulation.graph_id == graph_id:
        prepared, info = check_prepared(simulation_id)
        if prepared:
            return {"simulation_id": simulation_id, "status": "ready", "message": t("api.alreadyPrepared"),
                    "already_prepared": True, "prepare_info": info}

    if project.status != ProjectStatus.GRAPH_COMPLETED:
        raise Refused("项目的图谱还没有建好，暂时不能准备推演。")
    if not project.simulation_requirement:
        raise Refused(t("api.projectMissingRequirement"), 400)
    run = SimulationRunner.get_run_state(simulation_id)
    if run is not None and run.runner_status in ACTIVE_STATUSES:
        raise Refused("推演正在进行，请先停止或等它结束，再重新准备。")

    task_id = TaskManager().create_task(task_type="simulation_prepare", metadata={
        "simulation_id": simulation_id, "project_id": project.project_id})
    try:
        simulation.graph_id = graph_id  # after a rebuild of the graph, the new one
        simulation.status, simulation.error = SimulationStatus.PREPARING, None
        manager._save_simulation_state(simulation)
        threading.Thread(target=_prepare, daemon=True, name=f"prepare-{simulation_id}",
                         args=(task_id, simulation_id, project, options, get_locale())).start()
    except Exception:
        _fail(task_id, simulation_id, "准备任务未能启动，请重试。")
        raise
    return {"simulation_id": simulation_id, "task_id": task_id, "status": "preparing",
            "message": t("api.prepareStarted"), "already_prepared": False, "reused": False,
            "expected_entities_count": simulation.entities_count, "entity_types": simulation.entity_types}


def _fail(task_id: str, simulation_id: str, message: str) -> None:
    """The task ends last. Once it has, a retry may start and own the state."""
    try:
        manager = SimulationManager()
        simulation = manager.get_simulation(simulation_id)
        if simulation is not None:
            simulation.status, simulation.error = SimulationStatus.FAILED, message
            manager._save_simulation_state(simulation)
    finally:
        TaskManager().fail_task(task_id, message)


def recover_after_restart() -> List[str]:
    """Preparations the last shutdown cut off would otherwise look as if they were still going on."""
    manager = SimulationManager()
    interrupted = [simulation for simulation in manager.list_simulations()
                   if simulation.status == SimulationStatus.PREPARING]
    for simulation in interrupted:
        if check_prepared(simulation.simulation_id)[0]:  # it had not changed anything yet
            simulation.status = SimulationStatus.READY
        else:
            simulation.status = SimulationStatus.FAILED
            simulation.error = "准备被中断了。已经写好的角色都保存着，重试时会接着写。"
        manager._save_simulation_state(simulation)
    return [simulation.simulation_id for simulation in interrupted]


def _prepare(task_id: str, simulation_id: str, project: Project, options: Dict[str, Any], locale: str) -> None:
    set_locale(locale)
    tasks = TaskManager()

    def report(stage: str, percent: int, message: str, current: int = 0, total: int = 0) -> None:
        start, end, key = _STAGES[stage]
        name, number = t(key), list(_STAGES).index(stage) + 1
        count = f"{current}/{total} - " if total else ""
        tasks.update_task(
            task_id, progress=start + (end - start) * percent // 100,
            message=f"[{number}/{len(_STAGES)}] {name}: {count}{message}",
            progress_detail={"current_stage": stage, "current_stage_name": name, "stage_index": number,
                             "total_stages": len(_STAGES), "stage_progress": percent, "current_item": current,
                             "total_items": total, "item_description": message})

    try:
        tasks.update_task(task_id, status=TaskStatus.PROCESSING, progress=0, message=t("progress.startPreparingEnv"))
        simulation = SimulationManager().prepare_simulation(
            simulation_id=simulation_id,
            simulation_requirement=project.simulation_requirement,
            document_text=ProjectManager.get_extracted_text(project.project_id) or "",
            ontology=project.ontology,
            progress_callback=report,
            **options)
        tasks.complete_task(task_id, result=simulation.to_simple_dict())
    except Exception as error:
        logger.exception("准备推演失败: %s", simulation_id)
        _fail(task_id, simulation_id, explain_failure(error))
