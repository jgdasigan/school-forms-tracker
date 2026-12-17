from types import SimpleNamespace

import pytest
from fastapi import HTTPException

pytest.importorskip("boto3")

from app import aws_staff


class GroupNotFound(Exception):
    pass


def person(subject, name, *, enabled=True):
    return {
        "Enabled": enabled,
        "UserStatus": "CONFIRMED",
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
