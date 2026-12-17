import json
from io import BytesIO
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

pytest.importorskip("boto3")

from app import aws_spreadsheets
from app.file_limits import XLSX_MEDIA_TYPE


def test_workbook_keeps_inline_response_when_under_lambda_limit():
    response = aws_spreadsheets.aws_workbook_response("roster.xlsx", ("learner",), [("Example",)], ())
    assert response.media_type == XLSX_MEDIA_TYPE
    workbook = load_workbook(BytesIO(response.body))
    assert workbook.active["A2"].value == "Example"


def test_large_workbook_is_stored_as_a_temporary_download(monkeypatch):
    files = Mock()
    files.store_generated.return_value = "downloads/generated"
    files.download_url.return_value = "https://example.test/signed-download"
    monkeypatch.setattr(aws_spreadsheets, "file_store", lambda: files)
    monkeypatch.setattr(aws_spreadsheets, "INLINE_WORKBOOK_LIMIT", 1)

    response = aws_spreadsheets.aws_workbook_response("roster.xlsx", ("learner",), [("Example",)], ())
    assert json.loads(response.body) == {"url": "https://example.test/signed-download"}
    assert files.store_generated.call_args.kwargs == {"temporary": True}
    encoded, media_type = files.store_generated.call_args.args
    assert media_type == XLSX_MEDIA_TYPE
    assert load_workbook(BytesIO(encoded)).active["A2"].value == "Example"
    files.download_url.assert_called_once_with("downloads/generated", "roster.xlsx")
