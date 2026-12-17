from io import BytesIO
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException

MAX_FILE_BYTES = 10 * 1024 * 1024
MIME_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def validate_attachment(filename: str, data: bytes) -> tuple[str, str, bytes]:
    name = "".join(char for char in PurePath(filename.replace("\\", "/")).name if char.isprintable())
    extension = PurePath(name).suffix.lower()
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, "Lesson plan files must be 10 MB or smaller.")
    valid = {
        ".pdf": data.startswith(b"%PDF-"),
        ".png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": data.startswith(b"\xff\xd8\xff"),
        ".jpeg": data.startswith(b"\xff\xd8\xff"),
    }.get(extension, False)
    if extension == ".docx" and data.startswith(b"PK\x03\x04"):
        try:
            with ZipFile(BytesIO(data)) as archive:
                valid = {"[Content_Types].xml", "word/document.xml"}.issubset(archive.namelist())
        except BadZipFile:
            pass
    if not valid:
        raise HTTPException(422, "Choose a valid PDF, PNG, JPEG, or Word (.docx) file.")
    return f"{name[:-len(extension)][:240]}{extension}", MIME_TYPES[extension], data
