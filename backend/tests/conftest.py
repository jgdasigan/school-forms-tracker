from datetime import date
from io import BytesIO

import pytest
import xlwt
from openpyxl import Workbook


@pytest.fixture
def sf1_file():
    def build(extension="xls", *, birth_date="05-06-2011", school_year="2026 - 2027"):
        cells = {
            (1, 1): "School Form 1 (SF 1) School Register",
            (4, 20): school_year, (4, 31): "Grade 10 ", (4, 39): " Jade ",
            (5, 1): "LRN", (5, 3): "NAME\n(Last Name, First Name, Middle Name)",
            (5, 8): "BIRTH DATE\n(mm/dd/yyyy)",
            (7, 1): "012345678901", (7, 3): "Sample, Alex", (7, 8): birth_date, (7, 10): 99,
            (8, 1): 1, (8, 3): "<=== TOTAL MALE",
            (9, 1): 123456789012, (9, 3): "Sample, Casey", (9, 8): date(2012, 1, 2), (9, 10): 99,
            (10, 1): 1, (10, 3): "<=== TOTAL FEMALE",
            (11, 1): 2, (11, 3): "<=== COMBINED",
            (12, 1): "List and Code of Indicators under REMARKS column",
        }
        buffer = BytesIO()
        if extension == "xls":
            workbook = xlwt.Workbook()
            sheet = workbook.add_sheet("SF1")
            date_style = xlwt.easyxf(num_format_str="MM/DD/YYYY")
            for (row, column), value in cells.items():
                if isinstance(value, date):
                    sheet.write(row - 1, column - 1, value, date_style)
                else:
                    sheet.write(row - 1, column - 1, value)
        else:
            workbook = Workbook()
            workbook.active.title = "SF1"
            for (row, column), value in cells.items():
                workbook.active.cell(row, column, value)
        workbook.save(buffer)
        return f"school-register.{extension}", buffer.getvalue()

    return build
