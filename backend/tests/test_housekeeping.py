"""What the engine cleans up by itself, and what it leaves alone."""

from app.services.report_agent import Report, ReportManager, ReportStatus
from app.utils import logger


def test_logs_of_the_last_days_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(logger, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(logger, "LOG_DAYS", 3)
    # Days without use do not count: what matters is how many days there is a log of.
    days = ["2025-01-05", "2025-06-01", "2025-06-02", "2025-06-30"]
    for day in days:
        (tmp_path / f"{day}.log").write_text("x")
    (tmp_path / "2025-01-05.log.1").write_text("x")
    (tmp_path / "2025-06-02.log.1").write_text("x")
    (tmp_path / "notes.txt").write_text("not ours")
    logger._remove_old_logs()
    assert {path.name for path in tmp_path.iterdir()} == {
        "2025-06-01.log", "2025-06-02.log", "2025-06-02.log.1", "2025-06-30.log", "notes.txt"}


def test_a_report_in_the_old_format_is_deleted_completely(tmp_path, monkeypatch):
    monkeypatch.setattr(ReportManager, "REPORTS_DIR", str(tmp_path))
    for suffix in (".json", ".md"):
        (tmp_path / f"report_old{suffix}").write_text("{}", encoding="utf-8")
    # Something was saved about it since, in the folder that newer reports have.
    ReportManager.save_report(Report(report_id="report_old", simulation_id="sim", graph_id="graph",
                                     simulation_requirement="推演", status=ReportStatus.COMPLETED))
    assert ReportManager.delete_report("report_old") is True
    assert list(tmp_path.iterdir()) == []
    assert ReportManager.delete_report("report_old") is False
