from io import BytesIO
from urllib.parse import urlsplit

import pytest
import requests
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from botocore.stub import Stubber

from app import aws_releases, aws_staff, aws_workspace
from app.aws_academic_storage import CONTROL, SECTIONS, AcademicStore, roster_key, section_name_prefix, signatories_key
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
        def assigned_staff(subject: str):
            assignee = profiles.get(subject)
            if assignee is None or aws_workspace.staff_access_revoked(subject):
                raise HTTPException(422, "Choose an enabled Cognito user in the adviser or admin group.")
            return assignee

        monkeypatch.setattr(aws_staff, "require_section_assignee", assigned_staff)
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


@pytest.mark.parametrize("delivery_fails", [False, True])
@pytest.mark.parametrize(("role", "staff_group"), [("adviser", "adviser"), ("registrar", "admin")])
def test_staff_invitation_provisions_role_and_section_before_email(application, monkeypatch, delivery_fails, role, staff_group):
    client, _ = application
    pool_id = "us-east-1_pool"
    monkeypatch.setenv("SMART_COGNITO_POOL_ID", pool_id)
    year = client.post("years", headers=ADMIN, json={"name": "2026-2027", "active": True}).json()
    section = client.post("sections", headers=ADMIN, json={
        "year_id": year["id"], "name": "Sampaguita", "grade_level": 10,
    }).json()
    subject = "staff-subject"
    canonical_username = "cognito-username"
    email = "maria@example.com"
    account = {"UserPoolId": pool_id, "Username": canonical_username}
    attributes = [
        {"Name": "email", "Value": email},
        {"Name": "email_verified", "Value": "true"},
        {"Name": "given_name", "Value": "Maria"},
        {"Name": "family_name", "Value": "Santos"},
    ]
    user = {
        "Username": canonical_username, "Attributes": [*attributes, {"Name": "sub", "Value": subject}],
        "Enabled": True, "UserStatus": "FORCE_CHANGE_PASSWORD",
    }
    cognito = boto3.client("cognito-idp")
    monkeypatch.setattr(aws_staff, "cognito_client", lambda: cognito)
    payload = {"first_name": " Maria ", "last_name": "Santos", "email": email, "role": role, "section_id": section["id"]}
    with Stubber(cognito) as stub:
        stub.add_response("admin_create_user", {"User": user}, {
            "UserPoolId": pool_id, "Username": email, "MessageAction": "SUPPRESS", "UserAttributes": attributes,
        })
        stub.add_response("admin_add_user_to_group", {}, account | {"GroupName": staff_group})
        delivery = account | {
            "MessageAction": "RESEND",
            "DesiredDeliveryMediums": ["EMAIL"],
            "UserAttributes": [{"Name": "email", "Value": email}],
        }
        if delivery_fails:
            stub.add_client_error("admin_create_user", "CodeDeliveryFailureException", expected_params=delivery)
        else:
            stub.add_response("admin_create_user", {"User": user}, delivery)
        response = client.post("staff/invitations", headers=ADMIN, json=payload)
        if delivery_fails:
            assert response.status_code == 502 and "Resend it" in response.json()["detail"]
        else:
            assert response.status_code == 201
            assert response.json() == {"invitation_sent": True, "local_password": None}

        assert AcademicStore().section(section["id"])["adviser_id"] == subject
        for group in ("admin", "adviser"):
            stub.add_response("list_users_in_group", {"Users": [user] if group == staff_group else []},
                              {"UserPoolId": pool_id, "GroupName": group})
        directory = client.get("staff/directory", headers=ADMIN)
        assert directory.status_code == 200 and directory.json() == [{
            "id": subject, "name": "Maria Santos", "email": email, "role": role,
            "status": "pending", "can_resend": True,
            "sections": [{key: section[key] for key in ("id", "year_id", "name", "grade_level")}],
        }]
        stub.assert_no_pending_responses()


def test_staff_invitations_and_directory_are_admin_only(application):
    client, _ = application
    payload = {"first_name": "Maria", "last_name": "Santos", "email": "maria@example.com", "role": "adviser"}
    for headers, status in ((ADVISER, 403), ({}, 401)):
        assert client.get("staff/directory", headers=headers).status_code == status
        assert client.post("staff/invitations", headers=headers, json=payload).status_code == status
        assert client.post("staff/invitations/subject/resend", headers=headers).status_code == status
        assert client.delete("staff/subject", headers=headers).status_code == status


def test_admin_can_replace_and_remove_section_assignments_without_removing_records(application):
    client, _ = application
    source, _ = create_record(client)
    year = client.get("years", headers=ADMIN).json()[0]["id"]
    target = client.post("sections", headers=ADMIN, json={
        "year_id": year, "name": "Jasmine", "grade_level": 9,
    }).json()["id"]
    assert client.get(f"sections/{source}/students?summary=true", headers=ADMIN).json() == {"has_records": True}
    assert client.get(f"sections/{target}/students?summary=true", headers=ADMIN).json() == {"has_records": False}
    assert client.get(f"sections/{target}/students?summary=true", headers=ADVISER).status_code == 404

    endpoint = f"sections/{target}/adviser"
    replace = {"adviser_id": "adviser-one", "expected_adviser_id": None, "replace_section_id": source}
    assert client.put(endpoint, json=replace, headers=ADVISER).status_code == 403
    assert client.put(endpoint, json=replace, headers=ADMIN).json()["adviser_id"] == "adviser-one"
    sections = client.get("sections", headers=ADVISER).json()
    assert [section["id"] for section in sections] == [target]
    assert client.get(f"sections/{source}/students?summary=true", headers=ADMIN).json() == {"has_records": True}
    assert client.put(endpoint, json=replace, headers=ADMIN).status_code == 409
    remove = {"adviser_id": None, "expected_adviser_id": "adviser-one"}
    assert client.put(endpoint, json=remove, headers=ADMIN).json()["adviser_id"] is None
    assert client.get("sections", headers=ADVISER).json() == []

    assign_admin = {"adviser_id": "admin", "expected_adviser_id": None}
    assert client.put(endpoint, json=assign_admin, headers=ADVISER).status_code == 403
    assert client.put(endpoint, json=assign_admin, headers=ADMIN).json()["adviser_id"] == "admin"
    assert {section["id"] for section in client.get("sections", headers=ADMIN).json()} == {source, target}


def test_staff_deletion_revokes_existing_token_and_allows_cognito_retry(application, monkeypatch):
    client, _ = application
    pool_id = "us-east-1_pool"
    monkeypatch.setenv("SMART_COGNITO_POOL_ID", pool_id)
    section_id, enrollment_id = create_record(client)
    year = client.post("years", headers=ADMIN, json={"name": "2027-2028"}).json()
    next_section_id = client.post("sections", headers=ADMIN, json={
        "year_id": year["id"], "name": "Jasmine", "grade_level": 9, "adviser_id": "adviser-one",
    }).json()["id"]
    assert client.get("years", headers=ADVISER).status_code == 200
    assert client.delete("staff/admin", headers=ADMIN).status_code == 409
    cognito = boto3.client("cognito-idp")
    monkeypatch.setattr(aws_staff, "cognito_client", lambda: cognito)
    account = {"UserPoolId": pool_id, "Username": "canonical-adviser"}
    user = {
        "Username": account["Username"], "Enabled": True, "UserStatus": "CONFIRMED",
        "Attributes": [{"Name": "sub", "Value": "adviser-one"}, {"Name": "email", "Value": "one@example.com"}],
    }

    with Stubber(cognito) as stub:
        for group, users in (("admin", []), ("adviser", [user])):
            stub.add_response("list_users_in_group", {"Users": users}, {"UserPoolId": pool_id, "GroupName": group})
        for retry in (False, True):
            stub.add_response("admin_get_user", {key: value for key, value in user.items() if key != "Attributes"} |
                              {"UserAttributes": user["Attributes"]}, account)
            stub.add_response("admin_list_groups_for_user", {"Groups": [{"GroupName": "adviser"}]}, account)
            if retry:
                stub.add_response("admin_delete_user", {}, account)
            else:
                stub.add_client_error("admin_delete_user", "TooManyRequestsException", expected_params=account)
            response = client.delete("staff/adviser-one", headers=ADMIN)
            assert response.status_code == (204 if retry else 502), response.text
            assert client.get("years", headers=ADVISER).status_code == 401
            assert client.get("years", headers=OTHER).status_code == 200
            assert AcademicStore().section(section_id)["adviser_id"] is None
            assert AcademicStore().section(next_section_id)["adviser_id"] is None
            assert AcademicStore().enrollment(enrollment_id)["section_id"] == section_id
        stub.assert_no_pending_responses()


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
    assert download(client.get("forms/templates/sf10/preview", headers=ADVISER)).startswith(b"%PDF")
    assert client.get(f"forms/sf9/{enrollment_id}", headers=OTHER).status_code == 404
    assert client.get(f"forms/sf10/{LRN}", headers=OTHER).status_code == 404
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


@pytest.mark.parametrize("kind", ["sf1", "sf9", "sf10"])
def test_aws_adviser_previews_follow_admin_template_updates(application, kind):
    client, _ = application
    path = f"forms/templates/{kind}"
    preview_path = f"{path}/preview"
    original = client.get(preview_path, headers=ADVISER).json()["url"]
    for label in ("First replacement", "Second replacement"):
        buffer = BytesIO()
        canvas = Canvas(buffer, pagesize=(300, 240))
        canvas.drawString(20, 200, label)
        canvas.showPage()
        canvas.save()
        files = {"template": ("blank.pdf", buffer.getvalue(), "application/pdf")}
        if kind != "sf1":
            files["mapping"] = (None, '{"fields":[{"path":"full_name","page":1,"x":20,"y":50}]}')
        assert client.post(path, headers=ADVISER, files=files).status_code == 403
        assert client.post(path, headers=ADMIN, files=files).status_code == 200
        preview = client.get(preview_path, headers=ADVISER)
        assert urlsplit(preview.json()["url"]).path != urlsplit(original).path
        assert label in PdfReader(BytesIO(download(preview))).pages[0].extract_text()
        original = preview.json()["url"]


def test_aws_sf1_import_accepts_staged_legacy_workbook(application, sf1_file):
    client, _ = application
    year = client.post("years", headers=ADMIN, json={"name": "2026-2027"}).json()["id"]
    filename, body = sf1_file()
    transfer = client.post("transfers", headers=ADMIN, json={
        "filename": filename, "purpose": "spreadsheet", "size": len(body),
    }).json()
    assert transfer["fields"]["Content-Type"] == "application/vnd.ms-excel"
    posted = requests.post(transfer["url"], data=transfer["fields"], files={"file": (filename, body)}, timeout=5)
    assert posted.status_code == 204
    files = {"file": (None, transfer["upload_id"])}
    response = client.post(f"years/{year}/masterlist?detect_grades=true", headers=ADMIN, files=files)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["section_created"] and saved["created"] == 2 and "grade_terms" not in saved
    section = saved["section"]["id"]
    assert client.post(f"sections/{section}/masterlist", headers=ADMIN, files=files).json() == {
        "created": 0, "unchanged": 2,
    }


def test_sf10_requests_release_history_and_signed_pdfs(application, monkeypatch):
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
    with monkeypatch.context() as patch:
        patch.setattr(aws_releases, "now", lambda: "2026-03-01T16:00:00.000000+00:00")
        released = client.patch(path, headers=ADMIN, json=release)
    assert released.status_code == 200, released.text
    assert "document_key" not in released.json() and "recipient_contact" not in released.json()
    assert client.patch(path, headers=ADMIN, json=release).status_code == 200
    code = client.get(f"{path}/delivery", headers=ADMIN).json()["access_code"]
    assert client.post(f"{path}/delivery", headers=ADMIN).json()["access_code"] == code
    audit = client.get("release-audit", headers=ADMIN).json()
    assert audit[0]["recipient_contact"] == release["recipient_contact"]
    dynamodb = aws_workspace.records_table().meta.client
    query = dynamodb.query
    queries = []

    def observe(**request):
        queries.append(request)
        return query(**request)

    with monkeypatch.context() as patch:
        patch.setattr(dynamodb, "query", observe)
        assert client.get("requests?limit=1", headers=ADMIN).json()[0]["id"] == request_id
        assert client.get("release-audit?limit=1", headers=ADMIN).json() == audit
        assert client.get("requests?status=Released&q=learner", headers=ADMIN).json()[0]["id"] == request_id
        assert client.get("requests?status=Pending&q=learner", headers=ADMIN).json() == []
    assert [query["Limit"] for query in queries[:2]] == [1, 1]
    assert all(query["FilterExpression"] == "#status = :status" for query in queries[2:])
    later = client.post("public/requests", json=fields).json()
    queue = client.get("requests?include_released=false&limit=1&order=oldest", headers=ADMIN).json()
    assert queue[0]["id"] > request_id and queue[0]["ticket"] == later["ticket"]
    assert client.get("requests?include_released=false&offset=1", headers=ADMIN).json() == []
    assert client.get("requests?include_released=false&status=Released", headers=ADMIN).json() == []
    assert client.get(path, headers=ADMIN).json()["status"] == "Released"
    assert client.get(path, headers=ADVISER).status_code == 403
    assert client.get("release-audit?start=2026-03-02&end=2026-03-02&q=verified", headers=ADMIN).json() == audit
    assert client.get("release-audit?end=2026-03-01", headers=ADMIN).json() == []
    assert client.get("release-audit?start=2026-03-03", headers=ADMIN).json() == []
    assert client.get("release-audit?start=2026-03-03&end=2026-03-02", headers=ADMIN).status_code == 422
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
            assert len(AcademicStore(table).roster(section_id)) == 1
        return execute(**args)

    monkeypatch.setattr(table.meta.client, "transact_write_items", observe)
    result = client.post(f"sections/{section_id}/masterlist", headers=ADVISER, files={
        "file": ("masterlist.xlsx", workbook.body),
    })
    assert result.status_code == 200, result.text
    assert len(staging_pages) > 1
    assert len(AcademicStore(table).class_records(section_id)) == 41


def test_aws_adviser_sf10_only_renders_assigned_locked_history(application):
    client, table = application
    section_id, _ = create_record(client)
    year = client.post("years", headers=ADMIN, json={"name": "2025-2026"}).json()
    prior = client.post("sections", headers=ADMIN, json={
        "year_id": year["id"], "name": "Prior section", "grade_level": 9, "adviser_id": "adviser-two",
    })
    assert prior.status_code == 201
    prior_id = prior.json()["id"]
    historical = client.post("history", headers=ADMIN, json={
        "section_id": prior_id, "lrn": LRN, "full_name": "Sample Learner",
        "finals": [{"subject": "Mathematics", "grade": 86}], "status": "active",
    })
    assert historical.status_code == 201, historical.text
    path = f"forms/sf10/{LRN}"
    batch = f"forms/sf10/sections/{section_id}"

    def text(response):
        return " ".join(page.extract_text() for page in PdfReader(BytesIO(download(response))).pages)

    adviser_pdf = text(client.get(path, headers=ADVISER))
    assert "2026-2027" in adviser_pdf and "2025-2026" not in adviser_pdf
    assert text(client.get(batch, headers=ADVISER)) == adviser_pdf
    assert "2025-2026" in text(client.get(path, headers=ADMIN))
    assert client.get(batch, headers=OTHER).status_code == 404
    assert client.get(f"forms/sf10/sections/{prior_id}", headers=ADVISER).status_code == 404
    assert AcademicStore(table).student_history(LRN, staff=aws_workspace.StaffIdentity(
        subject="unassigned", role="adviser",
    )) == []


@pytest.mark.parametrize("form_type", ["sf9", "sf10"])
def test_class_pdfs_lookup_shared_year_and_signatories_once(application, monkeypatch, form_type):
    client, _ = application
    section_id, _ = create_record(client)
    second = client.post("history", headers=ADMIN, json={
        "section_id": section_id, "lrn": "012345678902", "full_name": "Second Learner",
        "finals": [{"subject": "Mathematics", "grade": 87}], "status": "active",
    })
    assert second.status_code == 201, second.text
    dynamodb = aws_workspace.records_table().meta.client
    get_item, batch_get = dynamodb.get_item, dynamodb.batch_get_item
    reads = []

    def observe_get(**request):
        reads.append((request["Key"]["pk"], request["Key"]["sk"]))
        return get_item(**request)

    def observe_batch(**request):
        reads.extend((key["pk"], key["sk"]) for keys in request["RequestItems"].values() for key in keys["Keys"])
        return batch_get(**request)

    monkeypatch.setattr(dynamodb, "get_item", observe_get)
    monkeypatch.setattr(dynamodb, "batch_get_item", observe_batch)
    response = client.get(f"forms/{form_type}/sections/{section_id}", headers=ADVISER)
    pdf = PdfReader(BytesIO(download(response)))
    text = " ".join(page.extract_text() for page in pdf.pages)
    assert "Sample Learner" in text and "Second Learner" in text
    assert reads.count((aws_workspace.YEARS_PARTITION, "YEAR#2026")) == 1
    assert reads.count(signatories_key(section_id)) == 1


def test_section_listing_queries_only_the_requested_year(application, monkeypatch):
    client, _ = application
    section_id, _ = create_record(client)
    previous_year = client.post("years", headers=ADMIN, json={"name": "2025-2026"}).json()["id"]
    assert client.post("sections", headers=ADMIN, json={
        "year_id": previous_year, "name": "Prior section", "grade_level": 9, "adviser_id": "adviser-one",
    }).status_code == 201
    dynamodb = aws_workspace.records_table().meta.client
    query = dynamodb.query
    queries = []

    def observe(**request):
        queries.append(request["ExpressionAttributeValues"])
        return query(**request)

    monkeypatch.setattr(dynamodb, "query", observe)
    response = client.get("sections?year_id=2026", headers=ADVISER)
    assert response.status_code == 200 and [row["id"] for row in response.json()] == [section_id]
    assert queries == [{":partition": SECTIONS, ":prefix": section_name_prefix(2026)}]
    assert client.get("sections?year_id=2026", headers=OTHER).json() == []


def test_roster_backfill_preserves_legacy_and_projected_learners(application):
    client, table = application
    section_id, enrollment_id = create_record(client)
    path = f"sections/{section_id}"
    workbook = workbook_response("masterlist.xlsx", ("lrn", "full_name"), [("012345678902", "Sample Other")], ())
    response = client.post(f"{path}/masterlist", headers=ADMIN, files={"file": ("masterlist.xlsx", workbook.body)})
    assert response.status_code == 200, response.text

    store = AcademicStore(table)
    key = roster_key(section_id, enrollment_id)
    mutation = store.begin()
    mutation.put(key, {"id": enrollment_id})
    mutation.commit()
    revision_key = dict(zip(("pk", "sk"), CONTROL))

    def revision():
        return table.get_item(Key=revision_key)["Item"]["revision"]

    expected = client.get(f"{path}/students", headers=ADVISER).json()
    assert len(expected) == 2
    assert client.post(f"{path}/students/lookup", headers=ADVISER, json={"query": LRN}).json() == {
        "learner": {"id": enrollment_id, "lrn": LRN, "full_name": "Sample Learner"}, "ambiguous": False,
    }
    assert client.post(f"{path}/students/lookup", headers=ADVISER, json={"query": "Sample"}).json() == {
        "learner": None, "ambiguous": True,
    }

    previous = revision()
    assert store.backfill_roster(section_id) == 1 and revision() == previous
    assert store.get(key) == {"id": enrollment_id}
    assert store.backfill_roster(section_id, apply=True) == 1 and revision() == previous + 1
    assert store.backfill_roster(section_id, apply=True) == 0 and revision() == previous + 1
    assert store.get(key)["full_name"] == "Sample Learner"
    assert client.get(f"{path}/students", headers=ADVISER).json() == expected


def test_roster_lookup_reflects_lock_promotion_rename_and_adviser_access(application):
    client, _ = application
    sections = []
    for year_name, name, grade, adviser in (
        ("2025-2026", "Courage", 8, "adviser-one"),
        ("2026-2027", "Hope", 9, "adviser-two"),
    ):
        year = client.post("years", headers=ADMIN, json={"name": year_name})
        assert year.status_code == 201, year.text
        section = client.post("sections", headers=ADMIN, json={
            "year_id": year.json()["id"], "name": name, "grade_level": grade, "adviser_id": adviser,
        })
        assert section.status_code == 201, section.text
        sections.append(f"sections/{section.json()['id']}")
    prior, current = sections

    def upload(path, name):
        workbook = workbook_response("masterlist.xlsx", ("lrn", "full_name"), [(LRN, name)], ())
        return client.post(f"{path}/masterlist", headers=ADMIN, files={"file": ("masterlist.xlsx", workbook.body)})

    assert upload(prior, "Sample Learner").status_code == 200
    original = client.get(f"{prior}/students", headers=ADVISER).json()[0]
    enrollment = f"enrollments/{original['id']}"
    assert not original["locked"]
    locked = client.post(f"{enrollment}/lock", headers=ADMIN, json={"finals": [{"subject": "Mathematics", "grade": 90}]})
    assert locked.status_code == 200, locked.text
    assert client.get(f"{prior}/students", headers=ADVISER).json()[0]["locked"] is True
    promoted = client.post(f"{enrollment}/promote", headers=ADMIN, json={"section_id": int(current.split("/")[-1])})
    assert promoted.status_code == 200, promoted.text
    assert client.get(f"{prior}/students", headers=ADVISER).json()[0]["status"] == "promoted"
    rename = upload(current, "Corrected Learner")
    assert rename.json()["profiles_updated"] == 1

    for path, actor, blocked in ((prior, ADVISER, OTHER), (current, OTHER, ADVISER)):
        students = client.get(f"{path}/students", headers=actor).json()
        assert len(students) == 1 and students[0]["full_name"] == "Corrected Learner"
        assert client.get(f"{path}/students", headers=blocked).status_code == 404
        for query in (LRN, "Correct Lear"):
            result = client.post(f"{path}/students/lookup", headers=actor, json={"query": query})
            assert result.json()["learner"]["id"] == students[0]["id"]
        assert client.post(f"{path}/students/lookup", headers=blocked, json={"query": LRN}).status_code == 404

    for actor, expected_year, expected_section, locked in (
        (ADVISER, "2025-2026", "Courage", True),
        (OTHER, "2026-2027", "Hope", False),
        (ADMIN, "2026-2027", "Hope", False),
    ):
        for query in (LRN, "rected lear"):
            result = client.post("students/lookup", headers=actor, json={"query": query})
            assert result.status_code == 200, result.text
            assert result.json() == {"learners": [{
                "full_name": "Corrected Learner", "school_year": expected_year,
                "section_name": expected_section, "grade_level": 8 if locked else 9, "locked": locked,
            }], "has_more": False}
