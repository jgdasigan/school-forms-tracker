from io import BytesIO
from urllib.parse import urlsplit

import pytest
import requests
from fastapi import Request
from fastapi.testclient import TestClient
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from app import aws_staff, aws_workspace
from app.aws_academic_storage import AcademicStore
from app.aws_files import file_store
from app.aws_release_storage import request_key
from app.aws_workspace import StaffProfile
from app.spreadsheets import workbook_response
from lambda_handler import workspace

LRN = "012345678901"
ADMIN = {"x-test-actor": "admin"}
ADVISER = {"x-test-actor": "adviser-one"}
OTHER = {"x-test-actor": "adviser-two"}


@pytest.fixture
def application(monkeypatch):
    with moto.mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("SMART_RECORDS_TABLE", "records")
        monkeypatch.setenv("SMART_FILES_BUCKET", "smart-private-tests")
        aws_workspace.records_table.cache_clear()
        file_store.cache_clear()
        files = file_store()
        files.client.create_bucket(Bucket=files.bucket)
        table = boto3.resource("dynamodb").create_table(
            TableName="records",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        profiles = {
            "admin": StaffProfile(id="admin", role="registrar", name="School Administrator", email="admin@example.test"),
            "adviser-one": StaffProfile(id="adviser-one", role="adviser", name="Adviser One", email="one@example.test"),
            "adviser-two": StaffProfile(id="adviser-two", role="adviser", name="Adviser Two", email="two@example.test"),
        }
        monkeypatch.setattr(aws_staff, "directory", lambda: list(profiles.values()))

        def actor(request: Request):
            return profiles[request.headers["x-test-actor"]]

        monkeypatch.setitem(workspace.dependency_overrides, aws_workspace.profile, actor)

        async def gateway(scope, receive, send):
            identity = dict(scope.get("headers", [])).get(b"x-test-actor", b"").decode()
            person = profiles.get(identity)
            if person is not None:
                scope["aws.event"] = {"requestContext": {"authorizer": {"jwt": {"claims": {
                    "token_use": "access", "sub": identity,
                    "cognito:groups": "[admin]" if person.role == "registrar" else "[adviser]",
                }}}}}
            await workspace(scope, receive, send)

        with TestClient(gateway, base_url="http://testserver/api/") as client:
            yield client, table
        aws_workspace.records_table.cache_clear()
        file_store.cache_clear()


def create_record(client):
    year = client.post("years", headers=ADMIN, json={"name": "2026-2027", "active": True})
    assert year.status_code == 201, year.text
    section = client.post("sections", headers=ADMIN, json={
        "year_id": year.json()["id"], "name": "Sampaguita", "grade_level": 10, "adviser_id": "adviser-one",
    })
    assert section.status_code == 201, section.text
    enrollment = client.post("history", headers=ADMIN, json={
        "section_id": section.json()["id"], "lrn": LRN, "full_name": "Sample Learner",
        "finals": [{"subject": "Mathematics", "grade": 90}], "status": "completed",
    })
    assert enrollment.status_code == 201, enrollment.text
    return section.json()["id"], enrollment.json()["id"]


def download(response):
    assert response.status_code == 200, response.text
    url = response.json()["url"]
    assert urlsplit(url).hostname == "smart-private-tests.s3.amazonaws.com"
    result = requests.get(url, timeout=5)
    assert result.status_code == 200, result.text
    return result.content


def test_aws_form_upload_and_download_permissions(application):
    client, _ = application
    section_id, enrollment_id = create_record(client)
    assert client.get("forms/templates", headers=ADVISER).json()["sf9"]["configured"]
    assert client.get("forms/templates/sf10/preview", headers=ADVISER).status_code == 403
    assert client.get(f"forms/sf9/{enrollment_id}", headers=OTHER).status_code == 404
    assert client.get(f"forms/sf10/{LRN}", headers=ADVISER).status_code == 403
    assert len(PdfReader(BytesIO(download(client.get(f"forms/sf9/sections/{section_id}", headers=ADVISER)))).pages)

    stream = BytesIO()
    canvas = Canvas(stream, pagesize=(300, 240))
    canvas.drawString(20, 200, "Custom template")
    canvas.showPage()
    canvas.save()
    sample = stream.getvalue()
    transfer = client.post("transfers", headers=ADMIN, json={
        "filename": "custom.pdf", "purpose": "template", "size": len(sample),
    }).json()
    posted = requests.post(transfer["url"], data=transfer["fields"], files={"file": ("custom.pdf", sample)}, timeout=5)
    assert posted.status_code == 204
    uploaded = client.post("forms/templates/sf9", headers=ADMIN, files={
        "template": (None, transfer["upload_id"]),
        "mapping": (None, '{"fields":[{"path":"full_name","page":1,"x":20,"y":50}]}'),
    })
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["page_count"] == 1
    rendered = download(client.get(f"forms/sf9/{enrollment_id}", headers=ADVISER))
    assert "Sample Learner" in PdfReader(BytesIO(rendered)).pages[0].extract_text()


def test_sf10_requests_release_history_and_signed_pdfs(application):
    client, table = application
    create_record(client)
    assert client.get("public/requests/options").json() == {"email_updates": False}
    assert client.post("public/requests/lrn-check", json={"lrn": LRN}).json() == {"matched": True}
    fields = {
        "lrn": LRN, "requester_name": "Sample Requester", "last_school_year": "2026-2027",
        "purpose": "School transfer", "receiving_school": "Another School",
    }
    intake = client.post("public/requests", json=fields)
    assert intake.status_code == 201, intake.text
    ticket = intake.json()["ticket"]
    pending = client.post("public/requests/status", json={"ticket": ticket.lower()})
    assert pending.status_code == 200 and not pending.json()["pdf_available"]
    assert pending.json()["masked_requester_name"] != fields["requester_name"]
    assert LRN not in pending.text and "Sample Learner" not in pending.text
    assert client.get("requests", headers=ADVISER).status_code == 403
    assert client.get("requests").status_code == 401
    request_id = client.get("requests?q=learner", headers=ADMIN).json()[0]["id"]
    path = f"requests/{request_id}"
    assert client.post("public/requests/pdf", json={"ticket": ticket, "access_code": "wrong"}).status_code == 404
    assert client.delete(f"{path}/history/1", headers=ADMIN).status_code == 409
    assert client.patch(path, headers=ADMIN, json={"status": "Processing"}).status_code == 200
    edited = client.patch(f"{path}/history/2", headers=ADMIN, json={"description": "Review in progress"})
    assert edited.json()["description"] == "Review in progress"
    assert client.delete(f"{path}/history/2", headers=ADMIN).json()["status"] == "Pending"
    assert client.patch(path, headers=ADMIN, json={"status": "Processing"}).status_code == 200
    assert client.patch(path, headers=ADMIN, json={"status": "Ready for Release"}).status_code == 200
    assert client.get(f"{path}/release-readiness", headers=ADMIN).status_code == 204
    release = {"status": "Released", "recipient": "Verified Recipient", "recipient_contact": "09123456789"}
    released = client.patch(path, headers=ADMIN, json=release)
    assert released.status_code == 200, released.text
    assert "document_key" not in released.json() and "recipient_contact" not in released.json()
    assert client.patch(path, headers=ADMIN, json=release).status_code == 200
    code = client.get(f"{path}/delivery", headers=ADMIN).json()["access_code"]
    assert client.post(f"{path}/delivery", headers=ADMIN).json()["access_code"] == code
    audit = client.get("release-audit", headers=ADMIN).json()
    assert audit[0]["recipient_contact"] == release["recipient_contact"]
    assert [event["status"] for event in client.get(f"{path}/history", headers=ADMIN).json()] == [
        "Pending", "Processing", "Ready for Release", "Released",
    ]
    public_pdf = download(client.post("public/requests/pdf", json={"ticket": ticket, "access_code": code}))
    assert public_pdf == download(client.get(f"release-audit/{request_id}/pdf", headers=ADMIN))
    assert public_pdf == download(client.get(f"{path}/pdf", headers=ADMIN))
    assert client.post("public/requests/status", json={"ticket": ticket}).json()["pdf_available"]
    assert table.get_item(Key=request_key(request_id))["Item"]["document_key"].startswith("files/")


def test_bulk_masterlist_is_invisible_until_all_dynamo_pages_are_committed(application, monkeypatch):
    client, _ = application
    section_id, _ = create_record(client)
    workbook = workbook_response(
        "masterlist.xlsx", ("lrn", "full_name"),
        ((f"{row:012d}", f"Synthetic Learner {row}") for row in range(1, 41)), (),
    )
    table = aws_workspace.records_table()
    execute = table.meta.client.transact_write_items
    staging_pages = []

    def observe(**args):
        operations = args["TransactItems"]
        if any("ConditionCheck" in operation for operation in operations):
            staging_pages.append(len(operations))
            assert len(AcademicStore(table).class_records(section_id)) == 1
        return execute(**args)

    monkeypatch.setattr(table.meta.client, "transact_write_items", observe)
    result = client.post(f"sections/{section_id}/masterlist", headers=ADVISER, files={
        "file": ("masterlist.xlsx", workbook.body),
    })
    assert result.status_code == 200, result.text
    assert len(staging_pages) > 1
    assert len(AcademicStore(table).class_records(section_id)) == 41
