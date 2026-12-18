from datetime import date
from io import BytesIO

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import academic, auth
from app.db import Base, get_db


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            auth.User(id=id, name=f"Staff {id}", email=f"staff{id}@example.test",
                      password_hash="unused", role="registrar" if id == 1 else "adviser")
            for id in (1, 2, 3)
        )
        db.commit()

    def test_db():
        with Session(engine) as db:
            yield db

    def test_user(request: Request):
        with Session(engine) as db:
            return db.get(auth.User, int(request.headers.get("x-test-user", "1")))

    app = FastAPI()
    app.dependency_overrides[get_db] = test_db
    app.dependency_overrides[auth.current_user] = test_user
    app.include_router(academic.router, prefix="/api")
    with TestClient(app, base_url="http://testserver/api/") as test_client:
        yield test_client
    engine.dispose()


def workbook(columns, rows):
    wb = Workbook()
    wb.active.append(columns)
    for row in rows:
        wb.active.append(row)
    data = BytesIO()
    wb.save(data)
    wb.close()
    return data.getvalue()


def upload(client, path, columns, rows, **kwargs):
    return client.post(path, files={"file": ("records.xlsx", workbook(columns, rows))}, **kwargs)


def create(client, path, **data):
    response = client.post(path, json=data)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def setup_section(client, grade_level=7, name="A", adviser_id=2):
    year_id = create(client, "years", name="2026-2027", active=True)
    return create(client, "sections", year_id=year_id, grade_level=grade_level,
                  name=name, adviser_id=adviser_id)


@pytest.mark.parametrize("extension", ["xls", "xlsx"])
def test_sf1_import_maps_learner_fields_and_computes_age(client, sf1_file, monkeypatch, extension):
    section = setup_section(client, grade_level=10, name="Jade")
    monkeypatch.setattr(academic, "_school_today", lambda: date(2026, 5, 5))
    path = f"sections/{section}/masterlist?detect_grades=true"
    files = {"file": sf1_file(extension)}
    adviser = {"x-test-user": "2"}
    assert client.post(path, headers=adviser, files=files).json() == {"created": 2, "unchanged": 0}
    assert client.post(path, headers=adviser, files=files).json() == {"created": 0, "unchanged": 2}
    learners = client.get(f"sections/{section}/students", headers=adviser).json()
    assert [(row["lrn"], row["full_name"]) for row in learners] == [
        ("012345678901", "Sample, Alex"), ("123456789012", "Sample, Casey"),
    ]
    for learner, expected_date, age in zip(learners, ("2011-05-06", "2012-01-02"), (14, 14), strict=True):
        profile = client.get(f"enrollments/{learner['id']}", headers=adviser).json()["student"]
        assert (profile["birth_date"], profile["age"]) == (expected_date, age)


def test_sf1_class_inference_validates_before_creating_section(client, sf1_file):
    year = create(client, "years", name="2026-2027")
    path = f"years/{year}/masterlist"
    for options, cell in [({"birth_date": "02-30-2011"}, "H7"), ({"school_year": "2025-2026"}, "T4")]:
        invalid = client.post(path, files={"file": sf1_file(**options)})
        assert invalid.status_code == 422
        assert invalid.json()["detail"]["errors"][0]["cell"] == cell
        assert client.get("sections").json() == []

    saved = client.post(path, files={"file": sf1_file()}).json()
    assert saved["section_created"] and saved["created"] == 2
    assert (saved["section"]["grade_level"], saved["section"]["name"]) == (10, "Jade")
    wrong_section = create(client, "sections", year_id=year, grade_level=10, name="Ruby")
    rejected = client.post(f"sections/{wrong_section}/masterlist", files={"file": sf1_file()})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["errors"][0]["cell"] == "AM4"


def test_sf1_class_mismatch_shows_workbook_and_selected_values(client, sf1_file):
    section = setup_section(client, grade_level=9, name="Ruby")
    response = client.post(f"sections/{section}/masterlist", files={"file": sf1_file(school_year="2025 - 2026")})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "Match the school year and class in the SF1" in detail["message"]
    assert [(issue["cell"], issue["message"]) for issue in detail["errors"]] == [
        ("T4", "The SF1 lists 2025-2026; you selected 2026-2027."),
        ("AE4", "The SF1 lists Grade 10; you selected Grade 9."),
        ("AM4", "The SF1 lists Jade; you selected Ruby."),
    ]
    assert client.get(f"sections/{section}/students").json() == []


def test_admin_can_replace_and_remove_an_assignment_without_moving_students(client):
    source = setup_section(client)
    year = client.get("years").json()[0]["id"]
    target = create(client, "sections", year_id=year, grade_level=8, name="B")
    occupied = create(client, "sections", year_id=year, grade_level=8, name="C", adviser_id=3)
    next_year = create(client, "years", name="2027-2028")
    other_year = create(client, "sections", year_id=next_year, grade_level=8, name="B")

    assert client.get(f"sections/{target}/students?summary=true").json() == {"has_records": False}
    assert upload(client, f"sections/{source}/masterlist", ("lrn", "full_name"),
                  [("012345678901", "Demo Learner")]).status_code == 200
    assert client.get(f"sections/{source}/students?summary=true").json() == {"has_records": True}

    replace = {"adviser_id": 2, "expected_adviser_id": None, "replace_section_id": source}
    endpoint = f"sections/{target}/adviser"
    assert client.put(endpoint, json=replace, headers={"x-test-user": "2"}).status_code == 403
    assert client.put(f"sections/{occupied}/adviser", json=replace).status_code == 409
    assert client.put(f"sections/{other_year}/adviser", json=replace).status_code == 409
    assert client.put(endpoint, json=replace).json()["adviser_id"] == 2
    assert client.get(f"sections/{source}/students?summary=true").json() == {"has_records": True}
    assert client.get(f"sections/{target}/students?summary=true").json() == {"has_records": False}
    assignments = {section["id"]: section["adviser_id"] for section in client.get("sections").json()}
    assert assignments == {source: None, target: 2, occupied: 3, other_year: None}
    assert client.put(endpoint, json={"adviser_id": None, "expected_adviser_id": 3}).status_code == 409
    assert client.put(endpoint, json={"adviser_id": None, "expected_adviser_id": 2}).json()["adviser_id"] is None
    assign_admin = {"adviser_id": 1, "expected_adviser_id": None}
    assert client.put(endpoint, json=assign_admin, headers={"x-test-user": "2"}).status_code == 403
    assert client.put(endpoint, json=assign_admin).json()["adviser_id"] == 1
    assert len(client.get("sections").json()) == len(assignments)


def test_onboarding_templates_and_scoped_corrections(client):
    section = setup_section(client)
    adviser = {"x-test-user": "2"}
    unrelated = {"x-test-user": "3"}
    assert client.get("sections", headers=unrelated).json() == []
    assert client.get(f"sections/{section}/students", headers=unrelated).status_code == 404

    definition = ("lrn", "full_name")
    response = upload(
        client, f"sections/{section}/masterlist?start_term=3", definition,
        [("001234567890", "First Learner")], headers=adviser,
    )
    assert response.json() == {"created": 1, "unchanged": 0}
    assert upload(
        client, f"sections/{section}/masterlist", definition, [("001234567890", "First Learner")],
    ).json() == {"created": 0, "unchanged": 1}
    record = client.get(f"sections/{section}/students", headers=adviser).json()[0]
    enrollment = record["id"]
    assert record["lrn"] == "001234567890"
    assert record["start_term"] == 3
    assert client.get(f"enrollments/{enrollment}", headers=unrelated).status_code == 404
    assert client.put(f"enrollments/{enrollment}/terms/1", json={}).status_code == 422

    columns = academic.TERM_COLUMNS
    base_import = f"sections/{section}/grades/import?term=3"
    invalid = upload(client, base_import, columns, [
        ("001234567890", "First Learner", "Mathematics", 79.5, 50, 45),
        ("001234567890", "First Learner", "English", 80, 50, 51),
    ])
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["errors"][0]["row"] == 3
    assert client.get(f"enrollments/{enrollment}").json()["grades"] == []

    assert upload(
        client, base_import, columns, [("001234567890", "First Learner", "Math", 79.5, 50, 45)],
        headers=adviser,
    ).json() == {"students": 1, "grades": 1, "attendance": 1}
    assert upload(
        client, base_import, columns, [("001234567890", "First Learner", "Mathematics", 81, None, None)],
    ).status_code == 200
    for term, row_count in ((1, 1), (3, len(academic.SUBJECTS) + 1)):
        template = client.get(f"sections/{section}/grade-template?term={term}", headers=adviser)
        sheet = load_workbook(BytesIO(template.content)).worksheets[0]
        assert sheet.max_row == row_count
        if term == 3:
            assert ("001234567890", "First Learner", "Mathematics", 81, None, None, None) in list(sheet.values)
            assert any(row[4:] == (50, 45, None) for row in sheet.values)

    endpoint = f"enrollments/{enrollment}/lock"
    assert client.post(endpoint, headers=adviser).status_code == 403
    assert client.post(endpoint).status_code == 422
    locked = client.post(endpoint, json={"finals": [{"subject": "Mathematics", "grade": 80.5}]})
    assert locked.json()["finals"] == [{"subject": "Mathematics", "grade": 80.5}]
    assert locked.json()["attendance"] == [
        {"term": 3, "school_days": 50, "days_present": 45, "days_absent": 5}
    ]
    assert client.put(f"enrollments/{enrollment}/terms/3", json={}, headers=adviser).status_code == 409
    assert upload(
        client, base_import, columns, [("001234567890", "First Learner", "Mathematics", 99, None, None)]
    ).status_code == 422


def test_provisional_finals_can_be_saved_without_locking_and_used_at_finalization(client):
    section = setup_section(client)
    assert upload(
        client, f"sections/{section}/masterlist", ("lrn", "full_name"), [("001234567890", "First Learner")],
    ).status_code == 200
    enrollment = client.get(f"sections/{section}/students").json()[0]["id"]
    record = f"enrollments/{enrollment}"
    drafts = f"{record}/provisional-finals"
    for term in (1, 2, 3):
        assert client.put(f"{record}/terms/{term}", json={"grades": [
            {"subject": "English", "grade": 90},
            *([{"subject": "Mathematics", "grade": 82}] if term == 3 else []),
        ]}).status_code == 200

    grades = [{"subject": "Math", "grade": 85.5}]
    assert client.put(drafts, json={"grades": grades}, headers={"x-test-user": "2"}).status_code == 403
    assert client.post(f"{record}/lock").status_code == 422
    saved = client.put(drafts, json={"grades": grades})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"provisional_finals": [{"subject": "Mathematics", "grade": 85.5}]}
    detail = client.get(record).json()
    assert detail["provisional_finals"] == saved.json()["provisional_finals"]
    assert not detail["locked"] and detail["finals"] == []

    assert client.put(drafts, json={"grades": []}).json() == {"provisional_finals": []}
    assert client.post(f"{record}/lock").status_code == 422
    assert client.put(drafts, json={"grades": grades}).status_code == 200
    locked = client.post(f"{record}/lock")
    assert locked.status_code == 200, locked.text
    assert locked.json()["finals"] == [{"subject": "English", "grade": 90}, {"subject": "Mathematics", "grade": 85.5}]
    assert locked.json()["provisional_finals"] == []
    assert client.put(drafts, json={"grades": grades}).status_code == 409


def test_profile_updates_and_monthly_attendance_are_scoped(client):
    section = setup_section(client)
    adviser = {"x-test-user": "2"}
    masterlist = f"sections/{section}/masterlist"
    lrn = "012345678901"
    assert upload(
        client, masterlist, academic.MASTERLIST_COLUMNS, [(lrn, "Demo Learner", None, "Demo")],
        headers=adviser,
    ).status_code == 200
    enrollment = client.get(f"sections/{section}/students", headers=adviser).json()[0]["id"]
    profile = ("lrn", "full_name", "birth_date", "sex")
    assert upload(client, masterlist, profile, [(lrn, "Demo Learner", "2013-04-04", "f")],
                  headers=adviser).json()["profiles_updated"] == 1
    assert upload(client, masterlist, profile, [(lrn, "Wrong Learner", "2013-04-04", "f")],
                  headers=adviser).status_code == 422
    endpoint = f"enrollments/{enrollment}"
    student = client.get(endpoint, headers=adviser).json()["student"]
    assert student["first_name"] == "Demo" and student["birth_date"] == "2013-04-04" and student["sex"] == "Female"

    term_path = f"sections/{section}/grades/import"
    month = (lrn, "Demo Learner", None, None, 21, 22, 7)
    assert upload(client, f"{term_path}?term=1", academic.TERM_UPLOAD_COLUMNS, [month],
                  headers=adviser).json()["monthly_attendance"] == 1
    assert upload(client, f"{term_path}?term=2", academic.TERM_UPLOAD_COLUMNS, [month],
                  headers=adviser).status_code == 422
    assert client.get(endpoint, headers=adviser).json()["monthly_attendance"] == [
        {"term": 1, "month": 7, "school_days": 21, "days_present": 22, "days_absent": 0}
    ]
    assert client.put(f"{endpoint}/terms/1", json={"monthly_attendance": []}, headers=adviser).status_code == 200
    assert client.get(endpoint, headers=adviser).json()["monthly_attendance"] == []

    assert client.put(f"sections/{section}/adviser", json={"adviser_id": 3}, headers=adviser).status_code == 403
    assert client.put(f"sections/{section}/adviser", json={"adviser_id": 3}).status_code == 200
    assert client.get(endpoint, headers=adviser).status_code == 404
    assert client.get(endpoint, headers={"x-test-user": "3"}).status_code == 200


def test_existing_monthly_attendance_tables_upgrade_without_losing_rows():
    engine = create_engine("sqlite://")
    tables = {"monthly_attendance": "term INTEGER NOT NULL DEFAULT 1,", "workbook_attendance": ""}
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.exec_driver_sql("CREATE TABLE enrollments (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO enrollments (id) VALUES (1)")
        for table, term_column in tables.items():
            connection.exec_driver_sql(f"""
                CREATE TABLE {table} (
                    enrollment_id INTEGER NOT NULL REFERENCES enrollments (id),
                    month INTEGER NOT NULL,
                    {term_column}
                    school_days INTEGER NOT NULL,
                    days_present INTEGER NOT NULL,
                    PRIMARY KEY (enrollment_id, month),
                    CONSTRAINT {table}_days CHECK (days_present BETWEEN 0 AND school_days)
                )
            """)
            connection.exec_driver_sql(
                f"INSERT INTO {table} (enrollment_id, month, school_days, days_present) VALUES (1, 7, 20, 18)"
            )

    academic.upgrade_monthly_attendance_constraints(engine)
    academic.upgrade_monthly_attendance_constraints(engine)
    with engine.begin() as connection:
        for table in tables:
            assert connection.exec_driver_sql(f"SELECT days_present FROM {table}").scalar_one() == 18
            connection.exec_driver_sql(f"UPDATE {table} SET days_present = 21")
            assert connection.exec_driver_sql(f"SELECT days_present FROM {table}").scalar_one() == 21
            with pytest.raises(IntegrityError):
                connection.exec_driver_sql(f"UPDATE {table} SET days_present = 32")
        connection.exec_driver_sql("UPDATE monthly_attendance SET days_present = NULL")
        assert connection.exec_driver_sql("SELECT days_present FROM monthly_attendance").scalar_one() is None
        with pytest.raises(IntegrityError):
            connection.exec_driver_sql("UPDATE workbook_attendance SET days_present = NULL")
    engine.dispose()


def test_year_activation_and_promotion_retention_and_completion(client):
    section = setup_section(client, grade_level=9)
    first_year = client.get("years").json()[0]["id"]
    next_year = create(client, "years", name="SY 2027–2028", active=True)
    assert [year["id"] for year in client.get("years").json() if year["active"]] == [next_year]
    assert client.post(f"years/{first_year}/activate").json()["active"]
    assert [year["id"] for year in client.get("years").json() if year["active"]] == [first_year]
    grade_9 = create(client, "sections", year_id=next_year, grade_level=9, name="Repeat")
    grade_10 = create(client, "sections", year_id=next_year, grade_level=10, name="Continue")
    assert upload(client, f"sections/{section}/masterlist", ("lrn", "full_name"), [
        ("000000000001", "Advance"),
        ("000000000002", "Repeat"),
    ]).status_code == 200
    for record in client.get(f"sections/{section}/students").json():
        enrollment = record["id"]
        pass_grade = record["full_name"] == "Advance"
        for term, grade in enumerate((75, 75, 75 if pass_grade else 74.99), 1):
            assert client.put(
                f"enrollments/{enrollment}/terms/{term}",
                json={"grades": [{"subject": "Science", "grade": grade}]},
            ).status_code == 200
        locked = client.post(f"enrollments/{enrollment}/lock").json()
        assert locked["promotion_eligible"] is pass_grade
        assert locked["general_average"] == (75 if pass_grade else 74.996667)
        target = grade_10 if pass_grade else grade_9
        endpoint = f"enrollments/{enrollment}/promote"
        wrong = grade_9 if pass_grade else grade_10
        assert client.post(endpoint, json={"section_id": wrong}).status_code == 422
        placement = client.post(endpoint, json={"section_id": target}).json()
        assert placement["status"] == ("promoted" if pass_grade else "retained")
        assert placement["next_section_id"] == target
        assert client.post(endpoint, json={"section_id": target}).json() == placement
        assert len(client.get(f"sections/{target}/students").json()) == 1
        if pass_grade:
            next_id = placement["next_enrollment_id"]
            client.post(f"enrollments/{next_id}/lock", json={
                "finals": [{"subject": "Science", "grade": 76}], "general_average": 80,
            })
            assert client.post(f"enrollments/{next_id}/promote").json()["status"] == "completed"


def test_atomic_history_and_invalid_workbooks(client):
    section = setup_section(client, grade_level=10)
    columns = academic.HISTORY_COLUMNS
    good = (section, "000000000001", "Historic Learner", "English", 89, 92, True, "completed")
    invalid = (section, "000000000002", "Other Learner", "Science", "=50+20", None, None, None)
    response = upload(client, "history/import", columns, [good, invalid])
    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["field"] == "final_grade"
    assert client.get(f"sections/{section}/students").json() == []
    assert client.post("history/import", files={"file": ("invalid.xlsx", b"not a workbook")}).status_code == 422
    response = upload(client, "history/import", columns, [good])
    assert response.status_code == 201
    record_id = client.get(f"sections/{section}/students").json()[0]["id"]
    record = client.get(f"enrollments/{record_id}").json()
    assert record["locked"] and record["status"] == "completed"
    assert record["finals"] == [{"subject": "English", "grade": 89}]
    assert record["general_average"] == 92
    assert upload(client, "history/import", columns, [good]).status_code == 422
    response = client.post("history", json={
        "section_id": section, "lrn": "000000000003", "full_name": "Retained Learner",
        "finals": [{"subject": "Science", "grade": 76}], "status": "retained",
    })
    assert response.status_code == 201
    assert response.json()["promotion_eligible"] is False


def test_masterlist_is_atomic_and_manual_corrections_can_clear_values(client):
    section = setup_section(client, grade_level=8)
    path = f"sections/{section}/masterlist"
    columns = academic.MASTERLIST_COLUMNS
    valid = ("012345678901", "First Learner", None)
    response = upload(client, path, columns, [valid, ("123456789012", "Second Learner", 3)])
    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["field"] == "start_term"
    assert client.get(f"sections/{section}/students").json() == []
    assert upload(client, path, columns, [valid]).json()["created"] == 1
    record = client.get(f"sections/{section}/students").json()[0]
    path = f"enrollments/{record['id']}/terms/1"
    assert client.put(path, json={
        "grades": [{"subject": "Science", "grade": 90}],
        "attendance": {"school_days": 50, "days_present": 44},
    }).status_code == 200
    amended = client.put(path, json={"grades": [{"subject": "Science", "grade": None}]}).json()
    assert amended["grades"] == []
    assert amended["attendance"][0]["days_present"] == 44
    assert client.put(path, json={"attendance": None}).json()["attendance"] == []
