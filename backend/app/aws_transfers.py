import re
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from .aws_files import TRANSFER_LIFETIME, CheckedUpload, PendingUpload, file_store
from .aws_workspace import Staff, StaffIdentity, records_table
from .file_limits import MAX_SPREADSHEET_BYTES, MAX_TEMPLATE_BYTES, XLS_MEDIA_TYPE, XLSX_MEDIA_TYPE
from .lesson_files import MAX_FILE_BYTES, MIME_TYPES

router = APIRouter(tags=["file transfers"])
UploadPurpose = Literal["lesson", "spreadsheet", "template"]
UPLOAD_RULES = {
    "lesson": (MAX_FILE_BYTES, MIME_TYPES),
    "spreadsheet": (MAX_SPREADSHEET_BYTES, {".xlsx": XLSX_MEDIA_TYPE, ".xls": XLS_MEDIA_TYPE}),
    "template": (MAX_TEMPLATE_BYTES, {".pdf": "application/pdf"}),
}


class UploadRequest(BaseModel):
    purpose: UploadPurpose
    filename: Annotated[str, Field(min_length=1, max_length=1024)]
    content_type: Annotated[str, Field(max_length=200)] = ""
    size: Annotated[int, Field(gt=0)]


class UploadForm(BaseModel):
    upload_id: str
    url: str
    fields: dict[str, str]
    expires_in: int


@dataclass(frozen=True)
class StaffUpload:
    filename: str
    pending: PendingUpload
    checked: CheckedUpload

    def as_upload_file(self) -> UploadFile:
        return UploadFile(BytesIO(self.checked.data), filename=self.filename)


def upload_key(staff: StaffIdentity, upload_id: str):
    return {"pk": f"STAFF_UPLOAD#{staff.subject}", "sk": upload_id}


@router.post("/transfers", status_code=201, response_model=UploadForm)
def create_upload(data: UploadRequest, staff: Staff):
    if data.purpose == "template" and staff.role != "registrar":
        raise HTTPException(403, "Administrator access is required.")
    maximum, content_types = UPLOAD_RULES[data.purpose]
    basename = PurePosixPath(data.filename.replace("\\", "/")).name
    name = "".join(char for char in basename if char.isprintable())
    extension = PurePosixPath(name).suffix.lower()
    if extension not in content_types:
        allowed = ", ".join(sorted(content_types))
        raise HTTPException(422, f"Choose a file with one of these extensions: {allowed}.")
    if data.size > maximum:
        raise HTTPException(413, f"The file must be {maximum // (1024 * 1024)} MB or smaller.")
    name = f"{name[:-len(extension)][:240]}{extension}"
    # Browser MIME values can be empty or inaccurate; the consuming route validates the bytes.
    pending, post = file_store().start_upload(content_types[extension], data.size)
    upload_id = pending.key.removeprefix("uploads/")
    records_table().put_item(
        Item={
            **upload_key(staff, upload_id),
            "filename": name,
            "purpose": data.purpose,
            "content_type": pending.content_type,
            "maximum_bytes": pending.maximum_bytes,
            "upload_expires_at": int(time.time()) + TRANSFER_LIFETIME,
        },
        ConditionExpression="attribute_not_exists(pk)",
    )
    return UploadForm(upload_id=upload_id, expires_in=TRANSFER_LIFETIME, **post)


def _upload_unavailable() -> HTTPException:
    return HTTPException(409, {
        "code": "upload_unavailable",
        "message": "The staged file is no longer available. Try again to upload it.",
    })


def read_staff_upload(staff: StaffIdentity, upload_id: str, purpose: UploadPurpose) -> StaffUpload:
    # DynamoDB expiry is asynchronous, so an expired intent must be rejected on read.
    if not re.fullmatch(r"[a-f0-9]{32}", upload_id):
        raise HTTPException(422, "Choose and upload the file again.")
    item = records_table().get_item(Key=upload_key(staff, upload_id), ConsistentRead=True).get("Item")
    if not item or item["purpose"] != purpose or int(item["upload_expires_at"]) <= int(time.time()):
        raise _upload_unavailable()
    pending = PendingUpload(f"uploads/{upload_id}", item["content_type"], int(item["maximum_bytes"]))
    try:
        checked = file_store().read_upload(pending)
    except HTTPException as error:
        if error.status_code != 409:
            raise
        raise _upload_unavailable() from error
    if len(checked.data) != pending.maximum_bytes:
        raise HTTPException(422, "The uploaded file size does not match the selected file.")
    return StaffUpload(item["filename"], pending, checked)


def spreadsheet_upload(staff: Staff, file: Annotated[str | UploadFile, Form()]) -> UploadFile:
    if isinstance(file, str):
        return read_staff_upload(staff, file, "spreadsheet").as_upload_file()
    return file
