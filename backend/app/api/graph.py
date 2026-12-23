"""
图谱相关API路由
采用项目上下文机制，服务端持久化状态
"""

import re
from typing import Any, Dict, List

from flask import request, jsonify

from . import graph_bp
from ..models.project import Project, ProjectManager, ProjectStatus
from ..models.task import TaskManager
from ..services import graph_jobs
from ..services.graph_builder import GraphBuilderService
from ..services.ontology_generator import OntologyGenerator
from ..services.text_processor import TextProcessor
from ..utils.errors import Refused
from ..utils.failures import explain_failure
from ..utils.file_parser import FileParser, UnreadableFile
from ..utils.logger import get_logger
from ..utils.locale import t

logger = get_logger('mirofish.api')

MAX_PROJECT_NAME = 60


def _reply(data: Any = None, **fields):
    return jsonify({"success": True, **fields, **({} if data is None else {"data": data})})


def _body() -> Dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


# ============== 项目管理接口 ==============

@graph_bp.route('/project/<project_id>', methods=['GET'])
def get_project(project_id: str):
    """获取项目详情"""
    project = ProjectManager.get_project(project_id)
    if not project:
        raise Refused(t('api.projectNotFound', id=project_id), 404)
    return _reply(project.to_dict())


@graph_bp.route('/project/list', methods=['GET'])
def list_projects():
    """列出所有项目"""
    projects = ProjectManager.list_projects(limit=request.args.get('limit', 50, type=int))
    return _reply([project.to_dict() for project in projects], count=len(projects))


@graph_bp.route('/project/<project_id>/rename', methods=['POST'])
def rename_project(project_id: str):
    """给项目改名。请求：{"name": "新名字"}，1 到 60 个字"""
    name = _body().get('name')
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if not 1 <= len(name) <= MAX_PROJECT_NAME:
        raise Refused(f"名字要有 1 到 {MAX_PROJECT_NAME} 个字。", 400)
    project = ProjectManager.update_project(project_id, name=name)
    if not project:
        raise Refused(t('api.projectNotFound', id=project_id), 404)
    return _reply(project.to_dict())


@graph_bp.route('/project/<project_id>', methods=['DELETE'])
def delete_project(project_id: str):
    """
    删除项目，连同云端图谱、全部推演（含存档）和报告，不能恢复

    项目里有任务在进行时返回 409。返回删掉的数量；Zep 密钥不可用、云端图谱没能删掉时带 warning。
    """
    result = graph_jobs.delete_project(project_id)
    return _reply(result, message=t('api.projectDeleted', id=project_id))


@graph_bp.route('/project/<project_id>/reset', methods=['POST'])
def reset_project(project_id: str):
    """删掉图谱，回到可以重新构建的状态"""
    project = graph_jobs.reset_graph(project_id)
    return _reply(project.to_dict(), message=t('api.projectReset', id=project_id))


# ============== 接口1：上传文件并生成本体 ==============

def _read_files(project: Project, files: list) -> List[str]:
    """把上传的文件存进项目，取出文字。有一个读不了就都不用，免得悄悄漏掉资料"""
    texts, problems = [], []
    for file in files:
        try:
            saved = ProjectManager.save_file_to_project(project.project_id, file, file.filename)
            texts.append(TextProcessor.preprocess_text(FileParser.extract_text(saved["path"])))
            project.files.append({"filename": file.filename, "size": saved["size"]})
        except UnreadableFile as error:
            problems.append(f"{file.filename}：{error}")
    if problems:
        raise Refused("\n".join(problems), 400)
    return texts


def _provider_reference(error: Exception) -> str:
    """向模型服务商反馈问题时用得上的编号"""
    status, request_id = getattr(error, "status_code", None), getattr(error, "request_id", None)
    if not isinstance(status, int):
        return ""
    request_id = re.sub(r"[^a-zA-Z0-9._:-]", "", str(request_id or ""))[:128]
    return f"（HTTP {status}，请求编号 {request_id}）" if request_id else f"（HTTP {status}）"


@graph_bp.route('/ontology/generate', methods=['POST'])
def generate_ontology():
    """
    接口1：上传文件，分析生成本体定义
    
    请求方式：multipart/form-data
    
    参数：
        files: 上传的文件（PDF/MD/TXT），可多个
        simulation_requirement: 模拟需求描述（必填）
        project_name: 项目名称（可选）
        additional_context: 额外说明（可选）
        
    返回：
        {
            "success": true,
            "data": {
                "project_id": "proj_xxxx",
                "ontology": {
                    "entity_types": [...],
                    "edge_types": [...],
                    "analysis_summary": "..."
                },
                "files": [...],
                "total_text_length": 12345
            }
        }
    """
    requirement = request.form.get('simulation_requirement', '')
    files = [file for file in request.files.getlist('files') if file.filename]
    if not requirement.strip():
        raise Refused(t('api.requireSimulationRequirement'), 400)
    if not files:
        raise Refused(t('api.requireFileUpload'), 400)

    project = ProjectManager.create_project(name=request.form.get('project_name') or 'Unnamed Project')
    try:
        texts = _read_files(project, files)
        all_text = "".join(f"\n\n=== {file['filename']} ===\n{text}" for file, text in zip(project.files, texts))
        project.simulation_requirement = requirement
        project.total_text_length = len(all_text)
        ProjectManager.save_extracted_text(project.project_id, all_text)
        ProjectManager.save_project(project)
    except Exception:
        # 资料都没读进来，留下空项目没有用
        ProjectManager.delete_project(project.project_id)
        raise

    try:
        ontology = OntologyGenerator().generate(
            document_texts=texts,
            simulation_requirement=requirement,
            additional_context=request.form.get('additional_context') or None)
    except Exception as error:
        # 服务商的报错正文可能带着请求内容，日志里只记类型和编号
        reference = _provider_reference(error)
        if reference:
            logger.error("Ontology provider request failed: %s %s", type(error).__name__, reference)
        else:
            logger.exception("Ontology generation failed")
        reason = explain_failure(error) + reference
        ProjectManager.update_project(project.project_id, status=ProjectStatus.FAILED, error=reason)
        raise Refused(reason, 502, data={"project_id": project.project_id}) from error

    project = ProjectManager.update_project(
        project.project_id,
        ontology={"entity_types": ontology.get("entity_types", []), "edge_types": ontology.get("edge_types", [])},
        analysis_summary=ontology.get("analysis_summary", ""),
        status=ProjectStatus.ONTOLOGY_GENERATED)
    if project is None:
        raise Refused("这个项目在分析材料时被删除了。", 404)
    logger.info(f"本体生成完成: {project.project_id}, {len(project.ontology['entity_types'])} 个实体类型, "
                f"{len(project.ontology['edge_types'])} 个关系类型")
    return _reply({
        "project_id": project.project_id,
        "project_name": project.name,
        "ontology": project.ontology,
        "analysis_summary": project.analysis_summary,
        "files": project.files,
        "total_text_length": project.total_text_length,
    })


# ============== 接口2：构建图谱 ==============

@graph_bp.route('/build', methods=['POST'])
def build_graph():
    """
    接口2：根据project_id构建图谱
    
    请求（JSON）：
        {
            "project_id": "proj_xxxx",  // 必填，来自接口1
            "graph_name": "图谱名称",    // 可选
            "chunk_size": 1500,         // 可选，默认取项目保存的值（新项目 1500）
            "chunk_overlap": 50,        // 可选，默认50
            "auto_prepare": true,       // 可选，图谱建好后自动创建推演并开始准备环境
            "force": false              // 可选，已经建好的也重新构建
        }
        
    返回：
        {
            "success": true,
            "data": {
                "project_id": "proj_xxxx",
                "task_id": "task_xxxx",
                "message": "图谱构建任务已启动"
            }
        }

    构建任务的 result 里，auto_prepare 成功时带 simulation_id，没能启动时带 auto_prepare_error。
    """
    data = _body()
    project_id = data.get('project_id')
    if not isinstance(project_id, str) or not project_id:
        raise Refused(t('api.requireProjectId'), 400)
    for name in ('force', 'auto_prepare'):
        if not isinstance(data.get(name, False), bool):
            raise Refused(f"{name} 必须是布尔值。", 400)
    return _reply(graph_jobs.start_build(
        project_id, force=data.get('force', False), graph_name=data.get('graph_name'),
        chunk_size=data.get('chunk_size'), chunk_overlap=data.get('chunk_overlap'),
        auto_prepare=data.get('auto_prepare', False)))


# ============== 任务查询接口 ==============

@graph_bp.route('/task/<task_id>', methods=['GET'])
def get_task(task_id: str):
    """查询任务状态"""
    task = TaskManager().get_task(task_id)
    if not task:
        raise Refused(t('api.taskNotFound', id=task_id), 404)
    return _reply(task.to_dict())


@graph_bp.route('/tasks', methods=['GET'])
def list_tasks():
    """列出所有任务"""
    tasks = TaskManager().list_tasks()
    return _reply(tasks, count=len(tasks))


# ============== 图谱数据接口 ==============

@graph_bp.route('/data/<graph_id>', methods=['GET'])
def get_graph_data(graph_id: str):
    """获取图谱数据（节点和边）"""
    return _reply(GraphBuilderService().get_graph_data(graph_id))


@graph_bp.route('/delete/<graph_id>', methods=['DELETE'])
def delete_graph(graph_id: str):
    """删除Zep图谱"""
    graph_jobs.delete_graph(graph_id)
    return _reply(message=t('api.graphDeleted', id=graph_id))
