import json
import unittest

from lambda_handler import handler


def invoke(path: str, token_use: str | None = None):
    request_context = {
        "stage": "$default",
        "http": {"method": "GET", "path": path, "sourceIp": "192.0.2.1"},
    }
    if token_use:
        request_context["authorizer"] = {"jwt": {"claims": {"token_use": token_use}}}

    return handler(
        {
            "version": "2.0",
            "rawPath": path,
            "rawQueryString": "",
            "headers": {"host": "example.execute-api.ap-southeast-1.amazonaws.com"},
            "requestContext": request_context,
            "isBase64Encoded": False,
        },
        None,
    )


class LambdaPilotTests(unittest.TestCase):
    def test_public_health(self):
        response = invoke("/api/health")
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"]), {"status": "ok"})

    def test_authenticated_health_requires_access_claims(self):
        path = "/api/health/authenticated"
        self.assertEqual(invoke(path)["statusCode"], 401)
        self.assertEqual(invoke(path, "id")["statusCode"], 401)
        self.assertEqual(invoke(path, "access")["statusCode"], 200)

    def test_school_routes_are_not_exposed(self):
        self.assertEqual(invoke("/api/years", "access")["statusCode"], 404)
        self.assertEqual(invoke("/api/public/requests/options")["statusCode"], 404)
