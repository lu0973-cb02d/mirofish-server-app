"""Uploaded documents: files that cannot be read are named with the reason, and nothing is left behind."""

import io

import fitz
import pytest

from app import create_app
from app.api import graph as graph_api
from app.models.project import ProjectManager
from app.utils.file_parser import FileParser, UnreadableFile

TEXT = "The school plans to change how courses are chosen. Students and teachers discuss it. " * 3


def pdf(*pages, **options):
    document = fitz.open()
    for text in pages:
        page = document.new_page()
        if text:
            page.insert_textbox(page.rect, text)
    return document.tobytes(**options)


def scan(pages=3):
    """What a scanner writes: one picture per page, and page numbers."""
    document = fitz.open()
    pixels = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40))
    pixels.clear_with(200)
    for number in range(pages):
        page = document.new_page()
        page.insert_image(page.rect, pixmap=pixels)
        page.insert_text((20, 20), str(number + 1))
    return document.tobytes()


def read(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return FileParser.extract_text(str(path))


@pytest.mark.parametrize("name, data", [
    ("a.pdf", pdf(TEXT, None, TEXT)),
    ("b.md", TEXT.encode()),
    ("c.TXT", ("某高校计划调整选课制度，学生和老师都在讨论这件事。" * 20).encode("gb18030")),
    # Printing or copying may be forbidden; reading is not.
    ("d.pdf", pdf(TEXT, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", permissions=0)),
], ids=lambda value: value if isinstance(value, str) else "data")
def test_documents_with_text_are_read(tmp_path, name, data):
    text = read(tmp_path, name, data)
    assert "courses" in text or "选课制度" in text


@pytest.mark.parametrize("name, data, reason", [
    ("scan.pdf", scan(), "扫描件"),
    ("locked.pdf", pdf(TEXT, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner"), "有密码"),
    ("broken.pdf", b"this is not a pdf", "损坏"),
    ("cut.pdf", pdf(TEXT)[:200], "损坏"),
    ("empty.pdf", b"", "空的"),
    ("empty.txt", b" \n ", "空的"),
    ("table.xlsx", b"PK", "不支持"),
], ids=lambda value: value if isinstance(value, str) else "data")
def test_other_files_say_what_is_wrong_with_them(tmp_path, name, data, reason):
    with pytest.raises(UnreadableFile, match=reason):
        read(tmp_path, name, data)


@pytest.fixture
def upload(tmp_path, monkeypatch):
    monkeypatch.setattr(ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))

    class Ontology:
        def generate(self, *, document_texts, **_options):
            assert all("courses" in text for text in document_texts)
            return {"entity_types": [], "edge_types": [], "analysis_summary": "摘要"}
    monkeypatch.setattr(graph_api, "OntologyGenerator", Ontology)
    client = create_app().test_client()

    def upload(*files, **form):
        return client.post("/api/graph/ontology/generate", content_type="multipart/form-data", data={
            "simulation_requirement": "推演这件事", "files": [(io.BytesIO(data), name) for name, data in files], **form})
    return upload


def test_one_unreadable_file_stops_the_upload_and_is_named(upload):
    response = upload(("好的.md", TEXT.encode()), ("扫描.pdf", scan()), ("锁住.pdf", b""))
    assert response.status_code == 400
    first, second = response.json["error"].splitlines()
    assert first.startswith("扫描.pdf：") and "OCR" in first and second.startswith("锁住.pdf：")
    assert ProjectManager.list_projects() == []


def test_readable_files_become_a_project(upload):
    response = upload(("一.md", TEXT.encode()), ("二.pdf", pdf(TEXT)), project_name="改革")
    data = response.json["data"]
    assert response.status_code == 200 and data["project_name"] == "改革"
    assert [item["filename"] for item in data["files"]] == ["一.md", "二.pdf"]
    text = ProjectManager.get_extracted_text(data["project_id"])
    assert "=== 一.md ===" in text and "=== 二.pdf ===" in text and len(text) == data["total_text_length"]


@pytest.mark.parametrize("form", [{"simulation_requirement": "  "}, {"files": []}])
def test_a_project_needs_a_question_and_a_document(upload, form):
    assert upload(("一.md", TEXT.encode()), **form).status_code == 400
    assert ProjectManager.list_projects() == []


def test_a_project_deleted_while_its_material_is_analysed_is_reported_as_deleted(upload, monkeypatch):
    class Ontology:
        def generate(self, **_options):
            ProjectManager.delete_project(ProjectManager.list_projects()[0].project_id)
            return {"entity_types": [], "edge_types": [], "analysis_summary": "摘要"}
    monkeypatch.setattr(graph_api, "OntologyGenerator", Ontology)
    response = upload(("一.md", TEXT.encode()))
    assert response.status_code == 404 and "删除" in response.json["error"]
    assert ProjectManager.list_projects() == []
