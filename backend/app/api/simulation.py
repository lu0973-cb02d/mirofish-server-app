"""
模拟相关API路由
Step2: Zep实体读取与过滤、OASIS模拟准备与运行（全程自动化）
"""

import os
from contextlib import nullcontext
from flask import request, jsonify, send_file

from . import simulation_bp
from ..config import Config
from ..services.zep_entity_reader import ZepEntityReader
from ..services.oasis_profile_generator import OasisProfileGenerator
from ..services.preparation import active_preparation, check_prepared, start_preparation
from ..services.simulation_manager import PROFILE_FILES, SimulationManager, SimulationState, SimulationStatus
from ..services.simulation_runner import (
    ACTIVE_STATUSES,
    SimulationRunner,
    RunnerStatus,
    SimulationStopPending,
)
from ..services.report_agent import ReportManager
from ..services.report_jobs import active_report_task
from ..services.zep_graph_memory_updater import GraphWrites
from ..utils.simulation_scripts import activity_schedule
from ..utils.logger import get_logger
from ..utils.locale import t
from ..utils.zep_lifecycle import get_graph_readers, graph_lifecycle_lock
from ..models.project import ProjectManager, ProjectStatus
from ..models.task import TaskManager

logger = get_logger('mirofish.api.simulation')

def _refuse(message: str, status: int = 400, **details):
    return jsonify({"success": False, "error": message, **details}), status


def _get_default_platform(simulation_id: str) -> str:
    """
    根据模拟配置返回默认平台

    只跑了一个平台时就是那个平台，否则读取 SimulationState 中的
    enable_twitter / enable_reddit 设置，而非硬编码 'reddit'。

    Args:
        simulation_id: 模拟ID

    Returns:
        'twitter' 或 'reddit'
    """
    try:
        run_state = SimulationRunner.get_run_state(simulation_id)
        if run_state and run_state.platform != "parallel":
            return run_state.platform
        manager = SimulationManager()
        state = manager._load_simulation_state(simulation_id)
        if state:
            return state.get_default_platform()
    except Exception:
        pass
    return "reddit"


# Interview prompt 优化前缀
# 添加此前缀可以避免Agent调用工具，直接用文本回复
INTERVIEW_PROMPT_PREFIX = "结合你的人设、所有的过往记忆与行动，不调用任何工具直接用文本回复我："


def optimize_interview_prompt(prompt: str) -> str:
    """
    优化Interview提问，添加前缀避免Agent调用工具
    
    Args:
        prompt: 原始提问
        
    Returns:
        优化后的提问
    """
    if not prompt:
        return prompt
    # 避免重复添加前缀
    if prompt.startswith(INTERVIEW_PROMPT_PREFIX):
        return prompt
    return f"{INTERVIEW_PROMPT_PREFIX}{prompt}"


# ============== 实体读取接口 ==============

@simulation_bp.route('/entities/<graph_id>', methods=['GET'])
def get_graph_entities(graph_id: str):
    """
    获取图谱中的所有实体（已过滤）
    
    只返回符合预定义实体类型的节点（Labels不只是Entity的节点）
    
    Query参数：
        entity_types: 逗号分隔的实体类型列表（可选，用于进一步过滤）
        enrich: 是否获取相关边信息（默认true）
    """
    if not Config.ZEP_API_KEY:
        return jsonify({
            "success": False,
            "error": t('api.zepApiKeyMissing')
        }), 500
    
    entity_types_str = request.args.get('entity_types', '')
    entity_types = [t.strip() for t in entity_types_str.split(',') if t.strip()] if entity_types_str else None
    enrich = request.args.get('enrich', 'true').lower() == 'true'
    
    logger.info(f"获取图谱实体: graph_id={graph_id}, entity_types={entity_types}, enrich={enrich}")
    
    reader = ZepEntityReader()
    result = reader.filter_defined_entities(
        graph_id=graph_id,
        defined_entity_types=entity_types,
        enrich_with_edges=enrich
    )
    
    return jsonify({
        "success": True,
        "data": result.to_dict()
    })


@simulation_bp.route('/entities/<graph_id>/<entity_uuid>', methods=['GET'])
def get_entity_detail(graph_id: str, entity_uuid: str):
    """获取单个实体的详细信息"""
    if not Config.ZEP_API_KEY:
        return jsonify({
            "success": False,
            "error": t('api.zepApiKeyMissing')
        }), 500
    
    reader = ZepEntityReader()
    entity = reader.get_entity_with_context(graph_id, entity_uuid)
    
    if not entity:
        return jsonify({
            "success": False,
            "error": t('api.entityNotFound', id=entity_uuid)
        }), 404
    
    return jsonify({
        "success": True,
        "data": entity.to_dict()
    })


@simulation_bp.route('/entities/<graph_id>/by-type/<entity_type>', methods=['GET'])
def get_entities_by_type(graph_id: str, entity_type: str):
    """获取指定类型的所有实体"""
    if not Config.ZEP_API_KEY:
        return jsonify({
            "success": False,
            "error": t('api.zepApiKeyMissing')
        }), 500
    
    enrich = request.args.get('enrich', 'true').lower() == 'true'
    
    reader = ZepEntityReader()
    entities = reader.get_entities_by_type(
        graph_id=graph_id,
        entity_type=entity_type,
        enrich_with_edges=enrich
    )
    
    return jsonify({
        "success": True,
        "data": {
            "entity_type": entity_type,
            "count": len(entities),
            "entities": [e.to_dict() for e in entities]
        }
    })


# ============== 模拟管理接口 ==============

@simulation_bp.route('/create', methods=['POST'])
def create_simulation():
    """
    新建一场推演

    请求（JSON）：
        {
            "project_id": "proj_xxxx",      // 必填，图谱要已经建好
            "graph_id": "mirofish_xxxx",    // 可选，用来确认页面上的图谱还是当前这一份
            "enable_twitter": true,          // 可选，默认true
            "enable_reddit": true            // 可选，默认true
        }

    返回推演状态。同一个项目正在准备一场平台相同的推演时，直接返回那一场。
    """
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    project_id = data.get('project_id')
    if not project_id:
        return _refuse(t('api.requireProjectId'))
    twitter, reddit = data.get('enable_twitter', True), data.get('enable_reddit', True)
    if not isinstance(twitter, bool) or not isinstance(reddit, bool) or not (twitter or reddit):
        return _refuse("请至少选择一个平台。")
    # 图谱建好后自动准备时也在这把锁里建推演，不会各建一场
    with ProjectManager.lock(project_id):
        project = ProjectManager.get_project(project_id)
        if not project:
            return _refuse(t('api.projectNotFound', id=project_id), 404)
        if not project.graph_id or project.status != ProjectStatus.GRAPH_COMPLETED:
            return _refuse(t('api.graphNotBuilt'))
        if data.get('graph_id') not in (None, project.graph_id):
            return _refuse("项目的图谱刚刚变了，请刷新后再试。", 409)
        manager = SimulationManager()
        active = active_preparation(project_id=project_id)
        state = manager.get_simulation(active["metadata"]["simulation_id"]) if active else None
        if state is None or (state.enable_twitter, state.enable_reddit) != (twitter, reddit):
            state = manager.create_simulation(project_id=project_id, graph_id=project.graph_id,
                                              enable_twitter=twitter, enable_reddit=reddit)
    return jsonify({"success": True, "data": state.to_dict()})


@simulation_bp.route('/prepare', methods=['POST'])
def prepare_simulation():
    """
    准备推演环境：给图谱里的每个实体写人设，再生成时间和事件配置

    在后台进行，接口马上返回 task_id，用 POST /api/simulation/prepare/status 查询进度。
    已经准备好的直接返回。上次没做完的接着做，已经写好的角色不会重写。

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",                   // 必填
            "entity_types": ["Student", "PublicFigure"],  // 可选，只用这些类型的实体
            "use_llm_for_profiles": true,                 // 可选，是否用模型写人设
            "parallel_profile_count": 5,                  // 可选，同时写几个，1 到 20
            "force_regenerate": false                     // 可选，已经准备好的也从头再来
        }

    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "task_id": "task_xxxx",           // 有任务时返回
                "status": "preparing|ready",
                "message": "准备任务已启动|已有完成的准备工作",
                "already_prepared": true|false,
                "reused": true|false              // 返回的是不是已经在进行的任务
            }
        }
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _refuse("请提交有效的准备参数。")
    simulation_id = data.get('simulation_id')
    if not isinstance(simulation_id, str) or not simulation_id:
        return _refuse(t('api.requireSimulationId'))
    force, use_llm = data.get('force_regenerate', False), data.get('use_llm_for_profiles', True)
    for name, value in (("force_regenerate", force), ("use_llm_for_profiles", use_llm)):
        if not isinstance(value, bool):
            return _refuse(f"{name} 必须是布尔值。")
    parallel, entity_types = data.get('parallel_profile_count', 5), data.get('entity_types')
    if type(parallel) is not int or not 1 <= parallel <= 20:
        return _refuse("parallel_profile_count 必须是 1 到 20 的整数。")
    if entity_types is not None and not (
            isinstance(entity_types, list) and all(isinstance(name, str) for name in entity_types)):
        return _refuse("entity_types 必须是类型名称的列表。")
    return jsonify({"success": True, "data": start_preparation(
        simulation_id, force=force, entity_types=entity_types, use_llm=use_llm, parallel=parallel)})


@simulation_bp.route('/prepare/status', methods=['POST'])
def get_prepare_status():
    """
    查询准备进度

    请求（JSON）：
        {
            "task_id": "task_xxxx",          // 可选，prepare 返回的 task_id
            "simulation_id": "sim_xxxx"      // 可选；页面刷新后没有 task_id 时，用它找回任务
        }

    返回：
        {
            "success": true,
            "data": {
                "task_id": "task_xxxx",
                "status": "pending|processing|completed|failed|ready|not_started",
                "progress": 45,
                "message": "...",
                "already_prepared": true|false,  // 是否已经准备好
                "prepare_info": {...}            // 已经准备好时的详细信息
            }
        }
    """
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    task_id, simulation_id = data.get('task_id'), data.get('simulation_id')
    if not task_id and not simulation_id:
        return _refuse(t('api.requireTaskOrSimId'))

    def answer(**fields):
        return jsonify({"success": True, "data": {"already_prepared": False, **fields}})

    tasks = TaskManager()
    task = tasks.get_task(task_id) if task_id else None
    if simulation_id:
        # A forced preparation keeps the old files until it is done. They prove nothing while it is running.
        active = active_preparation(simulation_id=simulation_id)
        prepared, info = (False, {}) if active else check_prepared(simulation_id)
        if prepared:
            return answer(simulation_id=simulation_id, task_id=task_id, status="ready", progress=100,
                          message=t('api.alreadyPrepared'), already_prepared=True, prepare_info=info)
        if not task_id:
            # The page was reloaded and only knows its simulation: the latest task is the one it means.
            latest = active or next((saved for saved in tasks.list_tasks(task_type="simulation_prepare")
                                     if saved.get("metadata", {}).get("simulation_id") == simulation_id), None)
            if latest:
                return answer(**latest)
            state = SimulationManager().get_simulation(simulation_id)
            if state and state.status in (SimulationStatus.FAILED, SimulationStatus.PREPARING):
                return answer(simulation_id=simulation_id, status="failed", progress=0,
                              error=state.error or "准备任务已中断，已有资料已保留，请手动重试。")
            return answer(simulation_id=simulation_id, status="not_started", progress=0,
                          message=t('api.notStartedPrepare'))
    if task is None:
        return _refuse(t('api.taskNotFound', id=task_id), 404)
    return answer(**task.to_dict())


@simulation_bp.route('/<simulation_id>', methods=['GET'])
def get_simulation(simulation_id: str):
    """获取模拟状态"""
    manager = SimulationManager()
    state = manager.get_simulation(simulation_id)
    
    if not state:
        return jsonify({
            "success": False,
            "error": t('api.simulationNotFound', id=simulation_id)
        }), 404
    
    result = state.to_dict()
    
    # 如果模拟已准备好，附加运行说明
    if state.status == SimulationStatus.READY:
        result["run_instructions"] = manager.get_run_instructions(simulation_id)
    
    return jsonify({
        "success": True,
        "data": result
    })


@simulation_bp.route('/list', methods=['GET'])
def list_simulations():
    """
    列出所有模拟
    
    Query参数：
        project_id: 按项目ID过滤（可选）
    """
    project_id = request.args.get('project_id')
    
    manager = SimulationManager()
    simulations = manager.list_simulations(project_id=project_id)
    
    return jsonify({
        "success": True,
        "data": [s.to_dict() for s in simulations],
        "count": len(simulations)
    })


def _get_report_id_for_simulation(simulation_id: str) -> str | None:
    report = ReportManager.get_report_by_simulation(simulation_id)
    return report.report_id if report else None


@simulation_bp.route('/history', methods=['GET'])
def get_simulation_history():
    """
    获取历史模拟列表（带项目详情）
    
    用于首页历史项目展示，返回包含项目名称、描述等丰富信息的模拟列表
    
    Query参数：
        limit: 返回数量限制（默认20）
    
    返回：
        {
            "success": true,
            "data": [
                {
                    "simulation_id": "sim_xxxx",
                    "project_id": "proj_xxxx",
                    "project_name": "武大舆情分析",
                    "simulation_requirement": "如果武汉大学发布...",
                    "status": "completed",
                    "entities_count": 68,
                    "profiles_count": 68,
                    "entity_types": ["Student", "Professor", ...],
                    "created_at": "2024-12-10",
                    "updated_at": "2024-12-10",
                    "total_rounds": 120,
                    "current_round": 120,
                    "report_id": "report_xxxx",
                    "version": "v1.0.2"
                },
                ...
            ],
            "count": 7
        }
    """
    limit = request.args.get('limit', 20, type=int)
    
    manager = SimulationManager()
    simulations = manager.list_simulations()[:limit]
    
    # 增强模拟数据，只从 Simulation 文件读取
    enriched_simulations = []
    for sim in simulations:
        sim_dict = sim.to_dict()
        
        # 获取模拟配置信息（从 simulation_config.json 读取 simulation_requirement）
        config = manager.get_simulation_config(sim.simulation_id)
        if config:
            sim_dict["simulation_requirement"] = config.get("simulation_requirement", "")
            time_config = config.get("time_config", {})
            sim_dict["total_simulation_hours"] = time_config.get("total_simulation_hours", 0)
            # 推荐轮数（后备值）
            recommended_rounds = int(
                time_config.get("total_simulation_hours", 0) * 60 / 
                max(time_config.get("minutes_per_round", 60), 1)
            )
        else:
            sim_dict["simulation_requirement"] = ""
            sim_dict["total_simulation_hours"] = 0
            recommended_rounds = 0
        
        # 获取运行状态（从 run_state.json 读取用户设置的实际轮数）
        run_state = SimulationRunner.get_run_state(sim.simulation_id)
        if run_state:
            sim_dict["current_round"] = run_state.current_round
            sim_dict["runner_status"] = run_state.runner_status.value
            # 使用用户设置的 total_rounds，若无则使用推荐轮数
            sim_dict["total_rounds"] = run_state.total_rounds if run_state.total_rounds > 0 else recommended_rounds
        else:
            sim_dict["current_round"] = 0
            sim_dict["runner_status"] = "idle"
            sim_dict["total_rounds"] = recommended_rounds
        
        # 获取关联项目的文件列表（最多3个）
        project = ProjectManager.get_project(sim.project_id)
        if project and hasattr(project, 'files') and project.files:
            sim_dict["files"] = [
                {"filename": f.get("filename", "未知文件")} 
                for f in project.files[:3]
            ]
        else:
            sim_dict["files"] = []
        
        # 获取关联的 report_id（查找该 simulation 最新的 report）
        sim_dict["report_id"] = _get_report_id_for_simulation(sim.simulation_id)
        
        # 添加版本号
        sim_dict["version"] = "v1.0.2"
        
        # 格式化日期
        try:
            created_date = sim_dict.get("created_at", "")[:10]
            sim_dict["created_date"] = created_date
        except:
            sim_dict["created_date"] = ""
        
        enriched_simulations.append(sim_dict)
    
    return jsonify({
        "success": True,
        "data": enriched_simulations,
        "count": len(enriched_simulations)
    })


@simulation_bp.route('/<simulation_id>/profiles', methods=['GET'])
def get_simulation_profiles(simulation_id: str):
    """
    获取模拟的Agent Profile
    
    Query参数：
        platform: 平台类型（reddit/twitter，默认reddit）
    """
    try:
        platform = request.args.get('platform') or _get_default_platform(simulation_id)

        manager = SimulationManager()
        profiles = manager.get_profiles(simulation_id, platform=platform)
        
        return jsonify({
            "success": True,
            "data": {
                "platform": platform,
                "count": len(profiles),
                "profiles": profiles
            }
        })
    except ValueError as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 404


@simulation_bp.route('/<simulation_id>/profiles/realtime', methods=['GET'])
def get_simulation_profiles_realtime(simulation_id: str):
    """
    实时获取模拟的Agent Profile（用于在生成过程中实时查看进度）
    
    与 /profiles 接口的区别：
    - 直接读取文件，不经过 SimulationManager
    - 适用于生成过程中的实时查看
    - 返回额外的元数据（如文件修改时间、是否正在生成等）
    
    Query参数：
        platform: 平台类型（reddit/twitter，默认reddit）
    
    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "platform": "reddit",
                "count": 15,
                "total_expected": 93,  // 预期总数（如果有）
                "is_generating": true,  // 是否正在生成
                "file_exists": true,
                "file_modified_at": "2025-12-04T18:20:00",
                "profiles": [...]
            }
        }
    """
    import json
    import csv
    from datetime import datetime
    
    platform = request.args.get('platform') or _get_default_platform(simulation_id)

    # 获取模拟目录
    sim_dir = os.path.join(Config.OASIS_SIMULATION_DATA_DIR, simulation_id)
    
    if not os.path.exists(sim_dir):
        return jsonify({
            "success": False,
            "error": t('api.simulationNotFound', id=simulation_id)
        }), 404
    
    # 确定文件路径
    if platform == "reddit":
        profiles_file = os.path.join(sim_dir, "reddit_profiles.json")
    else:
        profiles_file = os.path.join(sim_dir, "twitter_profiles.csv")
    
    # 检查文件是否存在
    file_exists = os.path.exists(profiles_file)
    profiles = []
    file_modified_at = None
    
    if file_exists:
        # 获取文件修改时间
        file_stat = os.stat(profiles_file)
        file_modified_at = datetime.fromtimestamp(file_stat.st_mtime).isoformat()
        
        try:
            if platform == "reddit":
                with open(profiles_file, 'r', encoding='utf-8') as f:
                    profiles = json.load(f)
            else:
                with open(profiles_file, 'r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    profiles = list(reader)
        except (json.JSONDecodeError, Exception) as e:
            logger.warning(f"读取 profiles 文件失败（可能正在写入中）: {e}")
            profiles = []
    
    # 检查是否正在生成（通过 state.json 判断）
    is_generating = False
    total_expected = None
    status = None
    error = None
    
    state_file = os.path.join(sim_dir, "state.json")
    if os.path.exists(state_file):
        try:
            with open(state_file, 'r', encoding='utf-8') as f:
                state_data = json.load(f)
                status = state_data.get("status", "")
                is_generating = status == "preparing"
                total_expected = state_data.get("entities_count")
                error = state_data.get("error")
        except Exception:
            pass
    
    return jsonify({
        "success": True,
        "data": {
            "simulation_id": simulation_id,
            "platform": platform,
            "count": len(profiles),
            "total_expected": total_expected,
            "is_generating": is_generating,
            "status": status,
            "error": error,
            "file_exists": file_exists,
            "file_modified_at": file_modified_at,
            "profiles": profiles
        }
    })


@simulation_bp.route('/<simulation_id>/config/realtime', methods=['GET'])
def get_simulation_config_realtime(simulation_id: str):
    """
    实时获取模拟配置（用于在生成过程中实时查看进度）
    
    与 /config 接口的区别：
    - 直接读取文件，不经过 SimulationManager
    - 适用于生成过程中的实时查看
    - 返回额外的元数据（如文件修改时间、是否正在生成等）
    - 即使配置还没生成完也能返回部分信息
    
    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "file_exists": true,
                "file_modified_at": "2025-12-04T18:20:00",
                "is_generating": true,  // 是否正在生成
                "generation_stage": "generating_config",  // 当前生成阶段
                "config": {...}  // 配置内容（如果存在）
            }
        }
    """
    import json
    from datetime import datetime
    
    # 获取模拟目录
    sim_dir = os.path.join(Config.OASIS_SIMULATION_DATA_DIR, simulation_id)
    
    if not os.path.exists(sim_dir):
        return jsonify({
            "success": False,
            "error": t('api.simulationNotFound', id=simulation_id)
        }), 404
    
    # 配置文件路径
    config_file = os.path.join(sim_dir, "simulation_config.json")
    
    # 检查文件是否存在
    file_exists = os.path.exists(config_file)
    config = None
    file_modified_at = None
    
    if file_exists:
        # 获取文件修改时间
        file_stat = os.stat(config_file)
        file_modified_at = datetime.fromtimestamp(file_stat.st_mtime).isoformat()
        
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)
        except (json.JSONDecodeError, Exception) as e:
            logger.warning(f"读取 config 文件失败（可能正在写入中）: {e}")
            config = None
    
    # 检查是否正在生成（通过 state.json 判断）
    is_generating = False
    generation_stage = None
    status = None
    error = None
    profiles_generated = False
    config_generated = False
    
    state_file = os.path.join(sim_dir, "state.json")
    if os.path.exists(state_file):
        try:
            with open(state_file, 'r', encoding='utf-8') as f:
                state_data = json.load(f)
                status = state_data.get("status", "")
                error = state_data.get("error")
                is_generating = status == "preparing"
                profiles_generated = state_data.get("profiles_generated", False)
                config_generated = state_data.get("config_generated", False)
                
                # 判断当前阶段
                if is_generating:
                    if profiles_generated:
                        generation_stage = "generating_config"
                    else:
                        generation_stage = "generating_profiles"
                elif status == "ready":
                    generation_stage = "completed"
                elif status == "failed":
                    generation_stage = "failed"
        except Exception:
            pass
    
    # 构建返回数据
    response_data = {
        "simulation_id": simulation_id,
        "file_exists": file_exists,
        "file_modified_at": file_modified_at,
        "is_generating": is_generating,
        "status": status,
        "error": error,
        "generation_stage": generation_stage,
        "profiles_generated": profiles_generated,
        "config_generated": config_generated,
        "config": config
    }
    
    # 如果配置存在，提取一些关键统计信息
    if config:
        response_data["summary"] = {
            "total_agents": len(config.get("agent_configs", [])),
            "simulation_hours": config.get("time_config", {}).get("total_simulation_hours"),
            "initial_posts_count": len(config.get("event_config", {}).get("initial_posts", [])),
            "hot_topics_count": len(config.get("event_config", {}).get("hot_topics", [])),
            "generated_at": config.get("generated_at"),
            "llm_model": config.get("llm_model")
        }
    
    return jsonify({
        "success": True,
        "data": response_data
    })


@simulation_bp.route('/<simulation_id>/config', methods=['GET'])
def get_simulation_config(simulation_id: str):
    """
    获取模拟配置（LLM智能生成的完整配置）
    
    返回包含：
        - time_config: 时间配置（模拟时长、轮次、高峰/低谷时段）
        - agent_configs: 每个Agent的活动配置（活跃度、活跃时段、立场、情绪倾向）
        - event_config: 事件配置（初始帖子、热点话题）
        - generation_reasoning: LLM的配置推理说明
    """
    manager = SimulationManager()
    config = manager.get_simulation_config(simulation_id)
    
    if not config:
        return jsonify({
            "success": False,
            "error": t('api.configNotFound')
        }), 404
    
    return jsonify({
        "success": True,
        "data": config
    })


@simulation_bp.route('/<simulation_id>/config/download', methods=['GET'])
def download_simulation_config(simulation_id: str):
    """下载模拟配置文件"""
    manager = SimulationManager()
    sim_dir = manager._get_simulation_dir(simulation_id)
    config_path = os.path.join(sim_dir, "simulation_config.json")
    
    if not os.path.exists(config_path):
        return jsonify({
            "success": False,
            "error": t('api.configFileNotFound')
        }), 404
    
    return send_file(
        config_path,
        as_attachment=True,
        download_name="simulation_config.json"
    )


@simulation_bp.route('/script/<script_name>/download', methods=['GET'])
def download_simulation_script(script_name: str):
    """
    下载 backend/scripts/ 里的脚本。入口是 run_parallel_simulation.py，它需要同一目录下的其他文件
    """
    # 脚本位于 backend/scripts/ 目录
    scripts_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../scripts'))
    
    # 验证脚本名称
    allowed_scripts = sorted(name for name in os.listdir(scripts_dir) if name.endswith('.py'))
    
    if script_name not in allowed_scripts:
        return jsonify({
            "success": False,
            "error": t('api.unknownScript', name=script_name, allowed=allowed_scripts)
        }), 400
    
    script_path = os.path.join(scripts_dir, script_name)
    
    if not os.path.exists(script_path):
        return jsonify({
            "success": False,
            "error": t('api.scriptFileNotFound', name=script_name)
        }), 404
    
    return send_file(
        script_path,
        as_attachment=True,
        download_name=script_name
    )


# ============== Profile生成接口（独立使用） ==============

@simulation_bp.route('/generate-profiles', methods=['POST'])
def generate_profiles():
    """
    直接从图谱生成OASIS Agent Profile（不创建模拟）
    
    请求（JSON）：
        {
            "graph_id": "mirofish_xxxx",     // 必填
            "entity_types": ["Student"],      // 可选
            "use_llm": true,                  // 可选
            "platform": "reddit"              // 可选
        }
    """
    data = request.get_json() or {}
    
    graph_id = data.get('graph_id')
    if not graph_id:
        return jsonify({
            "success": False,
            "error": t('api.requireGraphId')
        }), 400
    
    entity_types = data.get('entity_types')
    use_llm = data.get('use_llm', True)
    platform = data.get('platform', 'reddit')
    
    reader = ZepEntityReader()
    filtered = reader.filter_defined_entities(
        graph_id=graph_id,
        defined_entity_types=entity_types,
        enrich_with_edges=True
    )
    
    if filtered.filtered_count == 0:
        return jsonify({
            "success": False,
            "error": t('api.noMatchingEntities')
        }), 400
    
    generator = OasisProfileGenerator()
    profiles = generator.generate_profiles_from_entities(
        entities=filtered.entities,
        use_llm=use_llm
    )
    
    if platform == "reddit":
        profiles_data = [p.to_reddit_format() for p in profiles]
    elif platform == "twitter":
        profiles_data = [p.to_twitter_format() for p in profiles]
    else:
        profiles_data = [p.to_dict() for p in profiles]
    
    return jsonify({
        "success": True,
        "data": {
            "platform": platform,
            "entity_types": list(filtered.entity_types),
            "count": len(profiles_data),
            "profiles": profiles_data
        }
    })


# ============== 模拟运行控制接口 ==============

def _run_platform(state: SimulationState, platform: str) -> str:
    """要跑的平台。只为一个平台准备过的推演，「两个都跑」就是跑那一个"""
    if platform not in ('parallel', *PROFILE_FILES):
        raise ValueError(t('api.invalidPlatform', platform=platform))
    if platform == 'parallel' and not (state.enable_twitter and state.enable_reddit):
        return state.get_default_platform()
    return platform


def _positive_int(value, message: str):
    """None 表示没有给。不是正整数就抛出 message。"""
    if value is None:
        return None
    if isinstance(value, bool) or not str(value).isdecimal() or int(value) <= 0:
        raise ValueError(message)
    return int(value)


@simulation_bp.route('/<simulation_id>/estimate', methods=['GET'])
def estimate_simulation(simulation_id: str):
    """
    推演大约要调用多少次模型（不含准备环境、写报告和出错重试）

    Query参数：
        platform: parallel（默认）/ twitter / reddit
        max_rounds: 最多推演多少轮，可省略
    """
    try:
        manager = SimulationManager()
        state = manager.get_simulation(simulation_id)
        if not state:
            return _refuse(t('api.simulationNotFound', id=simulation_id), 404)
        platform = _run_platform(state, request.args.get('platform') or 'parallel')
        max_rounds = _positive_int(request.args.get('max_rounds') or None, t('api.maxRoundsPositive'))
        config = manager.get_simulation_config(simulation_id)
        if not config or not config.get("agent_configs"):
            return _refuse("推演环境还没准备好，暂时估算不了。")
        estimate = activity_schedule.estimate_calls(config, 2 if platform == 'parallel' else 1, max_rounds)
        return jsonify({"success": True, "data": {
            **estimate, "agents": len(config["agent_configs"]), "platform": platform}})
    except ValueError as e:
        return _refuse(str(e))


@simulation_bp.route('/start', methods=['POST'])
def start_simulation():
    """
    开始推演，或者重新推演

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",          // 必填
            "platform": "parallel",                // 可选：parallel（默认，两个平台都跑）/ twitter / reddit
            "max_rounds": 24,                      // 可选：最多推演多少轮
            "max_requests": 500,                   // 可选：最多调用多少次模型，到了就正常结束
            "enable_graph_memory_update": true,    // 可选：把角色的行为写进图谱
            "auto_report": true,                   // 可选：正常跑完后自动开始写报告
            "force": true                          // 可选：已经推演过，重新来一次
        }

    重新推演沿用原来的人设和参数。上一次的记录移到存档目录，旧报告标为过期，
    上一次写进图谱的行为会先删掉。正在进行的推演要先停止。

    返回推演状态，另外带 archived（上一次的记录有没有存档）和 stale_reports（标为过期的报告数）。
    """
    try:
        data = request.get_json() or {}
        simulation_id = data.get('simulation_id')
        if not simulation_id:
            return _refuse(t('api.requireSimulationId'))
        for name in ('enable_graph_memory_update', 'auto_report', 'force'):
            if not isinstance(data.get(name, False), bool):
                return _refuse(f"{name} 必须是布尔值。")
        use_graph = data.get('enable_graph_memory_update', False)
        max_rounds = _positive_int(data.get('max_rounds'), t('api.maxRoundsPositive'))
        max_requests = _positive_int(data.get('max_requests'), "模型调用次数上限必须是正整数。")

        manager = SimulationManager()
        state = manager.get_simulation(simulation_id)
        if not state:
            return _refuse(t('api.simulationNotFound', id=simulation_id), 404)
        platform = _run_platform(state, data.get('platform', 'parallel'))
        prepared, _ = check_prepared(simulation_id, platform)
        if not prepared:
            return _refuse(t('api.simNotReady', status=state.status.value))

        # 图谱编号以项目为准：旧推演里记着的可能是已经删掉的图谱
        project = ProjectManager.get_project(state.project_id)
        graph_id = project.graph_id if project else None
        if use_graph and not graph_id:
            return _refuse(t('api.graphIdRequiredForMemory'))

        # 删除图谱、写报告也要拿这把锁。从检查到占用图谱都在锁内，中间不会有别人插进来
        with graph_lifecycle_lock(graph_id) if graph_id else nullcontext():
            if use_graph:
                state = manager.get_simulation(simulation_id)
                project = ProjectManager.get_project(state.project_id) if state else None
                if project is None or project.graph_id != graph_id:
                    return _refuse("项目的图谱刚刚变了，请刷新后再试。", 409)
                if state.graph_id and state.graph_id != graph_id:
                    return _refuse("图谱在准备环境之后重建过，请重新准备环境再推演。", 409)
                readers = get_graph_readers(graph_id)
                if readers:
                    return _refuse("正在写报告，等报告写完再推演。", 409, active_reports=readers)

            previous = SimulationRunner.get_run_state(simulation_id)
            if previous and previous.runner_status in ACTIVE_STATUSES:
                return _refuse("推演正在进行，请先停止或等它结束。", 409)
            # 失败的没有留下可用的记录，可以直接重来
            if (previous and previous.runner_status in (RunnerStatus.COMPLETED, RunnerStatus.STOPPED)
                    and not data.get('force')):
                return _refuse("这场推演已经跑过。重新推演会把现有记录移到存档，请选择「重新推演」。",
                               already_run=True)
            if active_report_task(simulation_id):
                return _refuse("正在写报告，等报告写完再推演。", 409)
            if active_preparation(simulation_id=simulation_id):
                return _refuse("正在准备环境，等准备好再推演。", 409)

            if previous:
                # 采访环境可能还开着，关掉它才能移动文件
                SimulationRunner.stop_simulation(simulation_id)
            archive = SimulationRunner.archive_run(simulation_id)
            stale_reports = ReportManager.mark_stale(simulation_id) if archive else 0
            run_state = SimulationRunner.start_simulation(
                simulation_id=simulation_id,
                platform=platform,
                max_rounds=max_rounds,
                enable_graph_memory_update=use_graph,
                graph_id=graph_id if use_graph else None,
                max_requests=max_requests,
                auto_report=data.get('auto_report', False),
                graph_options={"clean_up": True, "replaces": GraphWrites.load(archive)} if archive else None,
            )

        return jsonify({"success": True, "data": {
            **run_state.to_dict(),
            "graph_memory_update_enabled": use_graph,
            "force_restarted": bool(archive),
            "archived": bool(archive),
            "stale_reports": stale_reports,
        }})
    except ValueError as e:
        return _refuse(str(e))


@simulation_bp.route('/stop', methods=['POST'])
def stop_simulation():
    """
    停止推演。已经结束的推演只关掉它的采访环境，结果不变

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx"  // 必填，模拟ID
        }

    图谱还在收尾时返回 202 和 pending: true，照常查状态即可。
    再调用一次表示不等图谱了，没写进去的行为以后可以补写。
    """
    try:
        simulation_id = (request.get_json() or {}).get('simulation_id')
        if not simulation_id:
            return _refuse(t('api.requireSimulationId'))
        run_state = SimulationRunner.stop_simulation(simulation_id)
        return jsonify({"success": True, "data": run_state.to_dict()})
    except SimulationStopPending as e:
        return _refuse(str(e), 202, pending=True)
    except ValueError as e:
        return _refuse(str(e))


@simulation_bp.route('/<simulation_id>/graph/retry', methods=['POST'])
def retry_simulation_graph(simulation_id: str):
    """
    补写没能进图谱的行为（graph_missing_count 大于 0 时可用）

    立即返回。补写期间 runner_status 是 stopping，写完回到原来的状态。
    """
    try:
        state = SimulationManager().get_simulation(simulation_id)
        if not state:
            return _refuse(t('api.simulationNotFound', id=simulation_id), 404)
        project = ProjectManager.get_project(state.project_id)
        if project is None or not project.graph_id:
            return _refuse(t('api.graphIdRequiredForMemory'))
        with graph_lifecycle_lock(project.graph_id):
            readers = get_graph_readers(project.graph_id)
            if readers:
                return _refuse("正在写报告，等报告写完再补写图谱。", 409, active_reports=readers)
            run_state = SimulationRunner.retry_graph(simulation_id, project.graph_id)
        return jsonify({"success": True, "data": run_state.to_dict()})
    except ValueError as e:
        return _refuse(str(e))


# ============== 实时状态监控接口 ==============

@simulation_bp.route('/<simulation_id>/run-status', methods=['GET'])
def get_run_status(simulation_id: str):
    """
    获取模拟运行实时状态（用于前端轮询）
    
    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "runner_status": "running",
                "current_round": 5,
                "total_rounds": 144,
                "progress_percent": 3.5,
                "simulated_hours": 2,
                "total_simulation_hours": 72,
                "twitter_running": true,
                "reddit_running": true,
                "twitter_actions_count": 150,
                "reddit_actions_count": 200,
                "total_actions_count": 350,
                "started_at": "2025-12-01T10:00:00",
                "updated_at": "2025-12-01T10:30:00"
            }
        }
    """
    run_state = SimulationRunner.get_run_state(simulation_id)
    
    if not run_state:
        return jsonify({
            "success": True,
            "data": {
                "simulation_id": simulation_id,
                "runner_status": "idle",
                "current_round": 0,
                "total_rounds": 0,
                "progress_percent": 0,
                "twitter_actions_count": 0,
                "reddit_actions_count": 0,
                "total_actions_count": 0,
            }
        })
    
    return jsonify({
        "success": True,
        "data": run_state.to_dict()
    })


@simulation_bp.route('/<simulation_id>/run-status/detail', methods=['GET'])
def get_run_status_detail(simulation_id: str):
    """
    获取模拟运行详细状态（包含所有动作）
    
    用于前端展示实时动态
    
    Query参数：
        platform: 过滤平台（twitter/reddit，可选）
    
    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "runner_status": "running",
                "current_round": 5,
                ...
                "all_actions": [
                    {
                        "round_num": 5,
                        "timestamp": "2025-12-01T10:30:00",
                        "platform": "twitter",
                        "agent_id": 3,
                        "agent_name": "Agent Name",
                        "action_type": "CREATE_POST",
                        "action_args": {"content": "..."},
                        "result": null,
                        "success": true
                    },
                    ...
                ],
                "twitter_actions": [...],  # Twitter 平台的所有动作
                "reddit_actions": [...]    # Reddit 平台的所有动作
            }
        }
    """
    run_state = SimulationRunner.get_run_state(simulation_id)
    platform_filter = request.args.get('platform')
    
    if not run_state:
        return jsonify({
            "success": True,
            "data": {
                "simulation_id": simulation_id,
                "runner_status": "idle",
                "all_actions": [],
                "twitter_actions": [],
                "reddit_actions": []
            }
        })
    
    # 获取完整的动作列表
    all_actions = SimulationRunner.get_all_actions(
        simulation_id=simulation_id,
        platform=platform_filter
    )
    
    # 分平台获取动作
    twitter_actions = SimulationRunner.get_all_actions(
        simulation_id=simulation_id,
        platform="twitter"
    ) if not platform_filter or platform_filter == "twitter" else []
    
    reddit_actions = SimulationRunner.get_all_actions(
        simulation_id=simulation_id,
        platform="reddit"
    ) if not platform_filter or platform_filter == "reddit" else []
    
    # 获取当前轮次的动作（recent_actions 只展示最新一轮）
    current_round = run_state.current_round
    recent_actions = SimulationRunner.get_all_actions(
        simulation_id=simulation_id,
        platform=platform_filter,
        round_num=current_round
    ) if current_round > 0 else []
    
    # 获取基础状态信息
    result = run_state.to_dict()
    result["all_actions"] = [a.to_dict() for a in all_actions]
    result["twitter_actions"] = [a.to_dict() for a in twitter_actions]
    result["reddit_actions"] = [a.to_dict() for a in reddit_actions]
    result["rounds_count"] = len(run_state.rounds)
    # recent_actions 只展示当前最新一轮两个平台的内容
    result["recent_actions"] = [a.to_dict() for a in recent_actions]
    
    return jsonify({
        "success": True,
        "data": result
    })


@simulation_bp.route('/<simulation_id>/actions', methods=['GET'])
def get_simulation_actions(simulation_id: str):
    """
    获取模拟中的Agent动作历史
    
    Query参数：
        limit: 返回数量（默认100）
        offset: 偏移量（默认0）
        platform: 过滤平台（twitter/reddit）
        agent_id: 过滤Agent ID
        round_num: 过滤轮次
    
    返回：
        {
            "success": true,
            "data": {
                "count": 100,
                "actions": [...]
            }
        }
    """
    limit = request.args.get('limit', 100, type=int)
    offset = request.args.get('offset', 0, type=int)
    platform = request.args.get('platform')
    agent_id = request.args.get('agent_id', type=int)
    round_num = request.args.get('round_num', type=int)
    
    actions = SimulationRunner.get_actions(
        simulation_id=simulation_id,
        limit=limit,
        offset=offset,
        platform=platform,
        agent_id=agent_id,
        round_num=round_num
    )
    
    return jsonify({
        "success": True,
        "data": {
            "count": len(actions),
            "actions": [a.to_dict() for a in actions]
        }
    })


@simulation_bp.route('/<simulation_id>/timeline', methods=['GET'])
def get_simulation_timeline(simulation_id: str):
    """
    获取模拟时间线（按轮次汇总）
    
    用于前端展示进度条和时间线视图
    
    Query参数：
        start_round: 起始轮次（默认0）
        end_round: 结束轮次（默认全部）
    
    返回每轮的汇总信息
    """
    start_round = request.args.get('start_round', 0, type=int)
    end_round = request.args.get('end_round', type=int)
    
    timeline = SimulationRunner.get_timeline(
        simulation_id=simulation_id,
        start_round=start_round,
        end_round=end_round
    )
    
    return jsonify({
        "success": True,
        "data": {
            "rounds_count": len(timeline),
            "timeline": timeline
        }
    })


@simulation_bp.route('/<simulation_id>/agent-stats', methods=['GET'])
def get_agent_stats(simulation_id: str):
    """
    获取每个Agent的统计信息
    
    用于前端展示Agent活跃度排行、动作分布等
    """
    stats = SimulationRunner.get_agent_stats(simulation_id)
    
    return jsonify({
        "success": True,
        "data": {
            "agents_count": len(stats),
            "stats": stats
        }
    })


# ============== 数据库查询接口 ==============

@simulation_bp.route('/<simulation_id>/posts', methods=['GET'])
def get_simulation_posts(simulation_id: str):
    """
    获取模拟中的帖子
    
    Query参数：
        platform: 平台类型（twitter/reddit）
        limit: 返回数量（默认50）
        offset: 偏移量
    
    返回帖子列表（从SQLite数据库读取）
    """
    platform = request.args.get('platform') or _get_default_platform(simulation_id)
    limit = request.args.get('limit', 50, type=int)
    offset = request.args.get('offset', 0, type=int)

    sim_dir = os.path.join(Config.OASIS_SIMULATION_DATA_DIR, simulation_id)

    db_file = f"{platform}_simulation.db"
    db_path = os.path.join(sim_dir, db_file)
    
    if not os.path.exists(db_path):
        return jsonify({
            "success": True,
            "data": {
                "platform": platform,
                "count": 0,
                "posts": [],
                "message": t('api.dbNotExist')
            }
        })
    
    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    try:
        cursor.execute("""
            SELECT * FROM post 
            ORDER BY created_at DESC 
            LIMIT ? OFFSET ?
        """, (limit, offset))
        
        posts = [dict(row) for row in cursor.fetchall()]
        
        cursor.execute("SELECT COUNT(*) FROM post")
        total = cursor.fetchone()[0]
        
    except sqlite3.OperationalError:
        posts = []
        total = 0
    
    conn.close()
    
    return jsonify({
        "success": True,
        "data": {
            "platform": platform,
            "total": total,
            "count": len(posts),
            "posts": posts
        }
    })


@simulation_bp.route('/<simulation_id>/comments', methods=['GET'])
def get_simulation_comments(simulation_id: str):
    """
    获取模拟中的评论

    Query参数：
        platform: 平台类型（twitter/reddit，根据模拟配置自动选择）
        post_id: 过滤帖子ID（可选）
        limit: 返回数量
        offset: 偏移量
    """
    platform = request.args.get('platform') or _get_default_platform(simulation_id)
    post_id = request.args.get('post_id')
    limit = request.args.get('limit', 50, type=int)
    offset = request.args.get('offset', 0, type=int)

    sim_dir = os.path.join(Config.OASIS_SIMULATION_DATA_DIR, simulation_id)
    
    db_path = os.path.join(sim_dir, f"{platform}_simulation.db")
    
    if not os.path.exists(db_path):
        return jsonify({
            "success": True,
            "data": {
                "count": 0,
                "comments": []
            }
        })
    
    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    try:
        if post_id:
            cursor.execute("""
                SELECT * FROM comment 
                WHERE post_id = ?
                ORDER BY created_at DESC 
                LIMIT ? OFFSET ?
            """, (post_id, limit, offset))
        else:
            cursor.execute("""
                SELECT * FROM comment 
                ORDER BY created_at DESC 
                LIMIT ? OFFSET ?
            """, (limit, offset))
        
        comments = [dict(row) for row in cursor.fetchall()]
        
    except sqlite3.OperationalError:
        comments = []
    
    conn.close()
    
    return jsonify({
        "success": True,
        "data": {
            "count": len(comments),
            "comments": comments
        }
    })


# ============== Interview 采访接口 ==============

def _interview_reply(result: dict):
    reply = {"success": result["success"], "data": result}
    if not result["success"]:
        reply["error"] = result["error"]  # where every other endpoint has it
    return jsonify(reply)


@simulation_bp.route('/interview', methods=['POST'])
def interview_agent():
    """
    采访单个Agent

    注意：此功能需要模拟环境处于运行状态（完成模拟循环后进入等待命令模式）

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",       // 必填，模拟ID
            "agent_id": 0,                     // 必填，Agent ID
            "prompt": "你对这件事有什么看法？",  // 必填，采访问题
            "platform": "twitter",             // 可选，指定平台（twitter/reddit）
                                               // 不指定时：双平台模拟同时采访两个平台
            "timeout": 60                      // 可选，超时时间（秒），默认60
        }

    返回（不指定platform，双平台模式）：
        {
            "success": true,
            "data": {
                "agent_id": 0,
                "prompt": "你对这件事有什么看法？",
                "result": {
                    "agent_id": 0,
                    "prompt": "...",
                    "platforms": {
                        "twitter": {"agent_id": 0, "response": "...", "platform": "twitter"},
                        "reddit": {"agent_id": 0, "response": "...", "platform": "reddit"}
                    }
                },
                "timestamp": "2025-12-08T10:00:01"
            }
        }

    返回（指定platform）：
        {
            "success": true,
            "data": {
                "agent_id": 0,
                "prompt": "你对这件事有什么看法？",
                "result": {
                    "agent_id": 0,
                    "response": "我认为...",
                    "platform": "twitter",
                    "timestamp": "2025-12-08T10:00:00"
                },
                "timestamp": "2025-12-08T10:00:01"
            }
        }
    """
    try:
        data = request.get_json() or {}
        
        simulation_id = data.get('simulation_id')
        agent_id = data.get('agent_id')
        prompt = data.get('prompt')
        platform = data.get('platform')  # 可选：twitter/reddit/None
        timeout = data.get('timeout', 60)
        
        if not simulation_id:
            return jsonify({
                "success": False,
                "error": t('api.requireSimulationId')
            }), 400
        
        if agent_id is None:
            return jsonify({
                "success": False,
                "error": t('api.requireAgentId')
            }), 400
        
        if not prompt:
            return jsonify({
                "success": False,
                "error": t('api.requirePrompt')
            }), 400
        
        # 验证platform参数
        if platform and platform not in ("twitter", "reddit"):
            return jsonify({
                "success": False,
                "error": t('api.invalidInterviewPlatform')
            }), 400
        
        # 检查环境状态
        if not SimulationRunner.check_env_alive(simulation_id):
            return jsonify({
                "success": False,
                "error": t('api.envNotRunning')
            }), 400
        
        # 优化prompt，添加前缀避免Agent调用工具
        optimized_prompt = optimize_interview_prompt(prompt)
        
        result = SimulationRunner.interview_agent(
            simulation_id=simulation_id,
            agent_id=agent_id,
            prompt=optimized_prompt,
            platform=platform,
            timeout=timeout
        )

        return _interview_reply(result)
    except ValueError as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 400
    except TimeoutError as e:
        return jsonify({
            "success": False,
            "error": t('api.interviewTimeout', error=str(e))
        }), 504


@simulation_bp.route('/interview/batch', methods=['POST'])
def interview_agents_batch():
    """
    批量采访多个Agent

    注意：此功能需要模拟环境处于运行状态

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",       // 必填，模拟ID
            "interviews": [                    // 必填，采访列表
                {
                    "agent_id": 0,
                    "prompt": "你对A有什么看法？",
                    "platform": "twitter"      // 可选，指定该Agent的采访平台
                },
                {
                    "agent_id": 1,
                    "prompt": "你对B有什么看法？"  // 不指定platform则使用默认值
                }
            ],
            "platform": "reddit",              // 可选，默认平台（被每项的platform覆盖）
                                               // 不指定时：双平台模拟每个Agent同时采访两个平台
            "timeout": 120                     // 可选，超时时间（秒），默认120
        }

    返回：
        {
            "success": true,
            "data": {
                "interviews_count": 2,
                "result": {
                    "interviews_count": 4,
                    "results": {
                        "twitter_0": {"agent_id": 0, "response": "...", "platform": "twitter"},
                        "reddit_0": {"agent_id": 0, "response": "...", "platform": "reddit"},
                        "twitter_1": {"agent_id": 1, "response": "...", "platform": "twitter"},
                        "reddit_1": {"agent_id": 1, "response": "...", "platform": "reddit"}
                    }
                },
                "timestamp": "2025-12-08T10:00:01"
            }
        }
    """
    try:
        data = request.get_json() or {}

        simulation_id = data.get('simulation_id')
        interviews = data.get('interviews')
        platform = data.get('platform')  # 可选：twitter/reddit/None
        timeout = data.get('timeout', 120)

        if not simulation_id:
            return jsonify({
                "success": False,
                "error": t('api.requireSimulationId')
            }), 400

        if not interviews or not isinstance(interviews, list):
            return jsonify({
                "success": False,
                "error": t('api.requireInterviews')
            }), 400

        # 验证platform参数
        if platform and platform not in ("twitter", "reddit"):
            return jsonify({
                "success": False,
                "error": t('api.invalidInterviewPlatform')
            }), 400

        # 验证每个采访项
        for i, interview in enumerate(interviews):
            if 'agent_id' not in interview:
                return jsonify({
                    "success": False,
                    "error": t('api.interviewListMissingAgentId', index=i+1)
                }), 400
            if 'prompt' not in interview:
                return jsonify({
                    "success": False,
                    "error": t('api.interviewListMissingPrompt', index=i+1)
                }), 400
            # 验证每项的platform（如果有）
            item_platform = interview.get('platform')
            if item_platform and item_platform not in ("twitter", "reddit"):
                return jsonify({
                    "success": False,
                    "error": t('api.interviewListInvalidPlatform', index=i+1)
                }), 400

        # 检查环境状态
        if not SimulationRunner.check_env_alive(simulation_id):
            return jsonify({
                "success": False,
                "error": t('api.envNotRunning')
            }), 400

        # 优化每个采访项的prompt，添加前缀避免Agent调用工具
        optimized_interviews = []
        for interview in interviews:
            optimized_interview = interview.copy()
            optimized_interview['prompt'] = optimize_interview_prompt(interview.get('prompt', ''))
            optimized_interviews.append(optimized_interview)

        result = SimulationRunner.interview_agents_batch(
            simulation_id=simulation_id,
            interviews=optimized_interviews,
            platform=platform,
            timeout=timeout
        )

        return _interview_reply(result)
    except ValueError as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 400
    except TimeoutError as e:
        return jsonify({
            "success": False,
            "error": t('api.batchInterviewTimeout', error=str(e))
        }), 504


@simulation_bp.route('/interview/all', methods=['POST'])
def interview_all_agents():
    """
    全局采访 - 使用相同问题采访所有Agent

    注意：此功能需要模拟环境处于运行状态

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",            // 必填，模拟ID
            "prompt": "你对这件事整体有什么看法？",  // 必填，采访问题（所有Agent使用相同问题）
            "platform": "reddit",                   // 可选，指定平台（twitter/reddit）
                                                    // 不指定时：双平台模拟每个Agent同时采访两个平台
            "timeout": 180                          // 可选，超时时间（秒），默认180
        }

    返回：
        {
            "success": true,
            "data": {
                "interviews_count": 50,
                "result": {
                    "interviews_count": 100,
                    "results": {
                        "twitter_0": {"agent_id": 0, "response": "...", "platform": "twitter"},
                        "reddit_0": {"agent_id": 0, "response": "...", "platform": "reddit"},
                        ...
                    }
                },
                "timestamp": "2025-12-08T10:00:01"
            }
        }
    """
    try:
        data = request.get_json() or {}

        simulation_id = data.get('simulation_id')
        prompt = data.get('prompt')
        platform = data.get('platform')  # 可选：twitter/reddit/None
        timeout = data.get('timeout', 180)

        if not simulation_id:
            return jsonify({
                "success": False,
                "error": t('api.requireSimulationId')
            }), 400

        if not prompt:
            return jsonify({
                "success": False,
                "error": t('api.requirePrompt')
            }), 400

        # 验证platform参数
        if platform and platform not in ("twitter", "reddit"):
            return jsonify({
                "success": False,
                "error": t('api.invalidInterviewPlatform')
            }), 400

        # 检查环境状态
        if not SimulationRunner.check_env_alive(simulation_id):
            return jsonify({
                "success": False,
                "error": t('api.envNotRunning')
            }), 400

        # 优化prompt，添加前缀避免Agent调用工具
        optimized_prompt = optimize_interview_prompt(prompt)

        result = SimulationRunner.interview_all_agents(
            simulation_id=simulation_id,
            prompt=optimized_prompt,
            platform=platform,
            timeout=timeout
        )

        return _interview_reply(result)
    except ValueError as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 400
    except TimeoutError as e:
        return jsonify({
            "success": False,
            "error": t('api.globalInterviewTimeout', error=str(e))
        }), 504


@simulation_bp.route('/interview/history', methods=['POST'])
def get_interview_history():
    """
    获取Interview历史记录

    从模拟数据库中读取所有Interview记录

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",  // 必填，模拟ID
            "platform": "reddit",          // 可选，平台类型（reddit/twitter）
                                           // 不指定则返回两个平台的所有历史
            "agent_id": 0,                 // 可选，只获取该Agent的采访历史
            "limit": 100                   // 可选，返回数量，默认100
        }

    返回：
        {
            "success": true,
            "data": {
                "count": 10,
                "history": [
                    {
                        "agent_id": 0,
                        "response": "我认为...",
                        "prompt": "你对这件事有什么看法？",
                        "timestamp": "2025-12-08T10:00:00",
                        "platform": "reddit"
                    },
                    ...
                ]
            }
        }
    """
    data = request.get_json() or {}
    
    simulation_id = data.get('simulation_id')
    platform = data.get('platform')  # 不指定则返回两个平台的历史
    agent_id = data.get('agent_id')
    limit = data.get('limit', 100)
    
    if not simulation_id:
        return jsonify({
            "success": False,
            "error": t('api.requireSimulationId')
        }), 400

    history = SimulationRunner.get_interview_history(
        simulation_id=simulation_id,
        platform=platform,
        agent_id=agent_id,
        limit=limit
    )

    return jsonify({
        "success": True,
        "data": {
            "count": len(history),
            "history": history
        }
    })


@simulation_bp.route('/env-status', methods=['POST'])
def get_env_status():
    """
    获取模拟环境状态

    检查模拟环境是否存活（可以接收Interview命令）

    请求（JSON）：
        {
            "simulation_id": "sim_xxxx"  // 必填，模拟ID
        }

    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "env_alive": true,
                "twitter_available": true,
                "reddit_available": true,
                "message": "环境正在运行，可以接收Interview命令"
            }
        }
    """
    data = request.get_json() or {}
    
    simulation_id = data.get('simulation_id')
    
    if not simulation_id:
        return jsonify({
            "success": False,
            "error": t('api.requireSimulationId')
        }), 400

    env_alive = SimulationRunner.check_env_alive(simulation_id)
    
    # 获取更详细的状态信息
    env_status = SimulationRunner.get_env_status_detail(simulation_id)

    if env_alive:
        message = t('api.envRunning')
    else:
        message = t('api.envNotRunningShort')

    return jsonify({
        "success": True,
        "data": {
            "simulation_id": simulation_id,
            "env_alive": env_alive,
            "twitter_available": env_status.get("twitter_available", False),
            "reddit_available": env_status.get("reddit_available", False),
            # 多少分钟没有采访就自动关闭，0 表示不会自动关
            "idle_minutes": env_status.get("idle_minutes"),
            "message": message
        }
    })


@simulation_bp.route('/close-env', methods=['POST'])
def close_simulation_env():
    """
    关闭模拟环境
    
    向模拟发送关闭环境命令，使其优雅退出等待命令模式。
    
    注意：这不同于 /stop 接口，/stop 会强制终止进程，
    而此接口会让模拟优雅地关闭环境并退出。
    
    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",  // 必填，模拟ID
            "timeout": 30                  // 可选，超时时间（秒），默认30
        }
    
    返回：
        {
            "success": true,
            "data": {
                "message": "环境关闭命令已发送",
                "result": {...},
                "timestamp": "2025-12-08T10:00:01"
            }
        }
    """
    try:
        data = request.get_json() or {}
        
        simulation_id = data.get('simulation_id')
        timeout = data.get('timeout', 30)
        
        if not simulation_id:
            return jsonify({
                "success": False,
                "error": t('api.requireSimulationId')
            }), 400
        
        result = SimulationRunner.close_simulation_env(
            simulation_id=simulation_id,
            timeout=timeout
        )
        
        return jsonify({
            "success": result.get("success", False),
            "data": result
        })
    except ValueError as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 400
