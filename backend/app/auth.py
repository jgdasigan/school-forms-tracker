import hashlib
import os
import secrets
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints
from sqlalchemy import ForeignKey, String, delete, false, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, engine, get_db
from .staff_domain import Role, StaffDirectoryEntry, StaffInvitation, StaffInvitationResult, StaffSection

router = APIRouter(tags=["staff"])
passwords = PasswordHash.recommended()
unused_password_hash = passwords.hash(secrets.token_urlsafe(32))
bearer = HTTPBearer(auto_error=False)
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))
    has_signed_in: Mapped[bool] = mapped_column(default=False, server_default=false())
    is_deleted: Mapped[bool] = mapped_column(default=False, server_default=false())


class StaffSession(Base):
    __tablename__ = "staff_sessions"

    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[int] = mapped_column(index=True)


class Login(BaseModel):
    email: EmailStr
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]


class StaffCreate(Login):
    name: Name
    role: Role
    password: Annotated[str, StringConstraints(min_length=12, max_length=128)]
    section_id: Annotated[int, Field(gt=0)] | None = None


class StaffView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: EmailStr
    role: Role


class LoginResult(BaseModel):
    token: str
    user: StaffView


def token_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def epoch() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    if credentials and len(credentials.credentials) <= 128:
        user = db.scalar(
            select(User)
            .join(StaffSession, StaffSession.user_id == User.id)
            .where(
                StaffSession.token_digest == token_digest(credentials.credentials),
                StaffSession.expires_at > epoch(),
                User.is_deleted.is_(False),
            )
        )
        if user:
            return user
    raise HTTPException(401, "Please sign in.", headers={"WWW-Authenticate": "Bearer"})


def require_registrar(user: Annotated[User, Depends(current_user)]) -> User:
    if user.role != "registrar":
        raise HTTPException(403, "Administrator access is required.")
    return user


def create_staff(db: Session, data: StaffCreate) -> User:
    if data.section_id is not None and data.role != "adviser":
        raise HTTPException(422, "Only adviser accounts can be assigned to a section.")
    user = User(
        name=data.name, email=data.email.lower(), role=data.role,
        password_hash=passwords.hash(data.password),
    )
    try:
        # A re-created account needs a new identity so audit entries still refer to the original account.
        db.execute(update(User).where(User.email == user.email, User.is_deleted.is_(True))
                   .values(email=f"deleted-{secrets.token_hex(16)}@accounts.invalid"))
        db.add(user)
        if data.section_id is not None:
            from .academic import Section

            db.flush()
            # Do not replace an adviser who was assigned while this form was open.
            assigned_id = db.scalar(
                update(Section).where(Section.id == data.section_id, Section.adviser_id.is_(None))
                .values(adviser_id=user.id).returning(Section.id)
            )
            if assigned_id is None:
                db.rollback()
                raise HTTPException(409, "That section is no longer available. Choose another section or leave it unassigned.")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This email address is already registered.") from exc
    db.refresh(user)
    return user


def bootstrap_registrar() -> None:
    email = os.getenv("RAPID_REGISTRAR_EMAIL")
    password = os.getenv("RAPID_REGISTRAR_PASSWORD")
    if not email and not password:
        return
    if not email or not password:
        raise RuntimeError("Set both RAPID_REGISTRAR_EMAIL and RAPID_REGISTRAR_PASSWORD.")
    if not 12 <= len(password) <= 128:
        # Report the setting, not the password that Pydantic would include in the error.
        raise RuntimeError("RAPID_REGISTRAR_PASSWORD must be 12–128 characters.")
    data = StaffCreate(
        name=os.getenv("RAPID_REGISTRAR_NAME", "Jovelyn Dasigan"),
        role="registrar", email=email, password=password,
    )
    with Session(engine) as db:
        if db.scalar(select(User.id).where(User.email == data.email.lower())) is None:
            try:
                create_staff(db, data)
            except HTTPException as error:
                if error.status_code != 409:
                    raise


@router.post("/auth/login", response_model=LoginResult)
def login(data: Login, db: Annotated[Session, Depends(get_db)]):
    user = db.scalar(select(User).where(User.email == data.email.lower(), User.is_deleted.is_(False)))
    if not passwords.verify(data.password, user.password_hash if user else unused_password_hash) or not user:
        raise HTTPException(401, "Email or password is incorrect.")
    token = secrets.token_urlsafe(32)
    now = epoch()
    db.execute(delete(StaffSession).where(StaffSession.expires_at <= now))
    db.add(StaffSession(
        token_digest=token_digest(token), user_id=user.id,
        expires_at=now + int(timedelta(hours=8).total_seconds()),
    ))
    if not user.has_signed_in:
        user.has_signed_in = True
    db.commit()
    return {"token": token, "user": user}


@router.post("/auth/logout", status_code=204)
def logout(
    _user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    db: Annotated[Session, Depends(get_db)],
):
    db.execute(delete(StaffSession).where(StaffSession.token_digest == token_digest(credentials.credentials)))
    db.commit()
    return Response(status_code=204)


@router.get("/auth/me", response_model=StaffView)
def profile(user: Annotated[User, Depends(current_user)]):
    return user


def _staff_accounts(db: Session):
    return db.scalars(select(User).where(User.is_deleted.is_(False)).order_by(User.name, User.id)).all()


@router.get("/staff", response_model=list[StaffView])
def staff(_user: Annotated[User, Depends(require_registrar)], db: Annotated[Session, Depends(get_db)]):
    return _staff_accounts(db)


@router.post("/staff", response_model=StaffView, status_code=201)
def add_staff(
    data: StaffCreate,
    _user: Annotated[User, Depends(require_registrar)],
    db: Annotated[Session, Depends(get_db)],
):
    return create_staff(db, data)


@router.post("/staff/invitations", response_model=StaffInvitationResult, status_code=201)
def create_local_invitation(
    data: StaffInvitation,
    _user: Annotated[User, Depends(require_registrar)],
    db: Annotated[Session, Depends(get_db)],
):
    password = secrets.token_urlsafe(24)
    create_staff(db, StaffCreate(
        name=data.name, email=data.email, role=data.role, section_id=data.section_id, password=password,
    ))
    return StaffInvitationResult(invitation_sent=False, local_password=password)


@router.get("/staff/directory", response_model=list[StaffDirectoryEntry])
def staff_directory(
    _user: Annotated[User, Depends(require_registrar)],
    db: Annotated[Session, Depends(get_db)],
):
    from .academic import Section

    sections = defaultdict(list)
    assigned = select(Section).where(Section.adviser_id.is_not(None)).order_by(
        Section.grade_level, Section.year_id.desc(), Section.name,
    )
    for section in db.scalars(assigned):
        sections[section.adviser_id].append(StaffSection.model_validate(section, from_attributes=True))
    return [
        StaffDirectoryEntry(
            id=user.id, name=user.name, email=user.email, role=user.role,
            status="active" if user.has_signed_in else "pending", sections=sections[user.id],
        )
        for user in _staff_accounts(db)
    ]


@router.delete("/staff/{id}", status_code=204)
def delete_staff(
    id: int,
    actor: Annotated[User, Depends(require_registrar)],
    db: Annotated[Session, Depends(get_db)],
):
    from .academic import Section

    if id == actor.id:
        raise HTTPException(409, "You cannot delete your own account.")
    deleted = db.scalar(update(User).where(User.id == id, User.is_deleted.is_(False))
                        .values(is_deleted=True).returning(User.id))
    if deleted is None:
        raise HTTPException(404, "Staff account not found.")
    db.execute(update(Section).where(Section.adviser_id == id).values(adviser_id=None))
    db.execute(delete(StaffSession).where(StaffSession.user_id == id))
    db.commit()
    return Response(status_code=204)
