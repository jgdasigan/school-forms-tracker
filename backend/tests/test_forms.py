import json
from io import BytesIO

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import academic, forms
from app.auth import User, current_user
from app.db import Base, get_db


def synthetic_pdf(pages=2):
    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=(300, 240))
    for number in range(1, pages + 1):
        canvas.drawString(20, 200, f"Synthetic page {number}")
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def layout(*paths):
    return forms.TemplateMapping.model_validate({
        "fields": [
            {"page": 1, "path": path, "x": 20, "y": 45 + index * 15, "max_width": 250}
            for index, path in enumerate(paths)
        ],
    })


def pdf_text(result):
    return [page.extract_text() for page in PdfReader(BytesIO(result)).pages]


def test_batch_overlay_preserves_every_original_page_and_record_order():
    mapping = layout("student.full_name", "attendance_by_term.1.days_present")
    blank, count = forms.prepare_template(synthetic_pdf(), mapping)
    records = [
        {"student": {"full_name": "Ma. Peña"}, "attendance_by_term": {"1": {"days_present": 0}}},
        {"student": {"full_name": "José Díaz"}},
    ]
    assert count == 2
    assert pdf_text(forms.render_pdf(blank, mapping, records)) == [
        "Synthetic page 1\nMa. Peña\n0\n", "Synthetic page 2\n",
        "Synthetic page 1\nJosé Díaz\n", "Synthetic page 2\n",
    ]


@pytest.mark.parametrize(
    ("rotation", "matrix"),
    [
        (0, (1, 0, 0, 1, 17, 29)),
        (90, (0, 1, -1, 0, 267, 29)),
        (180, (-1, 0, 0, -1, 267, 209)),
        (270, (0, -1, 1, 0, 17, 209)),
    ],
)
def test_overlay_uses_visible_crop_coordinates_without_rotating_original(rotation, matrix):
    writer = PdfWriter()
    page = writer.add_page(PdfReader(BytesIO(synthetic_pdf(1))).pages[0])
    page.cropbox = RectangleObject((17, 29, 267, 209))
    page.rotate(rotation)
    buffer = BytesIO()
    writer.write(buffer)
    mapping = forms.TemplateMapping.model_validate({"fields": [
        {"page": 1, "path": "name", "x": 12, "y": 20, "align": "right"},
    ]})
    blank, _ = forms.prepare_template(buffer.getvalue(), mapping)
    result = forms.render_pdf(blank, mapping, [{"name": "I"}])
    stamped = PdfReader(BytesIO(result)).pages[0]
    operations = stamped.get_contents().operations
    assert tuple(stamped.cropbox) == (17, 29, 267, 209)
    assert tuple(stamped.mediabox) == (0, 0, 300, 240)
    assert stamped.rotation == rotation
    assert any(tuple(args) == matrix for args, op in operations if op == b"cm")
    assert any(args[-1] == 20 for args, op in operations if op == b"Tm")
    assert stamped.extract_text() == "Synthetic page 1\nI\n"


def test_template_validation_rejects_bad_page_and_active_pdf():
    wrong_page = layout("student.lrn")
    wrong_page.fields[0].page = 2
    with pytest.raises(forms.TemplateError, match="page that does not exist"):
        forms.prepare_template(synthetic_pdf(1), wrong_page)

    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(synthetic_pdf(1))).pages[0])
    writer.add_js("")
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(forms.TemplateError, match="scripts"):
        forms.prepare_template(buffer.getvalue(), layout("student.lrn"))


def test_print_errors_do_not_echo_record_text():
    mapping = forms.TemplateMapping.model_validate({"fields": [
        {"page": 1, "path": "name", "x": 20, "y": 20, "max_width": 1},
    ]})
    pdf, _ = forms.prepare_template(synthetic_pdf(1), mapping)
    with pytest.raises(forms.FieldRenderError, match="mapping field 1 does not fit") as error:
        forms.render_pdf(pdf, mapping, [{"name": "Synthetic learner"}])
    assert "Synthetic learner" not in str(error.value)


def test_batch_page_budget_is_checked_before_rendering(monkeypatch):
    mapping = layout("student.full_name")
    blank, _ = forms.prepare_template(synthetic_pdf(2), mapping)
    monkeypatch.setattr(forms, "MAX_OUTPUT_PAGES", 3)
    with pytest.raises(forms.PdfBudgetExceeded):
        forms.render_pdf(blank, mapping, [{}, {}])


@pytest.fixture
def api(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'forms.sqlite'}"
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            User(id=index, name=role, email=f"staff{index}@example.test", role=role, password_hash="")
            for index, role in [(1, "registrar"), (2, "adviser"), (3, "adviser")]
        ])
        db.add_all([
            academic.SchoolYear(id=1, name="2024-2025", start_year=2024),
            academic.SchoolYear(id=2, name="2025-2026", start_year=2025),
            academic.Section(id=1, year_id=1, grade_level=7, name="Prior", name_key="prior", adviser_id=3),
            academic.Section(id=2, year_id=2, grade_level=8, name="Current", name_key="current", adviser_id=2),
            academic.Student(lrn="000000000001", full_name="Synthetic Learner"),
            academic.Enrollment(id=1, lrn="000000000001", year_id=1, section_id=1, locked=True),
            academic.Enrollment(id=2, lrn="000000000001", year_id=2, section_id=2),
            academic.FinalGrade(enrollment_id=1, subject_key="science", subject="Science", grade=92),
            academic.TermGrade(enrollment_id=2, term=1, subject_key="science", subject="Science", grade=84),
        ])
        db.commit()
    engine.dispose()
    engine = create_engine(database_url)

    def database():
        with Session(engine) as db:
            yield db

    def user(request: Request):
        with Session(engine) as db:
            staff = db.get(User, int(request.headers.get("X-Test-Staff", "0")))
            if staff is None:
                raise HTTPException(401)
            return staff

    app = FastAPI()
    app.include_router(forms.router, prefix="/api")
    app.dependency_overrides.update({get_db: database, current_user: user})
    with TestClient(app) as client:
        yield client, engine
    engine.dispose()


def upload(client, form_type, staff, mapping, pdf=None):
    return client.post(
        f"/api/forms/templates/{form_type}", headers={"X-Test-Staff": str(staff)},
        files={"template": ("blank.pdf", pdf if pdf is not None else synthetic_pdf(1), "application/pdf")},
        data={"mapping": json.dumps(mapping.model_dump())},
    )


def test_upload_byte_budget_applies_without_content_length(api, monkeypatch):
    client, _ = api
    monkeypatch.setattr(forms, "MAX_UPLOAD_REQUEST_BYTES", 512)

    def body():
        yield b'--test\r\nContent-Disposition: form-data; name="template"; filename="blank.pdf"\r\n\r\n'
        yield b"x" * 512
        yield b"\r\n--test--\r\n"

    result = client.post(
        "/api/forms/templates/sf9", content=body(),
        headers={"X-Test-Staff": "1", "Content-Type": "multipart/form-data; boundary=test"},
    )
    assert result.status_code == 413


def test_form_routes_enforce_scope_and_use_locked_history(api):
    client, engine = api
    registrar = {"X-Test-Staff": "1"}
    adviser = {"X-Test-Staff": "2"}
    outsider = {"X-Test-Staff": "3"}
    sf9 = layout("student.name", "school_year", "subjects_by_key.science.term_grades.1")
    sf10 = layout("student.full_name", "history.0.school_year", "history_by_grade_level.7.subjects_by_key.science.final_grade")

    assert client.get("/api/forms/templates").status_code == 401
    assert client.get("/api/forms/sf9/2", headers=adviser).status_code == 409
    assert upload(client, "sf9", 2, sf9).status_code == 403
    assert upload(client, "sf9", 1, sf9).status_code == 200
    assert upload(client, "sf10", 1, sf10).status_code == 200
    assert upload(client, "sf9", 1, sf9, b"not a PDF").status_code == 422
    engine.dispose()
    status = client.get("/api/forms/templates", headers=adviser).json()
    assert status["sf9"]["configured"] and status["sf10"]["page_count"] == 1

    assert client.get("/api/forms/sf9/2", headers=outsider).status_code == 404
    assert client.get("/api/forms/sf9/sections/2", headers=outsider).status_code == 404
    current = client.get("/api/forms/sf9/2", headers=adviser)
    assert current.headers["content-disposition"] == 'attachment; filename="RAPID-SF9.pdf"'
    assert current.headers["cache-control"] == "no-store"
    assert pdf_text(current.content) == ["Synthetic page 1\nSynthetic Learner\n2025-2026\n84\n"]
    assert client.get("/api/forms/sf9/sections/2", headers=adviser).status_code == 200

    assert client.get("/api/forms/sf10/000000000001", headers=adviser).status_code == 403
    assert client.get("/api/forms/sf10/sections/2", headers=adviser).status_code == 403
    history = client.get("/api/forms/sf10/000000000001", headers=registrar)
    assert history.headers["content-disposition"] == 'attachment; filename="RAPID-SF10-JHS.pdf"'
    assert pdf_text(history.content) == ["Synthetic page 1\nSynthetic Learner\n2024-2025\n92\n"]
    assert pdf_text(client.get("/api/forms/sf10/sections/2", headers=registrar).content) == pdf_text(history.content)
