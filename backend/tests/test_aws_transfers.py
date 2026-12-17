import base64
import json
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from app import aws_transfers
from app.aws_files import S3Files
from app.aws_workspace import StaffIdentity, staff_identity

ADMIN = StaffIdentity(subject="admin", role="registrar")
ADVISER = StaffIdentity(subject="adviser", role="adviser")
OTHER_ADVISER = StaffIdentity(subject="other-adviser", role="adviser")


@pytest.fixture
def resources(monkeypatch):
    with moto.mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="private-test-files")
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        files = S3Files(s3, "private-test-files")
        monkeypatch.setattr(aws_transfers, "file_store", lambda: files)
        monkeypatch.setattr(aws_transfers, "records_table", lambda: table)
        yield table, files


def test_upload_requires_same_owner_purpose_and_unexpired_intent(resources):
    table, files = resources
    result = aws_transfers.create_upload(
        aws_transfers.UploadRequest(filename="Examples\\lesson.PDF", purpose="lesson", size=12),
        ADVISER,
    )
    policy = json.loads(base64.b64decode(result.fields["policy"]))
    assert ["content-length-range", 1, 12] in policy["conditions"]
    assert {"Content-Type": "application/pdf"} in policy["conditions"]
    assert result.fields["key"] == f"uploads/{result.upload_id}"
    files.client.put_object(
        Bucket=files.bucket, Key=result.fields["key"], Body=b"%PDF-example", ContentType="application/pdf",
    )

    upload = aws_transfers.read_staff_upload(ADVISER, result.upload_id, "lesson")
    assert upload.filename == "lesson.pdf"
    assert upload.as_upload_file().file.read() == b"%PDF-example"

    for owner, purpose in ((OTHER_ADVISER, "lesson"), (ADVISER, "template")):
        with pytest.raises(HTTPException) as rejection:
            aws_transfers.read_staff_upload(owner, result.upload_id, purpose)
        assert rejection.value.status_code == 409

    table.update_item(
        Key=aws_transfers.upload_key(ADVISER, result.upload_id),
        UpdateExpression="SET upload_expires_at = :expired",
        ExpressionAttributeValues={":expired": 1},
    )
    with pytest.raises(HTTPException) as expired:
        aws_transfers.read_staff_upload(ADVISER, result.upload_id, "lesson")
    assert expired.value.status_code == 409


def test_template_upload_requires_registrar_and_checks_size(resources):
    _, files = resources
    request = aws_transfers.UploadRequest(filename="template.pdf", purpose="template", size=12)
    with pytest.raises(HTTPException) as forbidden:
        aws_transfers.create_upload(request, ADVISER)
    assert forbidden.value.status_code == 403

    result = aws_transfers.create_upload(request, ADMIN)
    files.client.put_object(
        Bucket=files.bucket, Key=result.fields["key"], Body=b"%PDF-", ContentType="application/pdf",
    )
    with pytest.raises(HTTPException) as shorter:
        aws_transfers.read_staff_upload(ADMIN, result.upload_id, "template")
    assert shorter.value.status_code == 422


@pytest.mark.parametrize(("filename", "size", "status"), [
    ("lesson.exe", 1024, 422),
    ("lesson.pdf", 10 * 1024 * 1024 + 1, 413),
])
def test_upload_rejects_disallowed_files_before_minting_a_post(filename, size, status):
    request = aws_transfers.UploadRequest(filename=filename, purpose="lesson", size=size)
    with pytest.raises(HTTPException) as invalid:
        aws_transfers.create_upload(request, ADVISER)
    assert invalid.value.status_code == status


def test_spreadsheet_routes_handle_s3_references_and_existing_multipart_uploads(resources):
    _, files = resources
    app = FastAPI()
    app.dependency_overrides[staff_identity] = lambda: ADVISER

    @app.post("/import")
    def import_sheet(file: Annotated[UploadFile, Depends(aws_transfers.spreadsheet_upload)]):
        return {"filename": file.filename, "size": len(file.file.read())}

    body = b"workbook"
    result = aws_transfers.create_upload(
        aws_transfers.UploadRequest(filename="grades.xlsx", purpose="spreadsheet", size=len(body)), ADVISER,
    )
    files.client.put_object(
        Bucket=files.bucket, Key=result.fields["key"], Body=body, ContentType=result.fields["Content-Type"],
    )
    with TestClient(app) as client:
        expected = {"filename": "grades.xlsx", "size": len(body)}
        assert client.post("/import", files={"file": (None, result.upload_id)}).json() == expected
        assert client.post("/import", files={"file": ("grades.xlsx", body)}).json() == expected
