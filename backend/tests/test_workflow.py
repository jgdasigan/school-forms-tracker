import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pypdf import PdfReader
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import auth, main
from app.db import get_db

PASSWORD = "Only-for-RAPID-test-2026"
REGISTRAR = "registrar@example.com"
ADVISER = "adviser@example.com"


@pytest.fixture
def client(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'rapid.db'}")
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(auth, "engine", engine)
    monkeypatch.setenv("RAPID_REGISTRAR_EMAIL", REGISTRAR)
    monkeypatch.setenv("RAPID_REGISTRAR_PASSWORD", PASSWORD)

    def database():
        with Session(engine) as session:
            yield session

    main.app.dependency_overrides[get_db] = database
    try:
        with TestClient(main.app, base_url="http://testserver/api/") as test_client:
            yield test_client
    finally:
        main.app.dependency_overrides.pop(get_db)
        engine.dispose()


def signed_in(client, email):
    response = client.post("auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def post(client, route, headers, **values):
    response = client.post(route, headers=headers, json=values)
    assert response.status_code in {200, 201}, response.text
    return response.json()


def test_authenticated_workflow_from_masterlist_to_sf10_release(client):
    registrar = signed_in(client, REGISTRAR)
    adviser_id = post(
        client, "staff", registrar, email=ADVISER, password=PASSWORD, name="Test Adviser", role="adviser",
    )["id"]
    adviser = signed_in(client, ADVISER)
    year = post(client, "years", registrar, name="2026-2027", active=True)
    section = post(client, "sections", registrar, year_id=year["id"], name="Demo", grade_level=7, adviser_id=adviser_id)
    lrn = "012345678901"
    workbook = Workbook()
    workbook.active.append(["lrn", "full_name", "start_term"])
    workbook.active.append([lrn, "Demo Learner", 3])
    workbook_data = BytesIO()
    workbook.save(workbook_data)
    workbook.close()
    response = client.post(
        f"sections/{section['id']}/masterlist", headers=adviser,
        files={"file": ("masterlist.xlsx", workbook_data.getvalue())},
    )
    assert response.status_code == 200, response.text
    enrollment = client.get(f"sections/{section['id']}/students", headers=adviser).json()[0]["id"]
    assert client.put(f"enrollments/{enrollment}/terms/3", headers=adviser, json={
        "grades": [{"subject": "Science", "grade": 87}],
        "attendance": {"school_days": 51, "days_present": 48},
        "monthly_attendance": [{"month": 2, "school_days": 20, "days_present": 17}],
    }).status_code == 200
    locked = post(client, f"enrollments/{enrollment}/lock", registrar, finals=[{"subject": "Science", "grade": 89}])
    assert locked["locked"] and locked["general_average"] == 89
    assert client.put(f"enrollments/{enrollment}/terms/3", headers=adviser, json={}).status_code == 409

    blank = BytesIO()
    pdf = canvas.Canvas(blank)
    pdf.drawString(34, 760, "Synthetic integration test worksheet")
    pdf.save()
    mapping = {"fields": [
        {"page": 1, "path": "student.full_name", "x": 50, "y": 120},
        {"page": 1, "path": "history_by_grade_level.7.subjects_by_key.science.final_grade", "x": 50, "y": 145},
        {"page": 1, "path": "history_by_grade_level.7.attendance_by_month.2.days_present", "x": 50, "y": 170},
    ]}
    configured = client.post("forms/templates/sf10", headers=registrar,
                             files={"template": ("blank.pdf", blank.getvalue(), "application/pdf")},
                             data={"mapping": json.dumps(mapping)})
    assert configured.status_code == 200, configured.text

    intake = {
        "lrn": lrn, "full_name": "Demo Learner", "last_school_year": "2026-2027",
        "purpose": "Transfer record", "receiving_school": "Another School",
    }
    receipt = post(client, "public/requests", {}, **intake)
    assert set(receipt) == {"ticket", "status"}
    assert client.get("requests").status_code == 401
    assert client.get("requests", headers=adviser).status_code == 403
    assert client.get("release-audit").status_code == 401
    assert client.get("release-audit", headers=adviser).status_code == 403
    assert client.get("release-audit", headers=registrar).json() == []
    item = client.get("requests?status=Pending&q=Demo", headers=registrar).json()[0]
    request_path = f"requests/{item['id']}"
    assert client.get(f"{request_path}/pdf", headers=adviser).status_code == 403
    result = client.get(f"{request_path}/pdf", headers=registrar)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    text = PdfReader(BytesIO(result.content)).pages[0].extract_text()
    assert {"Demo Learner", "89", "17"}.issubset(text.splitlines())
    batch = client.get(f"forms/sf10/sections/{section['id']}", headers=registrar)
    assert batch.status_code == 200 and len(PdfReader(BytesIO(batch.content)).pages) == 1

    assert client.patch(request_path, headers=registrar, json={"status": "Released"}).status_code == 409
    for status in ("Processing", "On Hold", "Processing", "Ready for Release"):
        assert client.patch(request_path, headers=registrar, json={"status": status}).status_code == 200
    assert client.patch(request_path, headers=registrar, json={"status": "Released"}).status_code == 422
    payload = {"status": "Released", "recipient": "Receiving Registrar"}
    released = client.patch(request_path, headers=registrar, json=payload).json()
    assert released["status"] == "Released"
    assert released["releasing_staff"] == "School Registrar" and released["released_at"].endswith("+00:00")
    assert released["recipient"] == payload["recipient"]
    assert client.patch(request_path, headers=registrar, json=payload).status_code == 200
    history = client.get(f"{request_path}/history", headers=registrar).json()
    assert sum(entry["status"] == "Released" for entry in history) == 1

    unmatched = post(client, "public/requests", {}, **(intake | {"full_name": "Different Learner"}))
    duplicate = client.get(f"requests?q={unmatched['ticket']}", headers=registrar).json()[0]
    assert client.get(f"requests/{duplicate['id']}/pdf", headers=registrar).status_code == 409
    assert client.get("release-audit?limit=1", headers=registrar).json() == [{
        field: released[field] for field in ("id", "released_at", "releasing_staff", "recipient")
    }]
    assert client.get("release-audit?offset=1", headers=registrar).json() == []
    assert client.post("auth/logout", headers=registrar).status_code == 204
    assert client.get("auth/me", headers=registrar).status_code == 401


def test_invalid_intake_never_echoes_submitted_values(client):
    response = client.post("public/requests", json={"lrn": "not-a-public-value"})
    assert response.status_code == 422
    assert "not-a-public-value" not in response.text
