import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
COGNITO_REPLACEMENTS = frozenset({
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/staff"),
})
AWS_PROTECTED_ROUTES = frozenset({
    ("GET", "/api/health/authenticated"),
    ("POST", "/api/staff/invitations/{id1}/resend"),
    ("POST", "/api/transfers"),
})
ROUTE_MANIFEST = Path(__file__).with_name("gateway_routes.json")
PUBLIC_ROUTES = frozenset({
    ("GET", "/api/health"),
    ("GET", "/api/public/requests/options"),
    ("POST", "/api/public/requests"),
    ("POST", "/api/public/requests/lrn-check"),
    ("POST", "/api/public/requests/status"),
    ("POST", "/api/public/requests/pdf"),
})


def route_signature(method: str, path: str):
    return method.upper(), re.sub(r"\{[^{}]+\}", "{}", path)


def api_routes(schema, *, normalize=True):
    return {
        route_signature(method, path) if normalize else (method.upper(), path)
        for path, operations in schema["paths"].items()
        if path.startswith("/api/")
        for method in operations
        if method in HTTP_METHODS
    }


def route_manifest(schema):
    protected = (api_routes(schema, normalize=False) - COGNITO_REPLACEMENTS - PUBLIC_ROUTES) | AWS_PROTECTED_ROUTES
    result = {}
    for authorization, routes in (("JWT", protected), ("NONE", PUBLIC_ROUTES)):
        for method, path in routes:
            # Use one parameter name for every variable path segment shared by sibling routes.
            if path.startswith("/api/years/{id}/"):
                path = path.replace("{id}", "{year_id}", 1)
            else:
                depth = 0

                def rename(_):
                    nonlocal depth
                    depth += 1
                    return f"{{id{depth}}}"

                path = re.sub(r"\{[^{}]+\}", rename, path)
            result[f"{method} {path}"] = authorization
    return result


def gateway_routes(module):
    for resource in module.get("resources", []):
        if resource["type"] != "aws_apigatewayv2_route":
            continue
        values = resource["values"]
        method, _, path = values.get("route_key", "").partition(" ")
        if method.lower() in HTTP_METHODS and path.startswith("/api/"):
            yield route_signature(method, path), values
    for child in module.get("child_modules", []):
        yield from gateway_routes(child)


def read_plan(plan: Path):
    result = subprocess.run(
        ["terraform", "show", "-json", str(plan.resolve())],
        cwd=Path(__file__).resolve().parent, capture_output=True, check=True, text=True, encoding="utf-8",
    )
    return json.loads(result.stdout)["planned_values"]["root_module"]


def report_routes(title, routes):
    if not routes:
        return
    print(f"{title} ({len(routes)}):")
    for method, path in sorted(routes, key=lambda route: (route[1], route[0])):
        print(f"  {method:6} {path}")


def main():
    parser = argparse.ArgumentParser(description="Check SMART AWS route coverage before production cutover.")
    parser.add_argument("--plan", type=Path, help="Also verify routing and authentication in this saved Terraform plan.")
    parser.add_argument("--write-route-manifest", action="store_true", help="Regenerate the API Gateway route manifest from local OpenAPI.")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from app.main import app

    schema = app.openapi()
    manifest = json.dumps(route_manifest(schema), indent=2, sort_keys=True) + "\n"
    if args.write_route_manifest:
        ROUTE_MANIFEST.write_text(manifest, encoding="utf-8")
        return 0
    if not ROUTE_MANIFEST.exists() or ROUTE_MANIFEST.read_text(encoding="utf-8") != manifest:
        print("API Gateway manifest is stale. Run with --write-route-manifest.", file=sys.stderr)
        return 1

    from lambda_handler import workspace

    required = (api_routes(schema) - COGNITO_REPLACEMENTS) | {
        route_signature(method, path) for method, path in AWS_PROTECTED_ROUTES
    }
    missing = required - api_routes(workspace.openapi())
    report_routes("Required routes missing from Lambda", missing)
    if args.plan:
        try:
            published = dict(gateway_routes(read_plan(args.plan)))
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
            print("Could not read the Terraform plan. Save a fresh plan from infra/aws and try again.", file=sys.stderr)
            return 1
        absent = required - published.keys()
        unsafe = {
            route for route, values in published.items()
            if route not in PUBLIC_ROUTES
            and (values.get("authorization_type") != "JWT" or not values.get("authorization_scopes"))
        }
        blocked_public = {
            route for route in required & PUBLIC_ROUTES & published.keys()
            if published[route].get("authorization_type") != "NONE"
        }
        report_routes("Required routes missing from API Gateway", absent)
        report_routes("Protected routes missing a JWT authorizer or access-token scope", unsafe)
        report_routes("Public routes that require a staff token", blocked_public)
        if absent or unsafe or blocked_public:
            return 1

    if missing:
        return 1
    print("All required API route signatures are present. Verify workflow and data parity before cutover.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
