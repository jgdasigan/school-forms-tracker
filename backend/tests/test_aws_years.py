import pytest
from fastapi import HTTPException

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from app import aws_workspace


@moto.mock_aws
def test_create_and_activate_preserves_existing_dynamodb_years(monkeypatch):
    table = boto3.resource("dynamodb", region_name="ap-southeast-2").create_table(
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
    table.put_item(Item={**aws_workspace.year_key(2026), "id": 2026, "name": "2026-2027"})
    monkeypatch.setattr(aws_workspace, "records_table", lambda: table)
    admin = aws_workspace.StaffIdentity(subject="cognito-sub", role="registrar")

    created = aws_workspace.create_year(aws_workspace.YearCreate(name="SY 2027 — 2028", active=True), admin)
    assert created.model_dump() == {"id": 2027, "name": "2027-2028", "active": True, "start_year": 2027}
    with pytest.raises(HTTPException) as duplicate:
        aws_workspace.create_year(aws_workspace.YearCreate(name="2026-2027", active=True), admin)
    assert duplicate.value.status_code == 409
    assert [(year.id, year.start_year, year.active) for year in aws_workspace.list_years(admin)] == [
        (2027, 2027, True), (2026, 2026, False),
    ]
