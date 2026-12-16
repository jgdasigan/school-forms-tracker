from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from mangum import Mangum

from app.aws_workspace import access_claims, router as workspace_router
from app.main import health, protect_record_responses, validation_error

# Keep the AWS entry point separate from routes that still need SQL.
workspace = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
workspace.middleware("http")(protect_record_responses)
workspace.add_exception_handler(RequestValidationError, validation_error)
workspace.add_api_route("/api/health", health, methods=["GET"])
workspace.include_router(workspace_router, prefix="/api")


@workspace.get("/api/health/authenticated")
def authenticated_health(request: Request):
    access_claims(request)
    return health()


handler = Mangum(workspace, lifespan="off")
