import os
from collections import defaultdict
from dataclasses import dataclass
from logging import getLogger

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Response

from .aws_academic_storage import AcademicStore, section_key
from .aws_staff_directory import DirectoryStore
from .aws_workspace import Registrar, StaffProfile, cognito_client, revoked_staff_key, staff_access_revoked
from .staff_domain import StaffDirectoryEntry, StaffInvitation, StaffInvitationResult, StaffSection

router = APIRouter(tags=["staff"])
STAFF_GROUPS = {"admin": "registrar", "adviser": "adviser"}
GROUP_FOR_ROLE = {role: group for group, role in STAFF_GROUPS.items()}
TEMPORARY_PASSWORD = "FORCE_CHANGE_PASSWORD"
logger = getLogger(__name__)


@dataclass(frozen=True)
class StaffMember:
    profile: StaffProfile
    username: str
    cognito_status: str
    enabled: bool

    @property
    def can_resend(self) -> bool:
        return self.invitation_block_reason is None

    @property
    def invitation_block_reason(self) -> str | None:
        if not self.enabled:
            return "This Cognito account is disabled. Enable it before resending an invitation."
        if self.cognito_status == TEMPORARY_PASSWORD:
            return None
        if self.cognito_status == "CONFIRMED":
            return "This account is already confirmed. Use password recovery instead of resending an invitation."
        if self.cognito_status == "UNCONFIRMED":
            return "This account needs Cognito confirmation, not a temporary password invitation."
        return "This Cognito account is not waiting for a temporary password."

    @property
    def available(self) -> bool:
        return self.enabled and self.cognito_status not in {"ARCHIVED", "COMPROMISED"}

    @classmethod
    def from_cache(cls, item: dict):
        return cls(StaffProfile.model_validate(item["profile"]), item["username"], item["cognito_status"], item["enabled"])

    def cached(self) -> dict:
        return {
            "profile": self.profile.model_dump(), "username": self.username,
            "cognito_status": self.cognito_status, "enabled": self.enabled,
        }


def _member_profile(user: dict, attributes: list[dict], role) -> StaffMember | None:
    values = {attribute["Name"]: attribute["Value"] for attribute in attributes}
    subject, email = values.get("sub"), values.get("email")
    if not subject or not email:
        return None
    name = " ".join(filter(None, (values.get("given_name"), values.get("family_name"))))
    return StaffMember(
        profile=StaffProfile(id=subject, name=name or email, email=email, role=role),
        username=user["Username"], cognito_status=user["UserStatus"], enabled=user["Enabled"],
    )


def _load_members() -> list[dict]:
    client = cognito_client()
    pool_id = os.environ["SMART_COGNITO_POOL_ID"]
    people: dict[str, StaffMember] = {}
    for group, role in STAFF_GROUPS.items():
        try:
            pages = client.get_paginator("list_users_in_group").paginate(UserPoolId=pool_id, GroupName=group)
            for page in pages:
                for user in page["Users"]:
                    if member := _member_profile(user, user.get("Attributes", []), role):
                        people.setdefault(member.profile.id, member)
        except client.exceptions.ResourceNotFoundException:
            # A pool can be set up with administrators before an adviser group is created.
            continue
    return [member.cached() for member in people.values()]


def _members() -> list[StaffMember]:
    members = map(StaffMember.from_cache, DirectoryStore().list(_load_members))
    return sorted(members, key=lambda member: (member.profile.name.casefold(), member.profile.id))


def directory() -> list[StaffProfile]:
    return [member.profile for member in _members() if member.available]


def require_section_assignee(subject: str) -> StaffProfile:
    try:
        member = _staff_member(subject)
    except HTTPException as error:
        if error.status_code != 404:
            raise
    else:
        if member.available and not staff_access_revoked(subject):
            return member.profile
    raise HTTPException(422, "Choose an enabled Cognito user in the adviser or admin group.")


@router.get("/staff", response_model=list[StaffProfile])
def list_staff(_staff: Registrar):
    return directory()


def _error_code(error: ClientError | BotoCoreError) -> str:
    return error.response["Error"]["Code"] if isinstance(error, ClientError) else type(error).__name__


def _send_invitation(account: dict[str, str], *, email: str, newly_created: bool = False) -> StaffInvitationResult:
    try:
        cognito_client().admin_create_user(
            **account, MessageAction="RESEND", DesiredDeliveryMediums=["EMAIL"],
            UserAttributes=[{"Name": "email", "Value": email}],
        )
    except (ClientError, BotoCoreError) as error:
        logger.warning("Cognito invitation failed: %s", _error_code(error))
        if newly_created:
            raise HTTPException(502, "The account was created, but the email invitation could not be sent. Resend it from Grade Level Advisers.") from error
        raise HTTPException(502, "The email invitation could not be sent. Try again or check the Cognito email configuration.") from error
    return StaffInvitationResult(invitation_sent=True)


def _unassigned_section(store: AcademicStore, section_id: int) -> dict:
    section = store.section(section_id)
    if section is None or section["adviser_id"] is not None:
        raise HTTPException(409, "That section is no longer available. Choose another section or leave it unassigned.")
    return section


@router.post("/staff/invitations", response_model=StaffInvitationResult, status_code=201)
def invite_staff(data: StaffInvitation, _staff: Registrar):
    section_id = data.section_id
    store = None
    if section_id is not None:
        store = AcademicStore()
        _unassigned_section(store, section_id)
    client = cognito_client()
    pool_id = os.environ["SMART_COGNITO_POOL_ID"]
    email = data.email.lower()
    try:
        # Keep the temporary credentials private until the account has its role and section.
        user = client.admin_create_user(
            UserPoolId=pool_id, Username=email, MessageAction="SUPPRESS",
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "email_verified", "Value": "true"},
                {"Name": "given_name", "Value": data.first_name},
                {"Name": "family_name", "Value": data.last_name},
            ],
        )["User"]
    except (ClientError, BotoCoreError) as error:
        if _error_code(error) in {"UsernameExistsException", "AliasExistsException"}:
            raise HTTPException(409, "This email already belongs to a Cognito account. Check Grade Level Advisers before creating another account.") from error
        logger.warning("Cognito account creation failed: %s", _error_code(error))
        raise HTTPException(502, "Cognito could not create the account. Check the user pool settings and try again.") from error

    account = {"UserPoolId": pool_id, "Username": user["Username"]}
    subject = next((attribute["Value"] for attribute in user.get("Attributes", []) if attribute["Name"] == "sub"), None)
    try:
        if not subject:
            raise ValueError("Missing Cognito subject")
        client.admin_add_user_to_group(**account, GroupName=GROUP_FOR_ROLE[data.role])
    except (ClientError, BotoCoreError, ValueError) as error:
        reason = "MissingSubject" if isinstance(error, ValueError) else _error_code(error)
        logger.warning("Cognito role assignment failed: %s", reason)
        try:
            client.admin_delete_user(**account)
        except (ClientError, BotoCoreError) as cleanup_error:
            logger.warning("Cognito unsent account cleanup failed: %s", _error_code(cleanup_error))
            raise HTTPException(502, "Cognito could not assign the role or clean up the unsent account. Review the user in the Cognito console.") from error
        raise HTTPException(502, "Cognito could not assign the role. Check that the admin and adviser groups exist and try again.") from error

    DirectoryStore().invalidate()
    if store is not None and section_id is not None:
        try:
            mutation = store.begin()
            section = _unassigned_section(store, section_id)
            mutation.put(section_key(section["id"]), section | {"adviser_id": subject})
            mutation.commit()
        except (HTTPException, ClientError, BotoCoreError) as error:
            raise HTTPException(409, "The account was created, but the section assignment couldn’t be confirmed. Review its assignment, then resend the invitation from Grade Level Advisers.") from error
    return _send_invitation(account, email=email, newly_created=True)


@router.get("/staff/directory", response_model=list[StaffDirectoryEntry])
def staff_directory(staff: Registrar):
    store = AcademicStore()
    sections = defaultdict(list)
    for section in store.sections(staff):
        if section["adviser_id"] is not None:
            sections[section["adviser_id"]].append(StaffSection.model_validate(section))
    members = _members()
    revoked = store.many(revoked_staff_key(member.profile.id) for member in members if member.can_resend)
    return [
        StaffDirectoryEntry(
            **member.profile.model_dump(),
            status="pending" if member.cognito_status in {TEMPORARY_PASSWORD, "UNCONFIRMED"} else "active",
            can_resend=member.can_resend and revoked_staff_key(member.profile.id) not in revoked,
            sections=sections[member.profile.id],
        )
        for member in members
    ]


def _staff_member(subject: str) -> StaffMember:
    missing_account = HTTPException(404, "Staff account not found.")
    cached = DirectoryStore().lookup(subject, _load_members)
    if cached is None:
        raise missing_account
    client = cognito_client()
    account = {"UserPoolId": os.environ["SMART_COGNITO_POOL_ID"], "Username": cached["username"]}
    try:
        user = client.admin_get_user(**account)
        attributes = user.get("UserAttributes", [])
        if not any(item["Name"] == "sub" and item["Value"] == subject for item in attributes):
            raise missing_account
        pages = client.get_paginator("admin_list_groups_for_user").paginate(**account)
        groups = {group["GroupName"] for page in pages for group in page["Groups"]}
    except ClientError as error:
        if _error_code(error) == "UserNotFoundException":
            raise missing_account from error
        raise
    role = next((role for group, role in STAFF_GROUPS.items() if group in groups), None)
    if not role or not (member := _member_profile(user, attributes, role)):
        raise missing_account
    return member


@router.post("/staff/invitations/{subject}/resend", response_model=StaffInvitationResult)
def resend_invitation(subject: str, _staff: Registrar):
    member = _staff_member(subject)
    if reason := member.invitation_block_reason:
        DirectoryStore().invalidate()
        raise HTTPException(409, reason)
    if staff_access_revoked(subject):
        raise HTTPException(409, "SMART has revoked access for this account. A new invitation cannot be sent.")
    return _send_invitation(
        {"UserPoolId": os.environ["SMART_COGNITO_POOL_ID"], "Username": member.username},
        email=member.profile.email,
    )


@router.delete("/staff/{id}", status_code=204)
def delete_staff(id: str, staff: Registrar):
    if id == staff.subject:
        raise HTTPException(409, "You cannot delete your own account.")
    member = _staff_member(id)
    store = AcademicStore()
    mutation = store.begin()
    if store.get(revoked_staff_key(staff.subject)) is not None:
        raise HTTPException(401, "This staff account no longer has access.")
    # Revoke existing JWTs and release sections together before removing the Cognito identity.
    mutation.put(revoked_staff_key(id), {"revoked": True})
    for section in store.sections(staff):
        if section["adviser_id"] == id:
            mutation.put(section_key(section["id"]), section | {"adviser_id": None})
    mutation.commit()

    try:
        cognito_client().admin_delete_user(UserPoolId=os.environ["SMART_COGNITO_POOL_ID"], Username=member.username)
    except (ClientError, BotoCoreError) as error:
        if _error_code(error) != "UserNotFoundException":
            logger.warning("Cognito account deletion failed: %s", _error_code(error))
            raise HTTPException(502, "Account access was removed, but Cognito did not confirm deletion. Try deleting the account again.") from error
    DirectoryStore().invalidate(deleted_subject=id)
    return Response(status_code=204)
