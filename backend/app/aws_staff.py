import os

from fastapi import APIRouter, HTTPException

from .aws_workspace import Registrar, StaffProfile, cognito_client

router = APIRouter(tags=["staff"])
STAFF_GROUPS = {"admin": "registrar", "adviser": "adviser"}


def directory() -> list[StaffProfile]:
    client = cognito_client()
    pool_id = os.environ["SMART_COGNITO_POOL_ID"]
    people: dict[str, StaffProfile] = {}
    for group, role in STAFF_GROUPS.items():
        try:
            pages = client.get_paginator("list_users_in_group").paginate(UserPoolId=pool_id, GroupName=group)
            for page in pages:
                for user in page["Users"]:
                    if not user.get("Enabled") or user.get("UserStatus") in {"ARCHIVED", "COMPROMISED"}:
                        continue
                    attributes = {attribute["Name"]: attribute["Value"] for attribute in user.get("Attributes", [])}
                    subject = attributes.get("sub")
                    email = attributes.get("email")
                    if not subject or not email or subject in people:
                        continue
                    name = " ".join(filter(None, (attributes.get("given_name"), attributes.get("family_name"))))
                    people[subject] = StaffProfile(id=subject, name=name or email, email=email, role=role)
        except client.exceptions.ResourceNotFoundException:
            # A pool can be set up with administrators before an adviser group is created.
            continue
    return sorted(people.values(), key=lambda user: (user.name.casefold(), user.id))


def require_adviser(subject: str) -> StaffProfile:
    for user in directory():
        if user.id == subject and user.role == "adviser":
            return user
    raise HTTPException(422, "Choose an enabled Cognito user in the adviser group.")


@router.get("/staff", response_model=list[StaffProfile])
def list_staff(_staff: Registrar):
    return directory()
