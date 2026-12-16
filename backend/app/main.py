import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import academic, auth, forms, planner, planner_lessons, releases
from .db import Base, engine, ensure_columns


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(engine)
    academic.upgrade_monthly_attendance_constraints(engine)
    planner.ensure_task_board_columns(engine)
    planner.ensure_schedule_columns(engine)
    ensure_columns(engine, releases.ReleaseRequest.__table__, ("recipient_contact", "requester_name"))
    ensure_columns(engine, releases.ReleaseEvent.__table__, ("description",))
    auth.bootstrap_registrar()
    yield


app = FastAPI(title="SMART", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip() for origin in os.getenv(
            "RAPID_FRONTEND_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",") if origin.strip()
    ],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, error: RequestValidationError):
    # Validation responses must not echo passwords, LRNs, or other submitted values.
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
        for item in error.errors()
    ]})


@app.middleware("http")
async def protect_record_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/api/health")
def health():
    return {"status": "ok"}


for router in (auth.router, academic.router, forms.router, planner.router, planner_lessons.router, releases.router):
    app.include_router(router, prefix="/api")
