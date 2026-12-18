from types import SimpleNamespace

import pytest
from fastapi import HTTPException

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from botocore.exceptions import ClientError

from app import aws_staff, aws_staff_directory, aws_workspace
from app.staff_domain import StaffInvitation


class GroupNotFound(Exception):
    pass


def person(subject, name, *, enabled=True, status="CONFIRMED"):
    return {
        "Username": f"username-{subject}",
        "Enabled": enabled,
        "UserStatus": status,
        "Attributes": [
            {"Name": "sub", "Value": subject},
            {"Name": "email", "Value": f"{subject}@example.test"},
            {"Name": "given_name", "Value": name},
        ],
    }


@pytest.fixture
def groups(monkeypatch):
    users = {
        "admin": [[person("overlap", "Admin")]],
        "adviser": [[person("overlap", "Admin"), person("disabled", "Disabled", enabled=False)], [
            person("adviser", "Adviser"),
        ]],
    }

    def pages(*, UserPoolId, GroupName):
        assert UserPoolId == "us-east-1_pool"
        if GroupName not in users:
            raise GroupNotFound
        yield from ({"Users": page} for page in users[GroupName])

    def get_paginator(operation):
        if operation == "list_users_in_group":
            return SimpleNamespace(paginate=pages)
        assert operation == "admin_list_groups_for_user"
        return SimpleNamespace(paginate=lambda *, UserPoolId, Username: [{
            "Groups": [{"GroupName": group} for group, group_pages in users.items()
                       if any(user["Username"] == Username for page in group_pages for user in page)],
        }])

    def get_user(*, UserPoolId, Username):
        user = next(user for group in users.values() for page in group for user in page if user["Username"] == Username)
        return user | {"UserAttributes": user["Attributes"]}

    client = SimpleNamespace(
        get_paginator=get_paginator,
        admin_get_user=get_user,
        exceptions=SimpleNamespace(ResourceNotFoundException=GroupNotFound),
    )
    monkeypatch.setenv("SMART_COGNITO_POOL_ID", "us-east-1_pool")
    monkeypatch.setattr(aws_staff, "cognito_client", lambda: client)
    monkeypatch.setattr(aws_staff, "staff_access_revoked", lambda _subject: False)
    with moto.mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="records",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(aws_workspace, "records_table", lambda: table)
        yield users


def test_directory_uses_cognito_subs_and_consistent_role_precedence(groups):
    assert [(user.id, user.role) for user in aws_staff.directory()] == [
        ("overlap", "registrar"), ("adviser", "adviser"),
    ]
    assert aws_staff.require_section_assignee("adviser").name == "Adviser"
    assert aws_staff.require_section_assignee("overlap").role == "registrar"
    for subject in ("disabled", "missing"):
        with pytest.raises(HTTPException) as unavailable:
            aws_staff.require_section_assignee(subject)
        assert unavailable.value.status_code == 422


def test_an_administrator_only_pool_can_list_staff(groups):
    del groups["adviser"]
    assert [user.id for user in aws_staff.directory()] == ["overlap"]


def test_directory_reuses_dynamodb_across_requests_and_updates_first_sign_in(groups, monkeypatch):
    groups["adviser"][1].append(person("pending", "Pending", status="FORCE_CHANGE_PASSWORD"))
    assert aws_staff._staff_member("pending").can_resend
    assert {user.id for user in aws_staff.directory()} == {"overlap", "adviser", "pending"}

    def only_targeted_calls(operation):
        assert operation == "admin_list_groups_for_user"
        return SimpleNamespace(paginate=lambda **_args: [{"Groups": [{"GroupName": "adviser"}]}])

    monkeypatch.setattr(aws_staff.cognito_client(), "get_paginator", only_targeted_calls)
    aws_staff_directory.DirectoryStore().mark_signed_in("pending")
    pending = next(member for member in aws_staff._members() if member.profile.id == "pending")
    assert pending.cognito_status == "CONFIRMED"
    assert {user.id for user in aws_staff.directory()} == {"overlap", "adviser", "pending"}
    # Resend still consults the live Cognito account rather than trusting a cached status.
    groups["adviser"][1][-1]["UserStatus"] = "CONFIRMED"
    with pytest.raises(HTTPException) as unavailable:
        aws_staff.resend_invitation("pending", None)
    assert unavailable.value.status_code == 409


def test_directory_refresh_lease_serves_existing_snapshot_and_invalidation_reloads(groups, monkeypatch):
    now = 100000
    monkeypatch.setattr(aws_staff_directory, "time", lambda: now)
    store = aws_staff_directory.DirectoryStore()
    assert [user.id for user in aws_staff.directory()] == ["overlap", "adviser"]
    now += aws_staff_directory.FRESH_SECONDS + 1
    store.table.update_item(Key=store.pointer, UpdateExpression="SET refresh_until = :lease",
                            ExpressionAttributeValues={":lease": now + 15})
    groups["adviser"][1].append(person("new", "New Adviser"))
    assert {user.id for user in aws_staff.directory()} == {"overlap", "adviser"}
    store.invalidate()
    assert {user.id for user in aws_staff.directory()} == {"overlap", "adviser", "new"}


def test_resend_uses_canonical_username_and_email_for_pending_staff(groups, monkeypatch):
    groups["adviser"][1].append(person("pending", "Pending", status="FORCE_CHANGE_PASSWORD"))
    groups["adviser"][1].append(person("unconfirmed", "Unconfirmed", status="UNCONFIRMED"))
    groups["adviser"][1].append(person("blocked", "Blocked", enabled=False, status="FORCE_CHANGE_PASSWORD"))
    groups["adviser"][1].append(person("revoked", "Revoked", status="FORCE_CHANGE_PASSWORD"))
    sent = []
    monkeypatch.setattr(aws_staff.cognito_client(), "admin_create_user", lambda **args: sent.append(args), raising=False)
    monkeypatch.setattr(aws_staff, "staff_access_revoked", lambda subject: subject == "revoked")

    assert aws_staff.resend_invitation("pending", None).invitation_sent
    for subject, status, detail in (
        ("adviser", 409, "Use password recovery"),
        ("unconfirmed", 409, "needs Cognito confirmation"),
        ("blocked", 409, "account is disabled"),
        ("revoked", 409, "revoked access"),
        ("missing", 404, "Staff account not found"),
    ):
        with pytest.raises(HTTPException) as unavailable:
            aws_staff.resend_invitation(subject, None)
        assert unavailable.value.status_code == status
        assert detail in unavailable.value.detail
    assert sent == [{
        "UserPoolId": "us-east-1_pool", "Username": "username-pending",
        "MessageAction": "RESEND", "DesiredDeliveryMediums": ["EMAIL"],
        "UserAttributes": [{"Name": "email", "Value": "pending@example.test"}],
    }]


@pytest.mark.parametrize("duplicate", [True, False])
def test_failed_account_creation_never_sends_an_invitation(groups, monkeypatch, duplicate):
    sent = []
    deleted = []

    def create(**args):
        sent.append(args["MessageAction"])
        if duplicate:
            raise ClientError({"Error": {"Code": "UsernameExistsException"}}, "AdminCreateUser")
        return {"User": person("new-admin", "Registrar")}

    def add_to_group(**args):
        assert args["GroupName"] == "admin"
        raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "AdminAddUserToGroup")

    client = aws_staff.cognito_client()
    monkeypatch.setattr(client, "admin_create_user", create, raising=False)
    monkeypatch.setattr(client, "admin_add_user_to_group", add_to_group, raising=False)
    monkeypatch.setattr(client, "admin_delete_user", lambda **args: deleted.append(args["Username"]), raising=False)
    invitation = StaffInvitation(first_name="New", last_name="Registrar", email="new@example.com", role="registrar")
    with pytest.raises(HTTPException) as unavailable:
        aws_staff.invite_staff(invitation, None)
    assert unavailable.value.status_code == (409 if duplicate else 502)
    assert sent == ["SUPPRESS"]
    assert deleted == ([] if duplicate else ["username-new-admin"])
