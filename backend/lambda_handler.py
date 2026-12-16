from fastapi import FastAPI, HTTPException, Request
from mangum import Mangum

from app.main import health

# The pilot must not run the main app's SQL startup or serve endpoints that still need SQL.
pilot = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
pilot.add_api_route("/api/health", health, methods=["GET"])


@pilot.get("/api/health/authenticated")
def authenticated_health(request: Request):
    authorizer = request.scope["aws.event"]["requestContext"].get("authorizer") or {}
    claims = authorizer.get("jwt", {}).get("claims", {})
    if claims.get("token_use") != "access":
        raise HTTPException(status_code=401, detail="A Cognito access token is required.")
    return health()


handler = Mangum(pilot, lifespan="off")
