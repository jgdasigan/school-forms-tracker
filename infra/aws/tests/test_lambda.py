import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from botocore.exceptions import ClientError
from lambda_handler import handler


def invoke(path: str, token_use: str | None = None, *, groups=None, method="GET", body=None):
    headers = {
        "host": "example.execute-api.ap-southeast-1.amazonaws.com",
        "authorization": "Bearer example-access-token",
    }
    request_context = {
        "stage": "$default",
        "http": {"method": method, "path": path, "sourceIp": "192.0.2.1"},
    }
    if token_use:
        request_context["authorizer"] = {
            "jwt": {"claims": {"token_use": token_use, "sub": "test-sub", "cognito:groups": groups}},
        }
    if body is not None:
        headers["content-type"] = "application/json"

    return handler(
        {
            "version": "2.0",
            "rawPath": path,
            "rawQueryString": "",
            "headers": headers,
            "requestContext": request_context,
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
        },
        None,
    )


class DuplicateKey(Exception):
    pass


class InMemoryRecordsTable:
    def __init__(self):
        self.items = {}
        self.meta = SimpleNamespace(client=SimpleNamespace(
            exceptions=SimpleNamespace(ConditionalCheckFailedException=DuplicateKey),
        ))

    def put_item(self, *, Item, ConditionExpression=None):
        key = Item["pk"], Item["sk"]
        if ConditionExpression and key in self.items:
            raise DuplicateKey
        self.items[key] = Item

    def get_item(self, *, Key, ConsistentRead):
        item = self.items.get((Key["pk"], Key["sk"]))
        return {"Item": item} if item else {}

    def query(self, *, ExpressionAttributeValues, ExclusiveStartKey=None, **_):
        partition = ExpressionAttributeValues[":partition"]
        items = [self.items[key] for key in sorted(self.items, reverse=True) if key[0] == partition]
        if ExclusiveStartKey:
            items = [item for item in items if item["sk"] < ExclusiveStartKey["sk"]]
        if len(items) > 1:
            return {"Items": items[:1], "LastEvaluatedKey": {"pk": partition, "sk": items[0]["sk"]}}
        return {"Items": items}


class LambdaWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.aws_workspace.records_table", return_value=InMemoryRecordsTable()))
        self.enterContext(patch.dict("os.environ", {"SMART_COGNITO_POOL_ID": "us-east-1_pool"}))

    def test_public_health(self):
        response = invoke("/api/health")
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"]), {"status": "ok"})

    def test_authenticated_health_requires_access_claims(self):
        path = "/api/health/authenticated"
        self.assertEqual(invoke(path)["statusCode"], 401)
        self.assertEqual(invoke(path, "id")["statusCode"], 401)
        self.assertEqual(invoke(path, "access")["statusCode"], 200)

    def test_unknown_routes_remain_closed(self):
        self.assertEqual(invoke("/api/unknown-route", "access", groups="[admin]")["statusCode"], 404)

    @patch("app.aws_staff.cognito_client")
    def test_staff_invitation_route_reaches_cognito_only_for_registrars(self, client_factory):
        path = "/api/staff/invitations"
        request = {"method": "POST", "body": {
            "first_name": "Test", "last_name": "Adviser", "email": "adviser@example.com", "role": "adviser",
        }}
        self.assertEqual(invoke(path, **request)["statusCode"], 401)
        self.assertEqual(invoke(path, "access", groups="[adviser]", **request)["statusCode"], 403)
        client_factory.assert_not_called()

        client = client_factory.return_value
        account = {"UserPoolId": "us-east-1_pool", "Username": "test-adviser"}
        client.admin_create_user.return_value = {"User": {
            "Username": account["Username"], "Attributes": [{"Name": "sub", "Value": "adviser-sub"}],
        }}
        with patch("app.aws_staff.DirectoryStore") as directory:
            response = invoke(path, "access", groups="[admin]", **request)
        self.assertEqual(response["statusCode"], 201)
        self.assertEqual(json.loads(response["body"]), {"invitation_sent": True, "local_password": None})
        client.admin_add_user_to_group.assert_called_once_with(**account, GroupName="adviser")
        client.admin_create_user.assert_called_with(
            **account, MessageAction="RESEND", DesiredDeliveryMediums=["EMAIL"],
            UserAttributes=[{"Name": "email", "Value": "adviser@example.com"}],
        )
        directory.return_value.invalidate.assert_called_once_with()

    def test_workspace_rejects_unverified_and_unassigned_users(self):
        for path in ("/api/auth/me", "/api/years", "/api/staff", "/api/sections", "/api/planner/overview",
                     "/api/planner/lessons/event/1", "/api/forms/templates", "/api/requests", "/api/release-audit"):
            self.assertEqual(invoke(path)["statusCode"], 401)
            self.assertEqual(invoke(path, "id", groups="[admin]")["statusCode"], 401)
            self.assertEqual(invoke(path, "access", groups="[family]")["statusCode"], 403)
        self.assertEqual(invoke("/api/staff", "access", groups="[adviser]")["statusCode"], 403)

    def test_public_sf10_options_do_not_require_staff_or_enable_email(self):
        response = invoke("/api/public/requests/options")
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"]), {"email_updates": False})
        self.assertEqual(response["headers"]["cache-control"], "no-store")

    def test_transfer_requires_staff_and_template_requires_registrar(self):
        request = {"method": "POST", "body": {"filename": "template.pdf", "purpose": "template", "size": 20}}
        self.assertEqual(invoke("/api/transfers", **request)["statusCode"], 401)
        self.assertEqual(invoke("/api/transfers", "access", groups="[adviser]", **request)["statusCode"], 403)

    @patch("app.aws_transfers.file_store")
    def test_transfer_capacity_failure_returns_a_retryable_response(self, file_store):
        file_store.side_effect = ClientError({"Error": {"Code": "SlowDown"}}, "PutObject")
        response = invoke("/api/transfers", "access", groups="[adviser]", method="POST",
                          body={"filename": "grades.xlsx", "purpose": "spreadsheet", "size": 20})
        self.assertEqual(response["statusCode"], 503)
        self.assertEqual(response["headers"]["retry-after"], "2")
        self.assertIn("try again", json.loads(response["body"])["detail"])

    @patch("app.aws_workspace.cognito_client")
    def test_profile_uses_cognito_attributes_and_verified_staff_group(self, client_factory):
        client = client_factory.return_value
        client.get_user.return_value = {"UserAttributes": [
            {"Name": "sub", "Value": "test-sub"},
            {"Name": "given_name", "Value": "Test"},
            {"Name": "family_name", "Value": "Adviser"},
            {"Name": "email", "Value": "adviser@example.test"},
            {"Name": "custom:role", "Value": "registrar"},
        ]}
        response = invoke("/api/auth/me", "access", groups='["adviser","staff"]')
        client.get_user.assert_called_once_with(AccessToken="example-access-token")
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["cache-control"], "no-store")
        self.assertEqual(json.loads(response["body"]), {
            "id": "test-sub", "name": "Test Adviser", "email": "adviser@example.test", "role": "adviser",
        })
        admin = invoke("/api/auth/me", "access", groups="[admin, adviser]")
        self.assertEqual(json.loads(admin["body"])["role"], "registrar")
        client.get_user.return_value["UserAttributes"][0]["Value"] = "different-sub"
        self.assertEqual(invoke("/api/auth/me", "access", groups=["admin"])["statusCode"], 401)

    @patch("app.aws_workspace.records_table")
    def test_registrar_creates_and_activates_years_that_adviser_can_list(self, table_factory):
        table_factory.return_value = InMemoryRecordsTable()

        def create(name, groups="[admin]"):
            return invoke("/api/years", "access", groups=groups, method="POST", body={"name": name})

        def activate(year_id, groups="[admin]"):
            return invoke(f"/api/years/{year_id}/activate", "access", groups=groups, method="POST")

        self.assertEqual(create("2026-2027", "[adviser]")["statusCode"], 403)
        self.assertEqual(create("2026-2028")["statusCode"], 422)
        self.assertEqual(create("SY 2026 – 2027")["statusCode"], 201)
        self.assertEqual(create("2026-2027")["statusCode"], 409)
        self.assertEqual(create("2027-2028")["statusCode"], 201)
        self.assertEqual(activate(2025)["statusCode"], 404)
        self.assertEqual(activate(2026, "[adviser]")["statusCode"], 403)
        self.assertEqual(activate(2026)["statusCode"], 200)
        active = activate(2027)
        self.assertEqual(active["statusCode"], 200)
        self.assertEqual(json.loads(active["body"]), {
            "id": 2027, "name": "2027-2028", "active": True, "start_year": 2027,
        })
        result = invoke("/api/years", "access", groups="[adviser staff]")
        self.assertEqual(result["statusCode"], 200)
        self.assertEqual(json.loads(result["body"]), [
            {"id": 2027, "name": "2027-2028", "active": True, "start_year": 2027},
            {"id": 2026, "name": "2026-2027", "active": False, "start_year": 2026},
        ])
