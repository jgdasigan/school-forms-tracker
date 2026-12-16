import json
import os
import re
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, StringConstraints

router = APIRouter()
bearer = HTTPBearer(auto_error=False)
Role = Literal["registrar", "adviser"]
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
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=9)]


class SchoolYear(BaseModel):
    id: int
    name: str
    active: bool


@lru_cache(maxsize=1)
def cognito_client():
    import boto3

    return boto3.client("cognito-idp", region_name=os.environ["SMART_COGNITO_REGION"])


@lru_cache(maxsize=1)
def records_table():
    import boto3

    return boto3.resource("dynamodb").Table(os.environ["SMART_RECORDS_TABLE"])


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
                value = value[1:-1].split()
        else:
            value = [value]
    return {group for group in value if isinstance(group, str)} if isinstance(value, list) else set()


def staff_identity(request: Request) -> StaffIdentity:
    claims = access_claims(request)
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(401, "The Cognito access token is missing its user identity.")
    groups = gateway_groups(claims.get("cognito:groups"))
    if "admin" in groups:
        return StaffIdentity(subject=subject, role="registrar")
    if "adviser" in groups:
        return StaffIdentity(subject=subject, role="adviser")
    raise HTTPException(403, "Ask your school administrator to add you to the admin or adviser group in Cognito.")


def registrar_identity(staff: Annotated[StaffIdentity, Depends(staff_identity)]) -> StaffIdentity:
    if staff.role != "registrar":
        raise HTTPException(403, "Administrator access is required.")
    return staff


Staff = Annotated[StaffIdentity, Depends(staff_identity)]
Registrar = Annotated[StaffIdentity, Depends(registrar_identity)]


@router.get("/auth/me", response_model=StaffProfile)
def profile(staff: Staff, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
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
    return StaffProfile(id=staff.subject, name=name, email=email, role=staff.role)


def year_key(year_id: int) -> dict[str, str]:
    return {"pk": YEARS_PARTITION, "sk": f"{YEAR_PREFIX}{year_id:04d}"}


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
                years.append((int(item["id"]), item["name"]))
        if not (cursor := page.get("LastEvaluatedKey")):
            break
        query["ExclusiveStartKey"] = cursor
    return [SchoolYear(id=year_id, name=name, active=year_id == active_id) for year_id, name in years]


@router.post("/years", status_code=201, response_model=SchoolYear)
def create_year(data: YearCreate, _staff: Registrar):
    match = re.fullmatch(r"([1-9][0-9]{3})-([0-9]{4})", data.name)
    if match is None or int(match[2]) != int(match[1]) + 1:
        raise HTTPException(422, "Use consecutive years, such as 2026-2027.")
    year_id = int(match[1])
    table = records_table()
    try:
        table.put_item(
            Item={**year_key(year_id), "id": year_id, "name": data.name},
            ConditionExpression="attribute_not_exists(pk)",
        )
    except table.meta.client.exceptions.ConditionalCheckFailedException as error:
        raise HTTPException(409, "That school year already exists.") from error
    return SchoolYear(id=year_id, name=data.name, active=False)


@router.post("/years/{year_id}/activate", status_code=204)
def activate_year(year_id: int, _staff: Registrar):
    table = records_table()
    if "Item" not in table.get_item(Key=year_key(year_id), ConsistentRead=True):
        raise HTTPException(404, "School year not found.")
    # One pointer makes concurrent activation attempts incapable of leaving two active years.
    table.put_item(Item={"pk": YEARS_PARTITION, "sk": ACTIVE_YEAR_KEY, "year_id": year_id})
