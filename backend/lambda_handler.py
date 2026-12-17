from botocore.exceptions import ClientError
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from mangum import Mangum

from app.aws_academic import router as academic_router
from app.aws_errors import aws_client_error
from app.aws_forms import router as forms_router
from app.aws_planner import router as planner_router
from app.aws_planner_lessons import router as lessons_router
from app.aws_releases import router as releases_router
from app.aws_staff import router as staff_router
from app.aws_transfers import router as transfers_router
from app.aws_workspace import access_claims, router as workspace_router
from app.http_responses import health, protect_record_responses, validation_error

workspace = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
workspace.middleware("http")(protect_record_responses)
workspace.add_exception_handler(RequestValidationError, validation_error)
workspace.add_exception_handler(ClientError, aws_client_error)
workspace.add_api_route("/api/health", health, methods=["GET"])
for router in (
    workspace_router, staff_router, academic_router, forms_router, releases_router,
    planner_router, lessons_router, transfers_router,
):
    workspace.include_router(router, prefix="/api")


@workspace.get("/api/health/authenticated")
def authenticated_health(request: Request):
    access_claims(request)
    return health()


handler = Mangum(workspace, lifespan="off")
