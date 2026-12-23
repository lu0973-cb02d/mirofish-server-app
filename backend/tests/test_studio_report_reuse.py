from types import SimpleNamespace

import pytest
from flask import Flask

from app.api import report as api
from app.services import report_jobs as jobs
from app.utils.zep_lifecycle import get_graph_readers


@pytest.mark.parametrize('force', [False, True])
@pytest.mark.parametrize('status', ['pending', 'processing'])
def test_repeated_report_submission_reuses_active_task(monkeypatch, force, status):
    simulation = SimpleNamespace(project_id='fixture-project', graph_id='fixture-graph')
    project = SimpleNamespace(graph_id='fixture-graph', status=jobs.ProjectStatus.GRAPH_COMPLETED,
                              simulation_requirement='Synthetic isolated test')
    active = {'task_id': 'fixture-task', 'status': status, 'metadata': {
        'simulation_id': 'fixture-simulation', 'report_id': 'fixture-report'}}
    monkeypatch.setattr(jobs, 'SimulationManager', lambda: SimpleNamespace(get_simulation=lambda _: simulation))
    monkeypatch.setattr(jobs.ProjectManager, 'get_project', lambda _: project)
    monkeypatch.setattr(jobs.SimulationRunner, 'get_run_state', lambda _: SimpleNamespace(runner_status=jobs.RunnerStatus.COMPLETED))
    monkeypatch.setattr(jobs.ZepGraphMemoryManager, 'get_updater', lambda _: None)
    monkeypatch.setattr(jobs, 'TaskManager', lambda: SimpleNamespace(list_tasks=lambda **_: [active]))
    monkeypatch.setattr(jobs, 'ReportAgent', lambda **_: pytest.fail('Duplicate report generation must never start'))
    app = Flask(__name__)
    app.register_blueprint(api.report_bp, url_prefix='/api/report')
    response = app.test_client().post('/api/report/generate', json={
        'simulation_id': 'fixture-simulation', 'force_regenerate': force})
    assert response.status_code == 200
    assert response.json['data']['report_id'] == 'fixture-report'
    assert response.json['data']['task_id'] == 'fixture-task'
    assert response.json['data']['reused'] is True


@pytest.mark.parametrize('earlier', [None, jobs.ReportStatus.FAILED, jobs.ReportStatus.COMPLETED])
def test_a_report_is_in_progress_from_the_moment_the_answer_says_so(monkeypatch, tmp_path, earlier):
    simulation = SimpleNamespace(project_id='p', graph_id='g')
    project = SimpleNamespace(graph_id='g', status=jobs.ProjectStatus.GRAPH_COMPLETED, simulation_requirement='问题')
    parked, failed = [], []
    monkeypatch.setattr(jobs.ReportManager, 'REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(jobs, 'SimulationManager', lambda: SimpleNamespace(get_simulation=lambda _: simulation))
    monkeypatch.setattr(jobs.ProjectManager, 'get_project', lambda _: project)
    monkeypatch.setattr(jobs.SimulationRunner, 'get_run_state', lambda _: SimpleNamespace(runner_status=jobs.RunnerStatus.COMPLETED))
    monkeypatch.setattr(jobs.ZepGraphMemoryManager, 'get_updater', lambda _: None)
    monkeypatch.setattr(jobs, 'TaskManager', lambda: SimpleNamespace(
        list_tasks=lambda **_: [], create_task=lambda **_: 't', update_task=lambda *_, **__: None,
        fail_task=lambda _id, reason: failed.append(reason)))
    monkeypatch.setattr(jobs.threading, 'Thread', lambda target, args, **_: SimpleNamespace(
        start=lambda: parked.append(lambda: target(*args))))
    if earlier:
        jobs.ReportManager.save_report(jobs.Report(
            report_id='old', simulation_id='s', graph_id='g', simulation_requirement='问题', status=earlier,
            error='上次的原因', created_at='2026-01-01T00:00:00'))

    report_id = jobs.start_report('s', force=True)['report_id']
    report = jobs.ReportManager.get_report(report_id)
    assert (report.status, report.error) == (jobs.ReportStatus.PENDING, None)
    assert (report_id == 'old') == (earlier == jobs.ReportStatus.FAILED)

    monkeypatch.setattr(jobs, 'ReportAgent', lambda **_: (_ for _ in ()).throw(ValueError('没有密钥')))
    parked.pop()()
    report = jobs.ReportManager.get_report(report_id)
    assert (report.status, report.error, failed) == (jobs.ReportStatus.FAILED, '没有密钥', ['没有密钥'])


def test_a_written_report_stays_written_when_its_task_cannot_be_saved(monkeypatch, tmp_path):
    def full(*_, **__):
        raise OSError(28, 'No space left on device')

    report = jobs.Report(report_id='r', simulation_id='s', graph_id='g', simulation_requirement='问题',
                         status=jobs.ReportStatus.COMPLETED, created_at='2026-01-01T00:00:00')
    monkeypatch.setattr(jobs.ReportManager, 'REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(jobs, 'ReportAgent', lambda **_: SimpleNamespace(generate_report=lambda **_: report))
    monkeypatch.setattr(jobs, 'TaskManager', lambda: SimpleNamespace(
        update_task=lambda *_, **__: None, complete_task=full, fail_task=lambda *_: None))
    jobs._write('t', 'r', 's', 'g', '问题', 'zh')
    assert jobs.ReportManager.get_report('r').status == jobs.ReportStatus.COMPLETED


@pytest.mark.parametrize('ending', ['written', 'given up', 'crashed'])
def test_once_the_task_has_ended_nothing_is_in_the_way_of_a_new_run(monkeypatch, tmp_path, ending):
    status = jobs.ReportStatus.COMPLETED if ending == 'written' else jobs.ReportStatus.FAILED
    seen = []

    def write(**_):
        if ending == 'crashed':
            raise ValueError('没有密钥')
        return jobs.Report(report_id='r', simulation_id='s', graph_id='g', simulation_requirement='问题',
                           status=status, created_at='2026-01-01T00:00:00')

    def ended(*_, **__):
        seen.append((get_graph_readers('g'), jobs.ReportManager.get_report('r').status))

    monkeypatch.setattr(jobs.ReportManager, 'REPORTS_DIR', str(tmp_path))
    jobs.ReportManager.save_report(jobs.Report(
        report_id='r', simulation_id='s', graph_id='g', simulation_requirement='问题',
        status=jobs.ReportStatus.PENDING, created_at='2026-01-01T00:00:00'))
    monkeypatch.setattr(jobs, 'ReportAgent', lambda **_: SimpleNamespace(generate_report=write))
    monkeypatch.setattr(jobs, 'TaskManager', lambda: SimpleNamespace(
        update_task=lambda *_, **__: None, complete_task=ended, fail_task=ended))
    jobs.register_graph_reader('g', 'r')
    jobs._write('t', 'r', 's', 'g', '问题', 'zh')
    assert seen == [([], status)]
