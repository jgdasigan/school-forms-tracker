from collections.abc import Iterable

from fastapi.responses import JSONResponse, Response

from .aws_files import file_store
from .file_limits import XLSX_MEDIA_TYPE
from .spreadsheets import workbook_response

# Binary responses expand in the Lambda proxy envelope, so keep headroom below its 6 MiB limit.
INLINE_WORKBOOK_LIMIT = 4 * 1024 * 1024


def aws_workbook_response(
    filename: str, columns: tuple[str, ...], rows: Iterable[Iterable[object]], instructions: Iterable[str],
) -> Response:
    response = workbook_response(filename, columns, rows, instructions)
    if len(response.body) <= INLINE_WORKBOOK_LIMIT:
        return response
    files = file_store()
    key = files.store_generated(response.body, XLSX_MEDIA_TYPE, temporary=True)
    return JSONResponse({"url": files.download_url(key, filename)})
