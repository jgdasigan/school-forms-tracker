from types import SimpleNamespace

import pytest
from fastapi import HTTPException

pytest.importorskip("boto3")

from botocore.exceptions import ClientError

from app import aws_staff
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
        assert operation == "list_users_in_group"
        return SimpleNamespace(paginate=pages)

    client = SimpleNamespace(
        get_paginator=get_paginator,
        exceptions=SimpleNamespace(ResourceNotFoundException=GroupNotFound),
    )
    monkeypatch.setenv("SMART_COGNITO_POOL_ID", "us-east-1_pool")
    monkeypatch.setattr(aws_staff, "cognito_client", lambda: client)
    monkeypatch.setattr(aws_staff, "staff_access_revoked", lambda _subject: False)
    return users


def test_directory_uses_cognito_subs_and_consistent_role_precedence(groups):
    assert [(user.id, user.role) for user in aws_staff.directory()] == [
        ("overlap", "registrar"), ("adviser", "adviser"),
    ]
    assert aws_staff.require_adviser("adviser").name == "Adviser"
    for subject in ("overlap", "disabled", "missing"):
        with pytest.raises(HTTPException) as unavailable:
            aws_staff.require_adviser(subject)
        assert unavailable.value.status_code == 422


def test_an_administrator_only_pool_can_list_staff(groups):
    del groups["adviser"]
    assert [user.id for user in aws_staff.directory()] == ["overlap"]


def test_resend_uses_canonical_username_and_only_allows_pending_staff(groups, monkeypatch):
    groups["adviser"][1].append(person("pending", "Pending", status="FORCE_CHANGE_PASSWORD"))
    groups["adviser"][1].append(person("unconfirmed", "Unconfirmed", status="UNCONFIRMED"))
    groups["adviser"][1].append(person("blocked", "Blocked", enabled=False, status="FORCE_CHANGE_PASSWORD"))
    sent = []
    monkeypatch.setattr(aws_staff.cognito_client(), "admin_create_user", lambda **args: sent.append(args), raising=False)

    assert aws_staff.resend_invitation("pending", None).invitation_sent
    for subject, status in (("adviser", 409), ("unconfirmed", 409), ("blocked", 409), ("missing", 404)):
        with pytest.raises(HTTPException) as unavailable:
            aws_staff.resend_invitation(subject, None)
        assert unavailable.value.status_code == status
    assert sent == [{
        "UserPoolId": "us-east-1_pool", "Username": "username-pending",
        "MessageAction": "RESEND", "DesiredDeliveryMediums": ["EMAIL"],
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
