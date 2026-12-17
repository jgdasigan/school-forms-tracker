import json
import os
from functools import lru_cache
from typing import Annotated

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, StringConstraints

from .academic_year import parse_year_name
from .staff_domain import Role

router = APIRouter()
bearer = HTTPBearer(auto_error=False)
YEARS_PARTITION = "SCHOOL_YEARS"
YEAR_PREFIX = "YEAR#"
ACTIVE_YEAR_KEY = "ACTIVE"


class StaffIdentity(BaseModel):
    subject: str
    role: Role


class StaffProfile(BaseModel):
    id: str
    name: str
    email: str
    role: Role


class YearCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    active: bool = False


class SchoolYear(BaseModel):
    id: int
    name: str
    active: bool
    start_year: int


@lru_cache(maxsize=1)
def cognito_client():
    import boto3

    return boto3.client("cognito-idp", region_name=os.environ["SMART_COGNITO_REGION"])


@lru_cache(maxsize=1)
def records_table():
    import boto3

    return boto3.resource("dynamodb").Table(os.environ["SMART_RECORDS_TABLE"])


def revoked_staff_key(subject: str) -> tuple[str, str]:
    return f"STAFF#{subject}", "REVOKED"


def staff_access_revoked(subject: str) -> bool:
    from .aws_academic_storage import AcademicStore

    return AcademicStore().get(revoked_staff_key(subject)) is not None


def access_claims(request: Request) -> dict:
    event = request.scope.get("aws.event") or {}
    authorizer = event.get("requestContext", {}).get("authorizer") or {}
    claims = authorizer.get("jwt", {}).get("claims") or {}
    if claims.get("token_use") != "access":
        raise HTTPException(401, "A Cognito access token is required.")
    return claims


def gateway_groups(value: object) -> set[str]:
    if isinstance(value, str):
        if value.startswith("[") and value.endswith("]"):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                # HTTP API can render the JWT array as a bracketed, space-separated string.
                value = value[1:-1].replace(",", " ").split()
        else:
            value = [value]
    return {group for group in value if isinstance(group, str)} if isinstance(value, list) else set()


def staff_identity(request: Request) -> StaffIdentity:
    claims = access_claims(request)
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(401, "The Cognito access token is missing its user identity.")
    groups = gateway_groups(claims.get("cognito:groups"))
    if "admin" not in groups and "adviser" not in groups:
        raise HTTPException(403, "Ask your school administrator to add you to the admin or adviser group in Cognito.")
    # API Gateway can still accept an unexpired JWT after its Cognito account has been deleted.
    if staff_access_revoked(subject):
        raise HTTPException(401, "This staff account no longer has access.")
    return StaffIdentity(subject=subject, role="registrar" if "admin" in groups else "adviser")


def registrar_identity(staff: Annotated[StaffIdentity, Depends(staff_identity)]) -> StaffIdentity:
    if staff.role != "registrar":
        raise HTTPException(403, "Administrator access is required.")
    return staff


Staff = Annotated[StaffIdentity, Depends(staff_identity)]
Registrar = Annotated[StaffIdentity, Depends(registrar_identity)]


@router.get("/auth/me", response_model=StaffProfile)
def profile(staff: Staff, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    from .aws_staff_directory import DirectoryStore

    if credentials is None:
        raise HTTPException(401, "A Cognito access token is required.")
    client = cognito_client()
    try:
        user = client.get_user(AccessToken=credentials.credentials)
    except client.exceptions.NotAuthorizedException as error:
        raise HTTPException(401, "Your session expired. Please sign in again.") from error
    attributes = {attribute["Name"]: attribute["Value"] for attribute in user.get("UserAttributes", [])}
    if attributes.get("sub") != staff.subject:
        raise HTTPException(401, "The Cognito account does not match your session.")
    email = attributes.get("email")
    name = " ".join(filter(None, (attributes.get("given_name"), attributes.get("family_name"))))
    if not email or not name:
        raise HTTPException(403, "Ask your school administrator to complete your email and name in Cognito.")
    DirectoryStore().mark_signed_in(staff.subject)
    return StaffProfile(id=staff.subject, name=name, email=email, role=staff.role)


def year_key(year_id: int) -> dict[str, str]:
    return {"pk": YEARS_PARTITION, "sk": f"{YEAR_PREFIX}{year_id:04d}"}


def active_year_item(year_id: int) -> dict:
    return {"pk": YEARS_PARTITION, "sk": ACTIVE_YEAR_KEY, "year_id": year_id}


def year_view(item: dict, active: bool) -> SchoolYear:
    year_id = int(item["id"])
    return SchoolYear(id=year_id, name=item["name"], active=active, start_year=year_id)


@router.get("/years", response_model=list[SchoolYear])
def list_years(_staff: Staff):
    table = records_table()
    query = {
        "KeyConditionExpression": "pk = :partition",
        "ExpressionAttributeValues": {":partition": YEARS_PARTITION},
        "ConsistentRead": True,
        "ScanIndexForward": False,
    }
    years = []
    active_id = None
    while True:
        page = table.query(**query)
        for item in page["Items"]:
            if item["sk"] == ACTIVE_YEAR_KEY:
                active_id = int(item["year_id"])
            elif item["sk"].startswith(YEAR_PREFIX):
                years.append(item)
        if not (cursor := page.get("LastEvaluatedKey")):
            break
        query["ExclusiveStartKey"] = cursor
    return [year_view(item, int(item["id"]) == active_id) for item in years]


@router.post("/years", status_code=201, response_model=SchoolYear)
def create_year(data: YearCreate, _staff: Registrar):
    name, year_id = parse_year_name(data.name)
    table = records_table()
    item = {**year_key(year_id), "id": year_id, "name": name}
    new_year = {"Item": item, "ConditionExpression": "attribute_not_exists(pk)"}
    try:
        if data.active:
            # A failed create must not activate a different record that already uses the same year.
            table.meta.client.transact_write_items(TransactItems=[
                {"Put": {"TableName": table.name, **new_year}},
                {"Put": {"TableName": table.name, "Item": active_year_item(year_id)}},
            ])
        else:
            table.put_item(**new_year)
    except table.meta.client.exceptions.ConditionalCheckFailedException as error:
        raise HTTPException(409, "That school year already exists.") from error
    except ClientError as error:
        if error.response["Error"]["Code"] == "TransactionCanceledException":
            reasons = error.response.get("CancellationReasons") or []
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                raise HTTPException(409, "That school year already exists.") from error
            if any(reason.get("Code") == "TransactionConflict" for reason in reasons):
                raise HTTPException(409, "School-year activation changed. Refresh and retry.") from error
        raise
    return year_view(item, data.active)


@router.post("/years/{year_id}/activate", response_model=SchoolYear)
def activate_year(year_id: int, _staff: Registrar):
    table = records_table()
    item = table.get_item(Key=year_key(year_id), ConsistentRead=True).get("Item")
    if item is None:
        raise HTTPException(404, "School year not found.")
    # One pointer makes concurrent activation attempts incapable of leaving two active years.
    table.put_item(Item=active_year_item(year_id))
    return year_view(item, active=True)
