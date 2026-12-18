import json
from datetime import date
from io import BytesIO

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import academic, form_documents, forms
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


def test_sf9_uses_the_numeric_font_for_terms_and_average_only(monkeypatch):
    detail_font = TTFont("TestSF9Details", "VeraBd.ttf")
    pdfmetrics.registerFont(detail_font)
    monkeypatch.setattr(form_documents, "sf9_font", lambda role: form_documents.FONT if role == "ARIAL" else detail_font)
    mapping = layout(
        "subjects_by_key.science.term_grades.1", "general_average",
        "subjects_by_key.science.final_grade", "student.full_name", "sf9.school_head_name",
    )
    blank, _ = forms.prepare_template(synthetic_pdf(1), mapping)
    result = forms.render_pdf(blank, mapping, [{
        "subjects_by_key": {"science": {"term_grades": {"1": 82}, "final_grade": 89}},
        "general_average": 91.25,
        "student": {"full_name": "Sample Learner"},
        "sf9": {"school_head_name": "Sample School Head"},
    }], form_type="sf9")
    font_by_text = {}

    def observe(text, _, __, font, ___):
        if text.strip() and font:
            font_by_text[text.strip()] = str(font["/BaseFont"]).split("+")[-1]

    PdfReader(BytesIO(result)).pages[0].extract_text(visitor_text=observe)
    assert font_by_text["82"] == font_by_text["91.25"] == form_documents.FONT.face.name.decode()
    assert all(font_by_text[text] == detail_font.face.name.decode() for text in ("89", "Sample Learner", "Sample School Head"))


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
    monkeypatch.setattr(form_documents, "MAX_OUTPUT_PAGES", 3)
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
    app.include_router(academic.router, prefix="/api")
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


def test_template_preview_uses_the_configured_blank_pdf_and_respects_form_access(api):
    client, engine = api
    registrar = {"X-Test-Staff": "1"}
    adviser = {"X-Test-Staff": "2"}
    sf9 = "/api/forms/templates/sf9/preview"
    sf10 = "/api/forms/templates/sf10/preview"

    assert client.get(sf9).status_code == 401
    assert client.get(sf10, headers=adviser).content == forms.built_in_template("sf10").pdf
    assert client.get(sf10, headers=registrar).content == forms.built_in_template("sf10").pdf
    blank = client.get(sf9, headers=adviser)
    assert blank.status_code == 200 and blank.content == forms.built_in_template("sf9").pdf
    assert blank.headers["content-type"] == "application/pdf"
    assert blank.headers["cache-control"] == "no-store"

    mapping = forms.TemplateMapping(fields=[forms.OverlayField(path="full_name", page=1, x=20, y=20)])
    assert upload(client, "sf9", 1, mapping).status_code == 200
    with Session(engine) as db:
        uploaded = db.get(forms.FormTemplate, "sf9").pdf
    assert uploaded != blank.content
    assert client.get(sf9, headers=adviser).content == uploaded


@pytest.mark.parametrize("kind", ["sf1", "sf9", "sf10"])
def test_adviser_preview_uses_latest_admin_template(api, kind):
    client, _ = api
    registrar = {"X-Test-Staff": "1"}
    adviser = {"X-Test-Staff": "2"}
    path = f"/api/forms/templates/{kind}"
    built_in = client.get(f"{path}/preview", headers=adviser)
    assert built_in.status_code == 200
    if kind == "sf1":
        assert "School Register" in pdf_text(built_in.content)[0]
    data = {} if kind == "sf1" else {"mapping": layout("student.full_name").model_dump_json()}
    for pages in (1, 2):
        files = {"template": ("blank.pdf", synthetic_pdf(pages), "application/pdf")}
        assert client.post(path, headers=adviser, data=data, files=files).status_code == 403
        assert client.post(path, headers=registrar, data=data, files=files).json()["page_count"] == pages
        for staff in (registrar, adviser):
            preview = client.get(f"{path}/preview", headers=staff)
            assert preview.headers["cache-control"] == "no-store"
            assert pdf_text(preview.content) == [f"Synthetic page {n}\n" for n in range(1, pages + 1)]


def test_upload_byte_budget_applies_without_content_length(api, monkeypatch):
    client, _ = api
    monkeypatch.setattr(form_documents, "MAX_UPLOAD_REQUEST_BYTES", 512)

    def body():
        yield b'--test\r\nContent-Disposition: form-data; name="template"; filename="blank.pdf"\r\n\r\n'
        yield b"x" * 512
        yield b"\r\n--test--\r\n"

    result = client.post(
        "/api/forms/templates/sf9", content=body(),
        headers={"X-Test-Staff": "1", "Content-Type": "multipart/form-data; boundary=test"},
    )
    assert result.status_code == 413


def test_default_sf9_renders_individual_and_section_from_workbook_layout(api):
    client, _ = api
    adviser = {"X-Test-Staff": "2"}
    status = client.get("/api/forms/templates", headers=adviser).json()
    assert status["sf9"] == {"configured": True, "page_count": 1, "updated_at": None}

    template = forms.built_in_template("sf9")
    blank, = pdf_text(template.pdf)
    assert all(text in blank for text in ("PATEROS NATIONAL HIGH SCHOOL", "PERFORMANCE REPORT", "CERTIFICATE OF TRANSFER"))
    assert "2026-2027" not in blank and "sample" not in blank.casefold()
    assert all("M00" not in page for page in pdf_text(template.pdf))

    single = client.get("/api/forms/sf9/2", headers=adviser)
    assert single.status_code == 200
    page = PdfReader(BytesIO(single.content)).pages[0]
    operations = page.get_contents().operations
    bottom_borders = [
        (start, end)
        for (start, first), (end, second) in zip(operations, operations[1:])
        if first == b"m" and second == b"l"
        and 10 < start[1] == end[1] < 72 and end[0] - start[0] > 300
    ]
    assert len(bottom_borders) == 2
    assert all(10 < start[0] < end[0] < float(page.mediabox.right) - 10 for start, end in bottom_borders)
    printed, = pdf_text(single.content)
    assert all(text in printed for text in ("Synthetic Learner", "000000000001", "School Year 2025-2026", "Current", "84"))
    batch = client.get("/api/forms/sf9/sections/2", headers=adviser)
    assert batch.status_code == 200 and pdf_text(batch.content) == [printed]


def test_default_sf10_populates_both_sides_from_verified_details_and_locked_history(api):
    client, engine = api
    registrar = {"X-Test-Staff": "1"}
    adviser = {"X-Test-Staff": "2"}
    lrn = "000000000001"
    url = f"/api/forms/sf10/{lrn}"
    status = client.get("/api/forms/templates", headers=adviser).json()
    assert status["sf10"] == {"configured": True, "page_count": 2, "updated_at": None}
    assert client.get(url, headers=adviser).status_code == 404
    assert client.get("/api/forms/sf10/000000000002", headers=registrar).status_code == 404

    original = client.get(url, headers=registrar)
    assert original.status_code == 200
    front, back = pdf_text(original.content)
    assert "Synthetic Learner" in front and "Synthetic Learner" in back
    assert "Prior" in front and "Current" not in front
    assert "84" not in front and "92" in front

    with Session(engine) as db:
        student = db.get(academic.Student, lrn)
        student.full_name = "Amelia Reyes de León Jr."
        student.first_name, student.middle_name = "Amelia", "Reyes"
        student.last_name, student.extension_name = "de León", "Jr."
        student.birth_date, student.sex = date(2011, 5, 6), "Female"
        year_two = db.get(academic.Enrollment, 2)
        year_two.locked, year_two.general_average = True, 86.5
        year_two.promotion_eligible = True
        db.add_all([
            academic.SectionSf9Signatories(section_id=2, adviser_name="Second Adviser", school_head_name="Former Head"),
            academic.SchoolYear(id=3, name="2026-2027", start_year=2026),
            academic.Section(id=3, year_id=3, grade_level=9, name="Sample", name_key="sample", adviser_id=2),
            academic.SectionSf9Signatories(section_id=3, adviser_name="Third Adviser", school_head_name="Current Head"),
            academic.Enrollment(id=3, lrn=lrn, year_id=3, section_id=3, locked=True, promotion_eligible=False,
                                general_average=81.25, status="retained"),
            academic.FinalGrade(enrollment_id=2, subject_key="science", subject="Science", grade=88),
            academic.FinalGrade(enrollment_id=3, subject_key="values education", subject="Values Education", grade=73),
            academic.FinalGrade(enrollment_id=3, subject_key="mapeh", subject="MAPEH", grade=90),
        ])
        db.commit()

    result = client.get(url, headers=registrar)
    assert result.status_code == 200
    pages = PdfReader(BytesIO(result.content)).pages
    assert [tuple(page.mediabox) for page in pages] == [(0, 0, 612, 1008)] * 2
    front, back = ({line.strip() for line in page.extract_text().splitlines()} for page in pages)
    assert {
        "Amelia", "Reyes", "de León", "Jr.", "05/06/2011", "Female", lrn,
        "Pateros National High School", "305466", "Taguig City and Pateros", "NCR",
        "Prior", "adviser", "Second Adviser", "92", "88", "86.5", "Passed", "Promoted",
    }.issubset(front)
    assert {"2026-2027", "Sample", "Third Adviser", "73", "90", "81.25", "Failed", "Retained"}.issubset(back)
    assert "Current Head" in front and "Current Head" in back
    assert "Former Head" not in front and "84" not in front and "84" not in back
    batch = client.get("/api/forms/sf10/sections/2", headers=registrar)
    assert batch.status_code == 200 and pdf_text(batch.content) == pdf_text(result.content)


@pytest.mark.parametrize(("birth_date", "expected"), [
    (date(2011, 5, 6), 14),
    (date(2011, 5, 5), 15),
    (date(2011, 5, 4), 15),
    (date(2026, 5, 5), 0),
    (None, None),
])
def test_current_learner_age_matches_individual_and_batch_sf9(api, monkeypatch, birth_date, expected):
    client, engine = api
    adviser = {"X-Test-Staff": "2"}
    monkeypatch.setattr(academic, "_school_today", lambda: date(2026, 5, 5))
    with Session(engine) as db:
        db.get(academic.Student, "000000000001").birth_date = birth_date
        db.commit()

    detail = client.get("/api/enrollments/2", headers=adviser)
    assert detail.status_code == 200
    assert detail.json()["student"]["age"] == expected

    for path in ("/api/forms/sf9/2", "/api/forms/sf9/sections/2"):
        pdf = client.get(path, headers=adviser)
        assert pdf.status_code == 200
        age_text = []

        def find_age(text, _matrix, position, _font, _size):
            x, y = position[4:]
            if 260 < x < 272 and abs(y - 435.43) < 0.1 and text.strip():
                age_text.append(text.strip())

        PdfReader(BytesIO(pdf.content)).pages[0].extract_text(visitor_text=find_age)
        assert age_text == ([] if expected is None else [str(expected)])


def test_form_routes_enforce_scope_and_use_locked_history(api):
    client, engine = api
    registrar = {"X-Test-Staff": "1"}
    adviser = {"X-Test-Staff": "2"}
    outsider = {"X-Test-Staff": "3"}
    sf9 = layout("student.name", "school_year", "subjects_by_key.science.term_grades.1")
    sf10 = layout("student.full_name", "history.0.school_year", "history_by_grade_level.7.subjects_by_key.science.final_grade")

    assert client.get("/api/forms/templates").status_code == 401
    assert upload(client, "sf9", 2, sf9).status_code == 403
    assert upload(client, "sf9", 1, sf9).status_code == 200
    assert upload(client, "sf10", 1, sf10).status_code == 200
    assert upload(client, "sf9", 1, sf9, b"not a PDF").status_code == 422
    engine.dispose()
    status = client.get("/api/forms/templates", headers=adviser).json()
    assert status["sf9"]["configured"] and status["sf9"]["updated_at"] and status["sf10"]["page_count"] == 1

    assert client.get("/api/forms/sf9/2", headers=outsider).status_code == 404
    assert client.get("/api/forms/sf9/sections/2", headers=outsider).status_code == 404
    current = client.get("/api/forms/sf9/2", headers=adviser)
    assert current.headers["content-disposition"] == 'attachment; filename="SMART-SF9.pdf"'
    assert current.headers["cache-control"] == "no-store"
    assert pdf_text(current.content) == ["Synthetic page 1\nSynthetic Learner\n2025-2026\n84\n"]
    assert client.get("/api/forms/sf9/sections/2", headers=adviser).status_code == 200

    sf10_path = "/api/forms/sf10/000000000001"
    sf10_batch = "/api/forms/sf10/sections/2"
    denied = client.get(sf10_path, headers=adviser)
    assert denied.status_code == 404
    assert denied.json() == client.get("/api/forms/sf10/012345678901", headers=adviser).json()
    assert client.get(sf10_batch, headers=adviser).status_code == 409
    assert client.get(sf10_batch, headers=outsider).status_code == 404
    assert client.post("/api/enrollments/2/lock", headers=adviser).status_code == 403
    history = client.get("/api/forms/sf10/000000000001", headers=registrar)
    assert history.headers["content-disposition"] == 'attachment; filename="SMART-SF10-JHS.pdf"'
    assert pdf_text(history.content) == ["Synthetic page 1\nSynthetic Learner\n2024-2025\n92\n"]
    assert pdf_text(client.get(sf10_batch, headers=registrar).content) == pdf_text(history.content)
    assert pdf_text(client.get(sf10_path, headers=outsider).content) == pdf_text(history.content)

    with Session(engine) as db:
        db.get(academic.Enrollment, 2).locked = True
        db.commit()
    scoped = client.get(sf10_path, headers=adviser)
    assert scoped.status_code == 200 and pdf_text(scoped.content) == ["Synthetic page 1\nSynthetic Learner\n2025-2026\n"]
    assert pdf_text(client.get(sf10_batch, headers=adviser).content) == pdf_text(scoped.content)
