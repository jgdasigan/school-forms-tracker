import json
from datetime import date, datetime, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pypdf import PdfReader
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from app import academic, auth, forms, main, release_mail, releases
from app.db import ensure_columns, get_db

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
    monkeypatch.setenv("RAPID_REGISTRAR_NAME", "School Registrar")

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


def add_learner(lrn="012345678901", full_name="Demo Learner"):
    with Session(main.engine) as db:
        db.add(academic.Student(lrn=lrn, full_name=full_name))
        db.commit()


def test_adviser_creation_can_assign_an_unassigned_section(client):
    registrar = signed_in(client, REGISTRAR)
    year = post(client, "years", registrar, name="2026-2027", active=True)
    section = post(client, "sections", registrar, year_id=year["id"], name="Demo", grade_level=7)
    account = post(
        client, "staff", registrar, name="Test Adviser", email=ADVISER, password=PASSWORD,
        role="adviser", section_id=section["id"],
    )
    adviser = signed_in(client, ADVISER)
    sections = client.get("sections", headers=adviser).json()
    assert [(entry["id"], entry["adviser_id"]) for entry in sections] == [(section["id"], account["id"])]

    next_account = {"name": "Next Staff", "email": "next@example.com", "password": PASSWORD}
    for role, section_id, expected in (
        ("adviser", section["id"], 409),
        ("adviser", section["id"] + 1, 409),
        ("registrar", section["id"], 409),
    ):
        failure = client.post("staff", headers=registrar, json={**next_account, "role": role, "section_id": section_id})
        assert failure.status_code == expected

    forbidden = client.post("staff", headers=adviser, json={**next_account, "role": "adviser"})
    assert forbidden.status_code == 403
    assert forbidden.json()["detail"] == "Administrator access is required."
    unassigned = post(client, "staff", registrar, **next_account, role="adviser")
    assert unassigned["email"] == next_account["email"]
    assert client.get("sections", headers=signed_in(client, unassigned["email"])).json() == []
    assert client.get("sections", headers=registrar).json()[0]["adviser_id"] == account["id"]


@pytest.mark.parametrize(("role", "directory_status"), [("adviser", 403), ("registrar", 200)])
def test_local_staff_invitation_stays_active_after_first_sign_in_and_logout(client, role, directory_status):
    registrar = signed_in(client, REGISTRAR)
    year = post(client, "years", registrar, name="2026-2027", active=True)
    section = post(client, "sections", registrar, year_id=year["id"], name="Demo", grade_level=7)
    invitation = post(client, "staff/invitations", registrar,
        first_name="Test", last_name="Staff", email=ADVISER, role=role, section_id=section["id"],
    )
    assert invitation["invitation_sent"] is False
    directory = client.get("staff/directory", headers=registrar).json()
    person = next(person for person in directory if person["email"] == ADVISER)
    assert person["name"] == "Test Staff" and person["role"] == role and person["status"] == "pending" and not person["can_resend"]
    assert person["sections"] == [{key: section[key] for key in ("id", "year_id", "name", "grade_level")}]

    login = client.post("auth/login", json={"email": ADVISER, "password": invitation["local_password"]})
    assert login.status_code == 200
    staff_headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("staff/directory", headers=staff_headers).status_code == directory_status
    assert client.post("auth/logout", headers=staff_headers).status_code == 204
    directory = client.get("staff/directory", headers=registrar).json()
    assert next(person for person in directory if person["email"] == ADVISER)["status"] == "active"


def test_delete_staff_removes_access_without_losing_records_or_audit_identity(client):
    registrar = signed_in(client, REGISTRAR)
    year = post(client, "years", registrar, name="2026-2027", active=True)
    section = post(client, "sections", registrar, year_id=year["id"], name="Demo", grade_level=7)
    account = post(client, "staff", registrar, name="Test Adviser", email=ADVISER, password=PASSWORD,
                   role="adviser", section_id=section["id"])
    adviser = signed_in(client, ADVISER)
    admin_id = client.get("auth/me", headers=registrar).json()["id"]
    assert client.delete(f"staff/{admin_id}", headers=registrar).status_code == 409
    assert client.delete(f"staff/{account['id']}", headers=adviser).status_code == 403
    assert client.delete(f"staff/{account['id']}").status_code == 401
    assert client.delete(f"staff/{account['id']}", headers=registrar).status_code == 204
    assert client.get("auth/me", headers=adviser).status_code == 401
    assert client.post("auth/login", json={"email": ADVISER, "password": PASSWORD}).status_code == 401
    assert client.get("sections", headers=registrar).json()[0]["adviser_id"] is None
    assert account["id"] not in {person["id"] for person in client.get("staff/directory", headers=registrar).json()}
    with Session(main.engine) as db:
        assert db.get(auth.User, account["id"]).name == "Test Adviser"

    replacement = post(client, "staff", registrar, name="New Adviser", email=ADVISER, password=PASSWORD, role="adviser")
    assert replacement["id"] != account["id"]
    assert client.get("auth/me", headers=signed_in(client, ADVISER)).json()["id"] == replacement["id"]
    assert client.get("auth/me", headers=adviser).status_code == 401


def test_authenticated_workflow_from_masterlist_to_sf10_release(client, monkeypatch):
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
    intake = {
        "lrn": lrn, "requester_name": "Records Clerk", "last_school_year": "2026-2027",
        "purpose": "Transfer record", "receiving_school": "Another School",
    }
    receipt = post(client, "public/requests", {}, **intake)
    assert set(receipt) == {"ticket", "status"}
    prefix, suffix = receipt["ticket"].split("-")
    assert (len(prefix), len(suffix)) == (3, 5)
    assert prefix != "RPD" and set(prefix + suffix) <= set(releases.REFERENCE_ALPHABET)
    lookup = client.post("public/requests/status", json={"ticket": f" {receipt['ticket'].lower()} "})
    assert lookup.status_code == 200
    assert lookup.headers["cache-control"] == "no-store"
    unknown = client.post("public/requests/status", json={"ticket": "RPD-00000000000000"})
    assert unknown.status_code == 404 and "RPD-00000000000000" not in unknown.text
    assert client.get("requests").status_code == 401
    assert client.get("requests", headers=adviser).status_code == 403
    assert client.get("release-audit").status_code == 401
    assert client.get("release-audit", headers=adviser).status_code == 403
    assert client.get("release-audit", headers=registrar).json() == []
    item = client.get("requests?status=Pending&q=Demo", headers=registrar).json()[0]
    assert item["full_name"] == "Demo Learner" and item["requester_name"] == "Records Clerk"
    assert lookup.json() == {
        **receipt, "created_at": item["created_at"], "released_at": None,
        "lrn_last_four": "8901", "masked_student_name": None, "masked_requester_name": "R••• C•••",
        "last_updated_at": item["created_at"], "pdf_available": False,
    }
    request_path = f"requests/{item['id']}"
    assert client.get(f"{request_path}/pdf", headers=adviser).status_code == 403
    delivery_path = f"{request_path}/delivery"
    assert client.get(delivery_path, headers=adviser).status_code == 403
    assert client.post(delivery_path, headers=registrar).status_code == 409
    assert client.post("public/requests/pdf", json={"ticket": receipt["ticket"], "access_code": "wrong"}).status_code == 404
    for path in (f"{request_path}/pdf", f"forms/sf10/{lrn}"):
        unavailable = client.get(path, headers=registrar)
        assert unavailable.status_code == 404
        assert unavailable.json()["detail"] == {
            "code": "sf10_no_locked_history",
            "message": "No locked academic history is available for this learner.",
            "enrollment_id": enrollment,
        }

    locked = post(client, f"enrollments/{enrollment}/lock", registrar, finals=[{"subject": "Science", "grade": 89}])
    assert locked["locked"] and locked["general_average"] == 89
    assert client.put(f"enrollments/{enrollment}/terms/3", headers=adviser, json={}).status_code == 409
    default_form = client.get(f"{request_path}/pdf", headers=registrar)
    assert default_form.status_code == 200, default_form.text
    default_pdf = PdfReader(BytesIO(default_form.content))
    assert default_pdf.page_layout == "/OneColumn"
    default_pages = default_pdf.pages
    assert len(default_pages) == 2 and all("Demo Learner" in page.extract_text() for page in default_pages)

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
    assert client.get(f"{request_path}/release-readiness", headers=registrar).status_code == 204
    assert client.patch(request_path, headers=registrar, json={"status": "Released"}).status_code == 422
    payload = {"status": "Released", "recipient": "Receiving Registrar", "recipient_contact": "records@Example.com",
               "description": "Released to the receiving school."}
    assert client.patch(request_path, headers=registrar, json={**payload, "recipient_contact": None}).status_code == 422
    for invalid_contact in ("records@", "123", "alphabetic", "1234567890123456"):
        invalid = client.patch(request_path, headers=registrar, json={**payload, "recipient_contact": invalid_contact})
        assert invalid.status_code == 422 and invalid_contact not in invalid.text
    released = client.patch(request_path, headers=registrar, json=payload).json()
    assert released["status"] == "Released"
    assert released["releasing_staff"] == "School Registrar" and released["released_at"].endswith("+00:00")
    assert released["recipient"] == payload["recipient"]
    release_event = client.get(f"{request_path}/history", headers=registrar).json()[-1]
    assert release_event["description"] == payload["description"]
    assert client.delete(f"{request_path}/history/{release_event['id']}", headers=registrar).status_code == 409
    assert client.patch(request_path, headers=registrar, json=payload).status_code == 200
    assert client.patch(request_path, headers=registrar, json={**payload, "recipient_contact": "+63 917 123 4567"}).status_code == 409
    assert post(client, "public/requests/status", {}, ticket=receipt["ticket"]) == {
        **{key: released[key] for key in ("ticket", "status", "created_at", "released_at")},
        "lrn_last_four": "8901", "masked_student_name": None, "masked_requester_name": "R••• C•••",
        "last_updated_at": released["released_at"], "pdf_available": True,
    }
    assert client.get(delivery_path).status_code == 401
    assert client.post(delivery_path, headers=adviser).status_code == 403
    assert client.post("public/requests/pdf", json={"ticket": receipt["ticket"]}).status_code == 422
    code = client.get(delivery_path, headers=registrar).json()["access_code"]
    audit_pdf_path = f"release-audit/{item['id']}/pdf"
    assert client.get(audit_pdf_path).status_code == 401
    assert client.get(audit_pdf_path, headers=adviser).status_code == 403
    assert client.post(delivery_path, headers=registrar).json() == {"access_code": code}
    for ticket, candidate in ((receipt["ticket"], "wrong"), (receipt["ticket"], "é"), ("000-00000", code)):
        denied = client.post("public/requests/pdf", json={"ticket": ticket, "access_code": candidate})
        assert denied.status_code == 404 and denied.headers["cache-control"] == "no-store"
    with monkeypatch.context() as patch:
        def must_use_saved_pdf(*args, **kwargs):
            pytest.fail("Released downloads must not regenerate an SF10.")

        patch.setattr(forms, "sf10_document", must_use_saved_pdf)
        downloaded = client.post("public/requests/pdf", json={"ticket": receipt["ticket"].lower(), "access_code": f" {code} "})
        assert downloaded.status_code == 200 and downloaded.headers["content-type"] == "application/pdf"
        assert downloaded.headers["cache-control"] == "no-store"
        assert downloaded.headers["content-disposition"] == f'attachment; filename="SF10-{receipt["ticket"]}.pdf"'
        assert downloaded.content == client.get(f"{request_path}/pdf", headers=registrar).content
        audited = client.get(audit_pdf_path, headers=registrar)
        assert audited.status_code == 200 and audited.content == downloaded.content
        assert audited.headers["cache-control"] == "no-store"
        assert PdfReader(BytesIO(downloaded.content)).pages[0].extract_text() == text

    # Older release records have an audit event but no saved PDF or code.
    with Session(main.engine) as db:
        db.delete(db.get(releases.ReleasedDocument, item["id"]))
        db.commit()
    assert client.get(delivery_path, headers=registrar).json() is None
    assert not post(client, "public/requests/status", {}, ticket=receipt["ticket"])["pdf_available"]
    assert client.get("release-audit", headers=registrar).json()[0]["pdf_available"] is False
    assert client.get(audit_pdf_path, headers=registrar).status_code == 404
    published = client.post(delivery_path, headers=registrar)
    assert published.status_code == 200 and published.json()["access_code"] != code
    assert post(client, "public/requests/status", {}, ticket=receipt["ticket"])["pdf_available"]
    history = client.get(f"{request_path}/history", headers=registrar).json()
    assert sum(entry["status"] == "Released" for entry in history) == 1

    unmatched = post(client, "public/requests", {}, **intake)
    duplicate = client.get(f"requests?q={unmatched['ticket']}", headers=registrar).json()[0]
    with Session(main.engine) as db:
        legacy_request = db.get(releases.ReleaseRequest, duplicate["id"])
        legacy_request.requester_name = None
        legacy_request.full_name = "Different Learner"
        db.commit()
    duplicate_path = f"requests/{duplicate['id']}"
    assert client.get(f"{duplicate_path}/pdf", headers=registrar).status_code == 409
    for status in ("Processing", "Ready for Release"):
        assert client.patch(duplicate_path, headers=registrar, json={"status": status}).status_code == 200
    assert client.patch(duplicate_path, headers=registrar, json=payload).status_code == 409
    refused = post(client, "public/requests/status", {}, ticket=unmatched["ticket"])
    assert refused["status"] == "Ready for Release" and not refused["pdf_available"]
    assert client.get("release-audit?limit=1", headers=registrar).json() == [{
        **{field: released[field] for field in ("id", "ticket", "released_at", "releasing_staff", "recipient")},
        "recipient_contact": "records@example.com", "pdf_available": True,
    }]
    assert client.get("release-audit?offset=1", headers=registrar).json() == []
    assert released["id"] not in {
        row["id"] for row in client.get("requests?include_released=false", headers=registrar).json()
    }
    assert client.get(f"requests/{released['id']}", headers=registrar).json()["status"] == "Released"
    assert client.post("auth/logout", headers=registrar).status_code == 204
    assert client.get("auth/me", headers=registrar).status_code == 401


def test_release_requires_locked_grades_for_the_requested_school_year(client):
    registrar = signed_in(client, REGISTRAR)
    lrn = "012345678901"
    previous_year = post(client, "years", registrar, name="2025-2026")
    current_year = post(client, "years", registrar, name="2026-2027", active=True)
    previous_section = post(client, "sections", registrar, year_id=previous_year["id"], name="Demo", grade_level=7)
    current_section = post(client, "sections", registrar, year_id=current_year["id"], name="Demo", grade_level=8)
    with Session(main.engine) as db:
        db.add(academic.Student(lrn=lrn, full_name="Demo Learner"))
        db.flush()
        db.add(academic.Enrollment(lrn=lrn, year_id=previous_year["id"], section_id=previous_section["id"], locked=True))
        db.commit()
    request = post(
        client, "requests", registrar, lrn=lrn, requester_name="Receiving Registrar", last_school_year=current_year["name"],
        purpose="Transfer record", receiving_school="Another School", source="Walk-in",
    )
    with Session(main.engine) as db:
        db.get(academic.Student, lrn).full_name = "Demo Learner Corrected"
        db.commit()
    path = f"requests/{request['id']}"
    readiness = f"{path}/release-readiness"
    assert client.get(readiness).status_code == 401
    assert client.get(readiness, headers=registrar).status_code == 409
    for status in ("Processing", "Ready for Release"):
        assert client.patch(path, headers=registrar, json={"status": status}).status_code == 200

    payload = {"status": "Released", "recipient": "Receiving Registrar", "recipient_contact": "+63 917 123 4567"}

    def assert_blocked(enrollment_id):
        check = client.get(readiness, headers=registrar)
        attempt = client.patch(path, headers=registrar, json=payload)
        assert check.status_code == attempt.status_code == 409
        assert check.json() == attempt.json()
        assert check.json()["detail"]["code"] == "sf10_request_grades_not_locked"
        assert check.json()["detail"]["enrollment_id"] == enrollment_id
        assert current_year["name"] in check.json()["detail"]["message"]

    assert client.get(f"{path}/pdf", headers=registrar).status_code == 200
    assert_blocked(None)
    with Session(main.engine) as db:
        current = academic.Enrollment(lrn=lrn, year_id=current_year["id"], section_id=current_section["id"])
        db.add(current)
        db.flush()
        enrollment_id = current.id
        db.commit()
    assert_blocked(enrollment_id)
    assert client.get(f"{path}/delivery", headers=registrar).json() is None
    status = post(client, "public/requests/status", {}, ticket=request["ticket"])
    assert status["status"] == "Ready for Release" and not status["pdf_available"]
    assert client.get("release-audit", headers=registrar).json() == []

    post(client, f"enrollments/{enrollment_id}/lock", registrar, finals=[{"subject": "Science", "grade": 89}])
    assert client.get(readiness, headers=registrar).status_code == 204
    released = client.patch(path, headers=registrar, json=payload)
    assert released.status_code == 200 and released.json()["status"] == "Released"
    assert client.get("release-audit", headers=registrar).json()[0]["recipient_contact"] == payload["recipient_contact"]


def test_column_upgrades_preserve_older_releases_and_events(client):
    with main.engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE release_requests DROP COLUMN recipient_contact")
        connection.exec_driver_sql("ALTER TABLE release_requests DROP COLUMN requester_name")
        connection.exec_driver_sql("ALTER TABLE release_events DROP COLUMN description")
        connection.exec_driver_sql(
            "INSERT INTO release_requests "
            "(ticket, lrn, full_name, level_requested, last_school_year, purpose, receiving_school, source, status, "
            "created_at, released_at, recipient) VALUES "
            "('OLD-12345', '012345678901', 'Demo Learner', 'JHS', '2025-2026', 'Transfer record', "
            "'Another School', 'Walk-in', 'Released', '2026-02-28 00:00:00', '2026-03-01 00:00:00', 'School Office')"
        )
        connection.exec_driver_sql(
            "INSERT INTO release_events (request_id, status, created_at) "
            "SELECT id, 'Released', released_at FROM release_requests WHERE ticket = 'OLD-12345'"
        )
    for _ in range(2):
        ensure_columns(main.engine, releases.ReleaseRequest.__table__, ("recipient_contact", "requester_name"))
        ensure_columns(main.engine, releases.ReleaseEvent.__table__, ("description",))
    assert {"recipient_contact", "requester_name"} <= {
        column["name"] for column in inspect(main.engine).get_columns("release_requests")
    }
    registrar = signed_in(client, REGISTRAR)
    audit = client.get("release-audit", headers=registrar).json()
    assert len(audit) == 1
    assert audit[0]["recipient"] == "School Office" and audit[0]["recipient_contact"] is None
    assert audit[0]["pdf_available"] is False
    legacy = client.get("requests", headers=registrar).json()[0]
    assert legacy["requester_name"] is None and legacy["full_name"] == "Demo Learner"
    assert legacy["created_at"] < legacy["last_updated_at"] == legacy["released_at"]
    legacy_event = client.get(f"requests/{legacy['id']}/history", headers=registrar).json()[0]
    assert legacy_event["status"] == "Released" and legacy_event["description"] is None


def test_invalid_intake_never_echoes_submitted_values(client):
    response = client.post("public/requests", json={"lrn": "not-a-public-value"})
    assert response.status_code == 422
    assert "not-a-public-value" not in response.text


def test_public_lookup_masks_short_name_parts_for_legacy_requests(client):
    add_learner("123456789012", "Éva   J.   Dela-Cruz  李")
    receipt = post(
        client, "public/requests", {}, lrn="123456789012", requester_name="Records Clerk",
        last_school_year="2026-2027", purpose="Transfer record", receiving_school="Another School",
    )
    with Session(main.engine) as db:
        legacy_request = db.scalars(select(releases.ReleaseRequest).where(releases.ReleaseRequest.ticket == receipt["ticket"])).one()
        legacy_request.requester_name = None
        db.commit()
    details = post(client, "public/requests/status", {}, ticket=receipt["ticket"])
    assert details["masked_student_name"] == "É••• ••• D••• •••"
    assert details["masked_requester_name"] is None
    assert "full_name" not in details and "lrn" not in details


def test_release_audit_search_and_date_range_use_manila_dates_before_paging(client):
    registrar = signed_in(client, REGISTRAR)
    lrn = "012345678901"
    add_learner(lrn)
    ids = []
    for day, recipient in ((1, "School Office"), (2, "School Office"), (2, "Records Clerk")):
        entry = post(client, "requests", registrar, lrn=lrn, requester_name=recipient, last_school_year="2026-2027",
                     purpose="Transfer record", receiving_school="Another School", source="Walk-in")
        ids.append(entry["id"])
        with Session(main.engine) as db:
            request = db.get(releases.ReleaseRequest, entry["id"])
            request.status = "Released"
            request.released_at = datetime(2026, 3, day, 16, tzinfo=timezone.utc)
            request.recipient = recipient
            db.commit()
    assert ids == sorted(set(ids))
    day_two = "release-audit?start=2026-03-02&end=2026-03-02"
    response = client.get(f"{day_two}&q=school&limit=1", headers=registrar)
    assert response.status_code == 200 and [row["id"] for row in response.json()] == ids[:1]
    assert client.get(f"{day_two}&q=%25", headers=registrar).json() == []
    assert client.get("release-audit?start=2026-03-03&end=2026-03-02", headers=registrar).status_code == 422


def test_sf10_lrn_check_returns_only_a_match_and_does_not_create_requests(client):
    lrn = "012345678901"
    route = "public/requests/lrn-check"
    assert post(client, route, {}, lrn=lrn) == {"matched": False}
    add_learner(lrn)
    assert post(client, route, {}, lrn=lrn) == {"matched": True}
    invalid = client.post(route, json={"lrn": "not-an-lrn"})
    assert invalid.status_code == 422 and "not-an-lrn" not in invalid.text
    registrar = signed_in(client, REGISTRAR)
    assert client.get("requests", headers=registrar).json() == []


@pytest.mark.parametrize("source", ["Online", "Walk-in", "Letter"])
def test_sf10_intake_requires_a_matching_lrn_and_uses_the_masterlist_name(client, source):
    registrar = signed_in(client, REGISTRAR)
    lrn = "012345678901"
    data = {
        "lrn": lrn, "requester_name": "  Records Clerk  ", "last_school_year": "2026-2027",
        "purpose": "Transfer record", "receiving_school": "Another School",
    }
    if source == "Online":
        route, headers = "public/requests", {}
    else:
        route, headers = "requests", registrar
        data["source"] = source

    unmatched = client.post(route, headers=headers, json=data)
    assert unmatched.status_code == 422 and unmatched.json()["detail"]["code"] == "sf10_lrn_not_found"
    assert lrn not in unmatched.text and "ticket" not in unmatched.json()
    assert client.get("requests", headers=registrar).json() == []

    add_learner(lrn, "Learner From Masterlist")
    saved = post(client, route, headers, **data, full_name="Untrusted submitted name")
    item, = client.get("requests", headers=registrar).json()
    assert item["ticket"] == saved["ticket"] and item["lrn"] == lrn and item["source"] == source
    assert item["full_name"] == "Learner From Masterlist" and item["requester_name"] == "Records Clerk"
    if source == "Online":
        assert set(saved) == {"ticket", "status"}
    details = post(client, "public/requests/status", {}, ticket=saved["ticket"])
    assert details["masked_student_name"] is None and "requester_name" not in details
    assert details["masked_requester_name"] == "R••• C•••"


def test_sf10_queue_sorts_submissions_before_pagination(client):
    registrar = signed_in(client, REGISTRAR)
    add_learner(full_name="Queue Learner")
    intake = {
        "lrn": "012345678901", "last_school_year": "2026-2027", "purpose": "Transfer record",
        "receiving_school": "Another School", "source": "Walk-in",
    }
    submissions = [post(client, "requests", registrar, requester_name=name, **intake)
                   for name in ("Queue later", "Queue first", "Queue second")]
    assert all(item["last_updated_at"] == item["created_at"] for item in submissions)
    ids = [item["id"] for item in submissions]
    later, first, second = ids
    with Session(main.engine) as db:
        for request_id, hour in zip(ids, (10, 9, 9), strict=True):
            db.get(releases.ReleaseRequest, request_id).created_at = datetime(2026, 12, 16, hour, tzinfo=timezone.utc)
        db.commit()

    def queue_ids(**params):
        response = client.get("requests", headers=registrar, params=params)
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()]

    filters = {"q": "Queue", "status": "Pending", "order": "oldest", "limit": 2}
    assert queue_ids(**filters) == [first, second]
    assert queue_ids(**filters, offset=2) == [later]
    assert queue_ids() == [later, second, first]

    updated = client.patch(f"requests/{first}", headers=registrar, json={"status": "Processing"})
    assert updated.status_code == 200, updated.text
    event_time = client.get(f"requests/{first}/history", headers=registrar).json()[-1]["created_at"]
    assert updated.json()["last_updated_at"] == event_time
    same_status = client.patch(f"requests/{first}", headers=registrar, json={"status": "Processing"})
    assert same_status.status_code == 200 and same_status.json()["last_updated_at"] == event_time

    sorted_queue = client.get("requests?order=oldest", headers=registrar).json()
    assert [item["id"] for item in sorted_queue] == [first, second, later]
    assert sorted_queue[0]["last_updated_at"] == event_time


def test_registrar_can_manage_sf10_timeline_descriptions_and_entries(client):
    registrar = signed_in(client, REGISTRAR)
    post(client, "staff", registrar, email=ADVISER, password=PASSWORD, name="Test Adviser", role="adviser")
    adviser = signed_in(client, ADVISER)
    add_learner(full_name="Timeline Learner")
    intake = {
        "lrn": "012345678901", "requester_name": "Records Clerk", "last_school_year": "2026-2027",
        "purpose": "Transfer record", "receiving_school": "Another School", "source": "Walk-in",
    }
    request = post(client, "requests", registrar, **intake)
    other = post(client, "requests", registrar, **intake)
    path = f"requests/{request['id']}"
    assert set(request["allowed_statuses"]) == {"Processing", "On Hold"}
    for status, description in (
        ("On Hold", "  Waiting for records.  "), ("Processing", "  Verified the request.\nReady for review.  "),
        ("Ready for Release", "Ready for pickup."),
    ):
        response = client.patch(path, headers=registrar, json={"status": status, "description": description})
        assert response.status_code == 200, response.text

    pending, hold, processing, ready = client.get(f"{path}/history", headers=registrar).json()
    assert pending["description"] is None
    assert processing["description"] == "Verified the request.\nReady for review."
    processing_path = f"{path}/history/{processing['id']}"
    assert client.patch(processing_path, json={"description": "Not authorized"}).status_code == 401
    assert client.delete(processing_path, headers=adviser).status_code == 403
    other_path = f"requests/{other['id']}/history/{processing['id']}"
    assert client.patch(other_path, headers=registrar, json={"description": "Wrong request"}).status_code == 404
    assert client.delete(other_path, headers=registrar).status_code == 404
    assert client.patch(processing_path, headers=registrar, json={"description": "x" * 1001}).status_code == 422
    edited = client.patch(processing_path, headers=registrar, json={"description": "Note corrected."})
    assert edited.status_code == 200 and edited.json() == {**processing, "description": "Note corrected."}
    cleared = client.patch(processing_path, headers=registrar, json={"description": "  "})
    assert cleared.status_code == 200 and cleared.json()["description"] is None

    assert client.delete(f"{path}/history/{pending['id']}", headers=registrar).status_code == 409
    removed = client.delete(f"{path}/history/{hold['id']}", headers=registrar)
    assert removed.status_code == 200 and removed.json()["status"] == "Ready for Release"
    reverted = client.delete(f"{path}/history/{ready['id']}", headers=registrar)
    assert reverted.status_code == 200 and reverted.json()["status"] == "Processing"
    assert [event["id"] for event in client.get(f"{path}/history", headers=registrar).json()] == [pending["id"], processing["id"]]


def test_sf10_rejection_is_a_terminal_alternative_to_ready_for_release(client):
    registrar = signed_in(client, REGISTRAR)
    add_learner()
    receipt = post(
        client, "public/requests", {}, lrn="012345678901", requester_name="Records Clerk",
        last_school_year="2026-2027", purpose="Transfer record", receiving_school="Another School",
    )
    request, = client.get("requests", headers=registrar).json()
    path = f"requests/{request['id']}"
    rejection = {"status": "Rejected", "description": "Request details could not be verified."}

    assert client.patch(path, headers=registrar, json=rejection).status_code == 409
    processing = client.patch(path, headers=registrar, json={"status": "Processing"})
    assert processing.status_code == 200
    assert set(processing.json()["allowed_statuses"]) == {"Ready for Release", "On Hold", "Rejected"}
    rejected = client.patch(path, headers=registrar, json=rejection)
    assert rejected.status_code == 200 and rejected.json()["allowed_statuses"] == []
    assert client.patch(path, headers=registrar, json={"status": "Released"}).status_code == 409
    assert client.patch(path, headers=registrar, json={"status": "Processing"}).status_code == 409

    history = client.get(f"{path}/history", headers=registrar).json()
    assert [event["status"] for event in history] == ["Pending", "Processing", "Rejected"]
    assert history[-1]["description"] == rejection["description"]
    queue = client.get("requests", headers=registrar, params={"status": "Rejected"})
    assert queue.status_code == 200 and [row["id"] for row in queue.json()] == [request["id"]]
    details = post(client, "public/requests/status", {}, ticket=receipt["ticket"])
    assert details["status"] == "Rejected" and not details["pdf_available"] and details["released_at"] is None
    assert "description" not in details

    reverted = client.delete(f"{path}/history/{history[-1]['id']}", headers=registrar)
    assert reverted.status_code == 200 and reverted.json()["status"] == "Processing"


def test_short_sf10_references_retry_collisions_and_accept_legacy_references(client, monkeypatch):
    add_learner()
    intake = {
        "lrn": "012345678901", "requester_name": "Records Clerk", "last_school_year": "2026-2027",
        "purpose": "Transfer record", "receiving_school": "Another School",
    }
    legacy = "RPD-0A1B2C3D4E5F67"
    first, second = "A8B-2D3E4", "98A-65B4C"
    references = iter((legacy, first, first, second))
    monkeypatch.setattr(releases, "new_reference", lambda: next(references))

    for expected in (legacy, first, second):
        assert post(client, "public/requests", {}, **intake) == {"status": "Pending", "ticket": expected}
        details = post(client, "public/requests/status", {}, ticket=expected.lower())
        assert details["ticket"] == expected and details["status"] == "Pending"
        assert details["created_at"].endswith("+00:00") and details["released_at"] is None
        assert details["lrn_last_four"] == "8901"

    registrar = signed_in(client, REGISTRAR)
    rows = client.get("requests", headers=registrar).json()
    assert len(rows) == 3 and {item["ticket"] for item in rows} == {legacy, first, second}
    for row in rows:
        history = client.get(f"requests/{row['id']}/history", headers=registrar).json()
        assert [event["status"] for event in history] == ["Pending"]


def test_sf10_email_updates_are_optional_and_sent_only_for_saved_changes(client, monkeypatch, caplog):
    add_learner()
    intake = {
        "lrn": "012345678901", "requester_name": "Records Clerk", "last_school_year": "2026-2027",
        "purpose": "Transfer record", "receiving_school": "Another School",
    }
    address = "requester@example.com"
    monkeypatch.delenv("SMART_SMTP_HOST", raising=False)
    assert client.get("public/requests/options").json() == {"email_updates": False}
    unavailable = client.post("public/requests", json={**intake, "email": address})
    assert unavailable.status_code == 422 and address not in unavailable.text
    without_email = post(client, "public/requests", {}, **intake, email=" ")

    for key, value in {
        "HOST": "smtp.example.com", "PORT": "587", "FROM": "records@example.com",
        "USERNAME": "smtp-user", "PASSWORD": "test-password",
    }.items():
        monkeypatch.setenv(f"SMART_SMTP_{key}", value)
    assert client.get("public/requests/options").json() == {"email_updates": True}
    invalid = client.post("public/requests", json={**intake, "email": "not-an-email"})
    assert invalid.status_code == 422 and "not-an-email" not in invalid.text

    messages = []
    fail = False

    class FakeSmtp:
        def __init__(self, host, port, *, timeout):
            assert (host, port, timeout) == ("smtp.example.com", 587, 10)
            self.secure = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def starttls(self, *, context):
            assert context.check_hostname
            self.secure = True

        def login(self, username, password):
            assert self.secure and (username, password) == ("smtp-user", "test-password")

        def send_message(self, message):
            if fail:
                raise release_mail.smtplib.SMTPRecipientsRefused({address: (550, address)})
            messages.append(message)

    monkeypatch.setattr(release_mail.smtplib, "SMTP", FakeSmtp)
    receipt = post(client, "public/requests", {}, **intake, email=" requester@EXAMPLE.COM ")
    assert set(receipt) == {"ticket", "status"} and messages == []

    registrar = signed_in(client, REGISTRAR)
    requests = client.get("requests", headers=registrar).json()
    assert len(requests) == 2 and all("email" not in item for item in requests)
    paths = {item["ticket"]: f"requests/{item['id']}" for item in requests}
    for ticket in (without_email["ticket"], receipt["ticket"], receipt["ticket"]):
        response = client.patch(paths[ticket], headers=registrar, json={"status": "Processing"})
        assert response.status_code == 200 and "email" not in response.json()

    message, = messages
    assert message["To"] == address and message["From"] == "records@example.com"
    body = message.get_content()
    assert receipt["ticket"] in body and "Status: Processing" in body
    assert "Demo Learner" not in body and intake["requester_name"] not in body and intake["lrn"] not in body

    fail = True
    response = client.patch(paths[receipt["ticket"]], headers=registrar, json={"status": "On Hold"})
    assert response.status_code == 200
    saved = response.json()
    latest_event = client.get(f'{paths[receipt["ticket"]]}/history', headers=registrar).json()[-1]
    assert post(client, "public/requests/status", {}, ticket=receipt["ticket"]) == {
        "ticket": receipt["ticket"], "status": "On Hold", "created_at": saved["created_at"], "released_at": None,
        "lrn_last_four": "8901", "masked_student_name": None, "masked_requester_name": "R••• C•••",
        "last_updated_at": latest_event["created_at"], "pdf_available": False,
    }
    assert "SMTPRecipientsRefused" in caplog.text and address not in caplog.text


def test_learner_lookup_returns_latest_visible_enrollment_without_profile_details(client):
    admin = signed_in(client, REGISTRAR)
    year = post(client, "years", admin, name="2026-2027", active=True)
    section = post(client, "sections", admin, year_id=year["id"], name="Courage", grade_level=7)
    post(client, "staff", admin, name="Test Adviser", email=ADVISER, password=PASSWORD,
         role="adviser", section_id=section["id"])
    adviser = signed_in(client, ADVISER)
    next_year = post(client, "years", admin, name="2027-2028")
    next_section = post(client, "sections", admin, year_id=next_year["id"], name="Service", grade_level=8)
    lrn = "012345678901"

    def upload(section_id, learners):
        with BytesIO() as data:
            workbook = Workbook()
            workbook.active.append(["lrn", "full_name"])
            for row in learners:
                workbook.active.append(row)
            workbook.save(data)
            workbook.close()
            response = client.post(f"sections/{section_id}/masterlist", headers=admin,
                                   files={"file": ("masterlist.xlsx", data.getvalue())})
        assert response.status_code == 200, response.text

    upload(section["id"], [(lrn, "Demo A. Learner")])
    upload(next_section["id"], [(lrn, "Demo A. Learner")] + [
        (f"{index:012d}", f"Other Learner {index}") for index in range(1, 7)
    ])

    def lookup(query, headers):
        response = client.post("students/lookup", headers=headers, json={"query": query})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    assert client.post("students/lookup", json={"query": lrn}).status_code == 401
    assert lookup("learner, DEMO", adviser) == {"has_more": False, "learners": [{
        "full_name": "Demo A. Learner", "school_year": "2026-2027",
        "grade_level": 7, "section_name": "Courage", "locked": False,
    }]}
    assert lookup(lrn, adviser)["learners"][0]["section_name"] == "Courage"
    assert lookup(lrn, admin)["learners"][0]["section_name"] == "Service"
    assert lookup("Other Learner", adviser) == {"has_more": False, "learners": []}
    assert lookup("%", admin)["learners"] == []
    capped = lookup("Learner", admin)
    assert len(capped["learners"]) == 5 and capped["has_more"]
    assert sum(learner["full_name"] == "Demo A. Learner" for learner in capped["learners"]) == 1


def test_form_lookup_validates_lrns_and_names_within_the_selected_class(client):
    admin = signed_in(client, REGISTRAR)
    year = post(client, "years", admin, name="2026-2027", active=True)
    next_year = post(client, "years", admin, name="2027-2028")
    section = post(client, "sections", admin, year_id=year["id"], name="Courage", grade_level=7)
    other_section = post(client, "sections", admin, year_id=year["id"], name="Service", grade_level=7)
    next_section = post(client, "sections", admin, year_id=next_year["id"], name="Courage", grade_level=8)
    post(client, "staff", admin, name="Test Adviser", email=ADVISER, password=PASSWORD,
         role="adviser", section_id=section["id"])
    adviser = signed_in(client, ADVISER)
    lrn = "012345678901"

    with Session(main.engine) as db:
        db.add_all([
            academic.Student(lrn=lrn, full_name="Ana de León"),
            academic.Student(lrn="012345678902", full_name="Ana de León Reyes"),
            academic.Student(lrn="012345678903", full_name="Juan Sample"),
            academic.Student(lrn="012345678904", full_name="Nina Sample"),
        ])
        db.flush()
        db.add_all([
            academic.Enrollment(id=101, lrn=lrn, section_id=section["id"], year_id=year["id"]),
            academic.Enrollment(lrn="012345678902", section_id=section["id"], year_id=year["id"]),
            academic.Enrollment(lrn="012345678903", section_id=other_section["id"], year_id=year["id"]),
            academic.Enrollment(id=201, lrn=lrn, section_id=next_section["id"], year_id=next_year["id"]),
            academic.Enrollment(lrn="012345678904", section_id=next_section["id"], year_id=next_year["id"]),
        ])
        db.commit()

    def path(classroom):
        return f"sections/{classroom['id']}/students/lookup"

    def lookup(query, classroom=section, headers=adviser):
        response = client.post(path(classroom), headers=headers, json={"query": query})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    match = {"learner": {"id": 101, "lrn": lrn, "full_name": "Ana de León"}, "ambiguous": False}
    no_match = {"learner": None, "ambiguous": False}
    assert client.post(path(section), json={"query": lrn}).status_code == 401
    assert client.post(path(next_section), headers=adviser, json={"query": lrn}).status_code == 404
    assert lookup(lrn) == match
    assert lookup("  ANA de   Leon ") == match
    assert lookup("Rey, Ana")["learner"]["lrn"] == "012345678902"
    assert lookup("Ana") == {"learner": None, "ambiguous": True}
    assert lookup("012345678903", headers=admin) == no_match
    assert lookup("Nina Sample", headers=admin) == no_match
    assert lookup("%", headers=admin) == no_match
    assert lookup(lrn, next_section, admin)["learner"]["id"] == 201

    single = client.get(f"forms/sf9/{match['learner']['id']}", headers=adviser)
    assert single.status_code == 200 and len(PdfReader(BytesIO(single.content)).pages) == 1
    batch = client.get(f"forms/sf9/sections/{section['id']}", headers=adviser)
    assert batch.status_code == 200 and len(PdfReader(BytesIO(batch.content)).pages) == 2


def _ecr_workbook():
    workbook = Workbook()
    workbook.active.title = "Home"
    roster = workbook.create_sheet("INPUT DATA")
    for cell, value in {
        "C18": "SCHOOL YEAR", "F18": "2026-2027", "F19": "Sample School Head",
        "F26": "Sample Class Adviser", "C27": "GRADE LEVEL", "F27": 7,
        "C28": "SECTION", "F28": "Courage", "K10": "MALE", "P10": "FEMALE",
        "M10": "LRN", "R10": "LRN", "N10": "BIRTHDATE", "S10": "BIRTHDATE",
        "L11": "Demo Learner", "M11": "012345678901", "N11": date(2013, 5, 6),
        "Q11": "Other Learner", "R11": 987654321012, "S11": date(2013, 7, 8),
    }.items():
        roster[cell] = value
    for term in (1, 2, 3):
        sheet = workbook.create_sheet(f"TERM {term} SUMMARY")
        sheet["F11"] = "LRN"
        for column, subject in enumerate(("Filipino", "English", "Mathematics", "Science", "AP", "GMRC/VE", "EPP/TLE", "MAPEH"), 11):
            sheet.cell(12, column, subject)
        sheet["R13"], sheet["S13"] = "M A", "P E H"
        sheet["B65"] = "Female"
        for row, name, lrn in [(15, "L11", "M11"), (66, "Q11", "R11")]:
            for column, coordinate in [("C", name), ("F", lrn)]:
                sheet[f"{column}{row}"] = f"""=IF('INPUT DATA'!{coordinate}="","",'INPUT DATA'!{coordinate})"""
            for column, grade in enumerate((81, 82, 83, 84 + term, 85, 86, 87, 88, 89), 11):
                sheet.cell(row, column, grade)
            sheet[f"T{row}"] = f"=ROUND(AVERAGE(R{row}:S{row}),0)"
    return workbook


def _upload_ecr(client, route, headers, workbook):
    content = BytesIO()
    workbook.save(content)
    return client.post(route, headers=headers, files={"file": ("sample.xlsx", content.getvalue())})


def test_ecr_attendance_import_is_independent_of_terms_and_drives_sf9(client):
    admin = signed_in(client, REGISTRAR)
    year = post(client, "years", admin, name="2026-2027", active=True)
    section = post(client, "sections", admin, year_id=year["id"], name="Courage", grade_level=7)
    base = f"sections/{section['id']}"
    workbook = _ecr_workbook()
    attendance = workbook.create_sheet("ATTENDANCE RECORD SUMMARY")
    attendance["B116"] = "TOTAL NUMBER OF SCHOOL DAYS"
    for col, month in enumerate("JUN JUL AUG SEP OCT NOV DEC JAN FEB MAR APR".split(), 6):
        attendance.cell(12, col, month)
        attendance.cell(116, col, month)
    attendance["F117"], attendance["G117"], attendance["H117"] = 20, 19, 20
    attendance["C14"] = """=IF('INPUT DATA'!L11="","",'INPUT DATA'!L11)"""
    attendance["C65"] = "='INPUT DATA'!Q11"
    attendance["F14"], attendance["G14"], attendance["G65"] = 18, 32, 0

    upload = _upload_ecr(client, f"{base}/masterlist?detect_grades=true", admin, workbook)
    assert upload.json()["attendance_available"] is True
    enrollment = next(row["id"] for row in client.get(f"{base}/students", headers=admin).json() if row["lrn"] == "012345678901")
    details = f"enrollments/{enrollment}"
    empty = client.get(details, headers=admin).json()
    assert not empty["workbook_attendance"]
    assert empty["attendance_totals"] == {"school_days": 201, "days_present": None, "days_absent": None}
    assert empty["attendance_by_month"]["4"] == {"month": 4, "school_days": 5}

    invalid = _upload_ecr(client, f"{base}/grades/import?term=1", admin, workbook)
    assert invalid.status_code == 422
    issue = invalid.json()["detail"]
    assert issue["code"] == "invalid_workbook_attendance"
    assert issue["errors"][0]["cell"] == "G14"
    assert "whole number from 0 to 31" in issue["errors"][0]["message"]
    assert not client.get(details, headers=admin).json()["grades"]
    grades_retry = _upload_ecr(client, f"{base}/grades/import?term=1&include_attendance=false", admin, workbook)
    assert grades_retry.status_code == 200 and grades_retry.json()["grades"] > 0
    assert "workbook_attendance" not in grades_retry.json()
    grades_only = _upload_ecr(client, f"{base}/grades/import-workbook?include_attendance=false", admin, workbook)
    assert grades_only.status_code == 200 and "workbook_attendance" not in grades_only.json()
    assert not client.get(details, headers=admin).json()["workbook_attendance"]

    attendance["G14"] = 20
    assert client.put(f"{details}/terms/1", headers=admin, json={
        "attendance": {"school_days": 60, "days_present": 56},
    }).json()["attendance_totals"] == {"school_days": 60, "days_present": 56, "days_absent": 4}
    attendance_only = _upload_ecr(client, f"{base}/grades/import-workbook?include_grades=false", admin, workbook)
    assert attendance_only.json() == {"terms": {}, "workbook_attendance": 3}
    assert client.get(details, headers=admin).json()["workbook_attendance"][1] == {
        "month": 7, "school_days": 19, "days_present": 20, "days_absent": 0,
    }
    attendance["G14"] = 16
    assert _upload_ecr(client, f"{base}/grades/import?term=2", admin, workbook).json()["workbook_attendance"] == 3
    actual = client.get(details, headers=admin).json()
    assert actual["workbook_attendance"] == [
        {"month": 6, "school_days": 20, "days_present": 18, "days_absent": 2},
        {"month": 7, "school_days": 19, "days_present": 16, "days_absent": 3},
    ]
    other = next(row["id"] for row in client.get(f"{base}/students", headers=admin).json() if row["id"] != enrollment)
    assert client.get(f"enrollments/{other}", headers=admin).json()["workbook_attendance"][0]["days_present"] == 0
    record = forms.record_view(actual)
    assert record["attendance_by_term"]["1"]["school_days"] == 60
    assert record["attendance_totals"] == {"school_days": 200, "days_present": 34, "days_absent": 5}
    response = client.get(f"forms/sf9/{enrollment}", headers=admin)
    assert response.status_code == 200
    text = {line.strip() for line in PdfReader(BytesIO(response.content)).pages[0].extract_text().splitlines()}
    assert {"200", "34", "5"}.issubset(text)

    term_path = f"{details}/terms/1"
    updated = client.put(term_path, headers=admin, json={
        "monthly_attendance": [
            {"month": 6, "school_days": 21, "days_present": 22},
            {"month": 8, "school_days": 20, "days_present": 19},
        ],
    })
    assert updated.status_code == 200
    updated_record = forms.record_view(updated.json())
    assert updated_record["attendance_by_month"]["6"]["days_present"] == 22
    assert updated_record["attendance_by_month"]["6"]["days_absent"] == 0
    assert updated_record["attendance_by_month"]["7"]["days_present"] == 16
    assert updated_record["attendance_by_month"]["8"]["days_present"] == 19
    assert updated_record["attendance_totals"] == {"school_days": 201, "days_present": 57, "days_absent": 4}
    assert updated_record["attendance_by_term"]["1"] == {
        "term": 1, "school_days": 41, "days_present": 41, "days_absent": 1,
    }
    assert updated.json()["grades"] == actual["grades"]
    assert updated.json()["attendance"] == actual["attendance"]
    schedule_only = client.put(term_path, headers=admin, json={
        "monthly_attendance": [
            {"month": 6, "school_days": 21},
            {"month": 8, "school_days": 22},
        ],
    })
    assert schedule_only.status_code == 200
    schedule = schedule_only.json()
    assert schedule["attendance_by_month"]["6"]["days_present"] == 18
    assert schedule["attendance_by_month"]["8"]["days_present"] is None
    assert schedule["attendance_totals"] == {"school_days": 203, "days_present": 34, "days_absent": 6}
    assert schedule["attendance_by_term"]["1"] == {
        "term": 1, "school_days": 43, "days_present": None, "days_absent": None,
    }
    cleared = client.put(term_path, headers=admin, json={"monthly_attendance": []})
    assert cleared.status_code == 200
    assert forms.record_view(cleared.json())["attendance_totals"] == record["attendance_totals"]

    for term in (1, 2, 3):
        del workbook[f"TERM {term} SUMMARY"]
    imported = _upload_ecr(client, f"{base}/grades/import?term=3", admin, workbook)
    assert imported.json() == {"students": 0, "grades": 0, "attendance": 0, "workbook_attendance": 3}

    assert post(client, f"{details}/lock", admin)["locked"]
    rejected = _upload_ecr(client, f"{base}/grades/import-workbook?include_grades=false", admin, workbook)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["error_count"] == 1


def test_ecr_masterlist_infers_section_atomically_for_registrar(client):
    registrar = signed_in(client, REGISTRAR)
    post(client, "staff", registrar, email=ADVISER, password=PASSWORD, name="Test Adviser", role="adviser")
    adviser = signed_in(client, ADVISER)
    year = post(client, "years", registrar, name="2026-2027", active=True)
    path = f"years/{year['id']}/masterlist"
    workbook = _ecr_workbook()
    roster = workbook["INPUT DATA"]
    assert _upload_ecr(client, path, adviser, workbook).status_code == 403

    for cell, invalid_value, field, row in (
        ("F18", "2027-2028", "school_year", 18), ("F27", 6, "grade_level", 27),
        ("F28", None, "section", 28), ("M11", "1234567890123", "lrn", 11),
    ):
        original = roster[cell].value
        roster[cell].value = invalid_value
        invalid = _upload_ecr(client, path, registrar, workbook)
        assert invalid.status_code == 422, invalid.text
        assert any(
            issue["sheet"] == "INPUT DATA" and (issue["row"], issue["field"]) == (row, field)
            for issue in invalid.json()["detail"]["errors"]
        )
        assert client.get("sections", headers=registrar).json() == []
        roster[cell].value = original

    roster["F27"] = "Grade 8"
    roster["F28"] = "  Determination  "
    result = _upload_ecr(client, f"{path}?detect_grades=true", registrar, workbook)
    assert result.status_code == 200, result.text
    result = result.json()
    section = result["section"]
    assert result["section_created"] and result["created"] == 2 and result["grade_terms"] == [1, 2, 3]
    assert section == {"id": section["id"], "year_id": year["id"], "grade_level": 8, "name": "Determination", "adviser_id": None}
    learners = client.get(f"sections/{section['id']}/students", headers=registrar).json()
    assert {learner["lrn"] for learner in learners} == {"012345678901", "987654321012"}
    assert client.get(f"enrollments/{learners[0]['id']}", headers=registrar).json()["grades"] == []
    printable = client.get(f"forms/sf9/{learners[0]['id']}", headers=registrar)
    text = PdfReader(BytesIO(printable.content)).pages[0].extract_text()
    assert "Sample School Head" in text and "Sample Class Adviser" in text

    roster["F28"] = "DETERMINATION"
    assert _upload_ecr(client, path, registrar, workbook).json() == {
        "section": section, "section_created": False, "created": 0, "unchanged": 2,
    }
    roster["F28"] = "Conflicting Section"
    assert _upload_ecr(client, path, registrar, workbook).status_code == 422
    assert client.get("sections", headers=registrar).json() == [section]
    workbook.close()


def test_ecr_workbook_masterlist_three_terms_correction_and_sf9(client):
    registrar = signed_in(client, REGISTRAR)
    adviser_id = post(client, "staff", registrar, email=ADVISER, password=PASSWORD, name="Test Adviser", role="adviser")["id"]
    adviser = signed_in(client, ADVISER)
    year = post(client, "years", registrar, name="2026-2027", active=True)
    section = post(client, "sections", registrar, year_id=year["id"], name="Courage", grade_level=7, adviser_id=adviser_id)
    base = f"sections/{section['id']}"
    workbook = _ecr_workbook()

    workbook["INPUT DATA"]["M11"] = 1000000000001
    workbook["INPUT DATA"]["R11"] = 1000000000002
    rejected = _upload_ecr(client, f"{base}/masterlist", adviser, workbook)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["errors"] == [
        {"row": 11, "sheet": "INPUT DATA", "field": "lrn", "cell": cell,
         "message": "Enter an LRN with exactly 12 digits. This cell has 13 digits."}
        for cell in ("M11", "R11")
    ]
    assert client.get(f"{base}/students", headers=adviser).json() == []
    workbook["INPUT DATA"]["M11"] = "012345678901"
    workbook["INPUT DATA"]["R11"] = 987654321012
    workbook["INPUT DATA"]["F28"] = "Another Section"
    assert _upload_ecr(client, f"{base}/masterlist", adviser, workbook).status_code == 422
    workbook["INPUT DATA"]["F28"] = "Courage"
    assert _upload_ecr(client, f"{base}/masterlist?detect_grades=true", adviser, workbook).json() == {
        "created": 2, "unchanged": 0, "grade_terms": [1, 2, 3],
    }
    assert _upload_ecr(client, f"{base}/masterlist", adviser, workbook).json() == {"created": 0, "unchanged": 2}

    learners = client.get(f"{base}/students", headers=adviser).json()
    enrollment = f"enrollments/{learners[0]['id']}"
    profile = client.get(enrollment, headers=adviser).json()["student"]
    assert (profile["lrn"], profile["birth_date"], profile["sex"]) == ("012345678901", "2013-05-06", "Male")

    def sf9_text():
        response = client.get(f"forms/sf9/sections/{section['id']}", headers=adviser)
        assert response.status_code == 200, response.text
        pages = PdfReader(BytesIO(response.content)).pages
        assert len(pages) == 2
        return [page.extract_text() for page in pages]

    assert all("Sample School Head" in text and "Sample Class Adviser" in text for text in sf9_text())

    first_term = workbook["TERM 1 SUMMARY"]
    grade_path = f"{base}/grades/import"
    batch_path = f"{base}/grades/import-workbook"
    for term in (1, 2, 3):
        workbook[f"TERM {term} SUMMARY"]["K65"] = 90

    first_term["K64"] = 90
    rejected = _upload_ecr(client, f"{grade_path}?term=1", adviser, workbook)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["errors"][0]["row"] == 64
    first_term["K64"] = None

    first_term["F66"] = "='INPUT DATA'!M11"
    rejected = _upload_ecr(client, f"{grade_path}?term=1", adviser, workbook)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["errors"][0]["sheet"] == "TERM 1 SUMMARY"
    assert client.get(enrollment, headers=adviser).json()["grades"] == []
    first_term["F66"] = "='INPUT DATA'!R11"

    third_term = workbook["TERM 3 SUMMARY"]
    third_term["N15"] = 101
    workbook["INPUT DATA"]["F19"] = "Updated School Head"
    workbook["INPUT DATA"]["F26"] = None
    rejected = _upload_ecr(client, batch_path, adviser, workbook)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["errors"][0]["sheet"] == "TERM 3 SUMMARY"
    assert client.get(enrollment, headers=adviser).json()["grades"] == []
    assert all("Sample School Head" in text for text in sf9_text())
    third_term["N15"] = 87

    result = _upload_ecr(client, batch_path, adviser, workbook)
    assert result.status_code == 200, result.text
    assert result.json() == {"terms": {
        str(term): {"students": 2, "grades": 16, "attendance": 0, "skipped_heading_ranges": ["K65:S65"]}
        for term in (1, 2, 3)
    }}
    assert all("Updated School Head" in text and "Sample Class Adviser" in text for text in sf9_text())

    first_term["N15"] = 73
    workbook["INPUT DATA"]["F19"] = "='INPUT DATA'!F26"
    rejected = _upload_ecr(client, f"{grade_path}?term=1", adviser, workbook)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["errors"][0]["cell"] == "F19"
    workbook["INPUT DATA"]["F19"] = None
    result = _upload_ecr(client, f"{grade_path}?term=1", adviser, workbook)
    assert result.status_code == 200, result.text
    assert result.json() == {"students": 2, "grades": 16, "attendance": 0, "skipped_heading_ranges": ["K65:S65"]}
    for term in (1, 2, 3):
        sheet = workbook[f"TERM {term} SUMMARY"]
        for learner_row in (15, 66):
            for column in range(11, 20):
                sheet.cell(learner_row, column).value = None
    assert _upload_ecr(client, f"{base}/masterlist?detect_grades=true", adviser, workbook).json() == {
        "created": 0, "unchanged": 2,
    }
    assert _upload_ecr(client, batch_path, adviser, workbook).status_code == 422
    workbook.close()
    grades = client.get(enrollment, headers=adviser).json()["grades"]
    assert len(grades) == 24
    assert {entry["grade"] for entry in grades if entry["subject"] == "Filipino"} == {81}
    assert [(entry["term"], entry["grade"]) for entry in grades if entry["subject"] == "Science"] == [(1, 73), (2, 86), (3, 87)]
    assert {entry["grade"] for entry in grades if entry["subject"] == "MAPEH"} == {89}

    blank = BytesIO()
    pdf = canvas.Canvas(blank)
    pdf.drawString(34, 760, "Synthetic SF9 integration fixture")
    pdf.save()
    fields = [
        "student.full_name", "student.lrn", "student.birth_date", "student.sex",
        *(f"subjects_by_key.science.term_grades.{term}" for term in (1, 2, 3)),
        "subjects_by_key.mapeh.term_grades.1",
    ]
    mapping = {"fields": [
        {"page": 1, "path": field, "x": 50, "y": 120 + index * 25}
        for index, field in enumerate(fields)
    ]}
    config = client.post("forms/templates/sf9", headers=registrar, files={"template": ("blank.pdf", blank.getvalue())},
                         data={"mapping": json.dumps(mapping)})
    assert config.status_code == 200, config.text
    sf9 = client.get(f"forms/sf9/{learners[0]['id']}", headers=adviser)
    assert sf9.status_code == 200, sf9.text
    text = PdfReader(BytesIO(sf9.content)).pages[0].extract_text().splitlines()
    assert {"Demo Learner", "012345678901", "2013-05-06", "Male", "73", "86", "87", "89"} <= set(text)
    batch = client.get(f"forms/sf9/{base}", headers=adviser)
    assert batch.status_code == 200 and len(PdfReader(BytesIO(batch.content)).pages) == 2
