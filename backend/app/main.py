import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from . import academic, auth, forms, planner, planner_lessons, releases
from .db import Base, engine, ensure_columns
from .http_responses import health, protect_record_responses, validation_error


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(engine)
    ensure_columns(engine, auth.User.__table__, ("has_signed_in", "is_deleted"))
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


app.add_exception_handler(RequestValidationError, validation_error)
app.middleware("http")(protect_record_responses)
app.add_api_route("/api/health", health, methods=["GET"])

for router in (auth.router, academic.router, forms.router, planner.router, planner_lessons.router, releases.router):
    app.include_router(router, prefix="/api")
