import argparse
import json
import re
import subprocess
import sys
from copy import copy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from pypdf import PdfReader, PdfWriter

BACKEND = Path(__file__).resolve().parents[1]
SHEET = "SF9 - GRADE 4-10"
ASSETS = BACKEND / "app" / "assets"
# The outer border finishes at AD52; the empty row and column leave room for the strokes.
PRINT_AREA = "A1:AE53"

# Only layout labels may survive from the sample workbook. Learner data and formulas are never exported.
LAYOUT_CELLS = """
B4 B5 B7 B8 B10 B12 B14 B17 H17 J17 B18 H18 J18 B19 B21 C22 B23 C24 B25
B28 H28 B29 B30 F30 I30 J30 F31 G31 H31 B32 B33 B34 B35 B36 B37 B38 B39 B40 B41 B42
B45 C46 F46 I46 C47 F47 I47 C48 F48 I48 C49 F49 I49 C50 F50 I50 C51 F51 I51
Q4 R4 S4 T4 U4 V4 W4 X4 Y4 Z4 AA4 AB4 AC4 Q5 Q7 Q9 Q14 Q15 Q19 Q23 Q28
R29 R30 R31 Q33 Q34 Q35 Q37 Q38 Q40 X41 Q43 Q45 Q46 X46 Q50
""".split()

SUBJECTS = (
    "filipino", "english", "mathematics", "science", "araling_panlipunan",
    "values_education", "technology_and_livelihood_education", "mapeh",
    "music_and_arts", "physical_education_and_health",
)


def fields():
    yield from (
        ("B15", "sf9.school_year_label", 290),
        ("C17", "student.full_name", 172),
        ("C18", "student.lrn", 106),
        ("I17", "student.age", 35),
        ("K17", "student.sex", 53),
        ("I18", "grade_level", 35),
        ("K18", "section_name", 55),
        ("B27", "sf9.school_head_name", 145),
        ("H27", "sf9.adviser_name", 164),
        ("X40", "sf9.adviser_name", 140),
        ("Q41", "sf9.school_head_name", 162),
        ("Q49", "sf9.school_head_name", 162),
        ("I42", "general_average", 35),
        ("J42", "sf9.average_remark", 73),
    )
    for row, subject in enumerate(SUBJECTS, 32):
        prefix = f"subjects_by_key.{subject}"
        for term, column in enumerate("FGH", 1):
            yield f"{column}{row}", f"{prefix}.term_grades.{term}", 30
        yield f"I{row}", f"{prefix}.final_grade", 30
        if row <= 39:
            yield f"J{row}", f"sf9.subject_remarks.{subject}", 65

    month_columns = ("R", "S", "T", "U", "V", "W", "X", "Y", "Z", "AA", "AB")
    for row, metric in ((5, "school_days"), (7, "days_present"), (9, "days_absent")):
        for month, column in zip((6, 7, 8, 9, 10, 11, 12, 1, 2, 3, 4), month_columns, strict=True):
            yield f"{column}{row}", f"attendance_by_month.{month}.{metric}", 23
        yield f"AC{row}", f"attendance_totals.{metric}", 40


def save_layout(source: Path, destination: Path, markers: dict[str, str]) -> None:
    workbook = load_workbook(source, keep_links=False)
    sheet = workbook[SHEET]
    for other in list(workbook):
        if other is not sheet:
            workbook.remove(other)
    workbook.defined_names.clear()
    sheet.defined_names.clear()
    sheet.data_validations.dataValidation.clear()
    for row in sheet[PRINT_AREA]:
        for cell in row:
            if cell.coordinate not in LAYOUT_CELLS or cell.data_type in {"f", "e"}:
                # Empty merged cells are read-only; only actual values need to be removed.
                if cell.value is not None:
                    cell.value = None
            elif cell.hyperlink:
                cell.hyperlink = None
    for coordinate, marker in markers.items():
        cell = sheet[coordinate]
        cell.value = marker
        font = copy(cell.font)
        font.name, font.size, font.bold, font.italic = "DejaVu Sans Mono", 9, False, False
        cell.font = font
    sheet.print_area = PRINT_AREA
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = sheet.page_setup.fitToHeight = 1
    workbook.save(destination)
    workbook.close()


def locate_markers(marked_pdf: Path) -> dict[str, tuple[float, float, float]]:
    reader = PdfReader(marked_pdf)
    if len(reader.pages) != 1:
        raise ValueError("The SF9 worksheet did not export as one page.")
    positions = {}

    def visit(text, current, local, _font, size):
        marker = text.strip()
        if re.fullmatch(r"M[0-9]{2}", marker):
            a, b, c, d, e, f = current
            x, y = local[4:]
            positions[marker] = (x * a + y * c + e, x * b + y * d + f, size * abs(a))

    reader.pages[0].extract_text(visitor_text=visit)
    return positions


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the blank RAPID SF9 PDF and field mapping.")
    parser.add_argument("workbook", type=Path)
    source = parser.parse_args().workbook
    sys.path.insert(0, str(BACKEND))
    from app.forms import STATIC_PAGE_KEYS, TemplateMapping, prepare_template

    definitions = list(fields())
    markers = {coordinate: f"M{index:02}" for index, (coordinate, *_) in enumerate(definitions)}
    with TemporaryDirectory() as working_dir:
        directory = Path(working_dir)
        blank, marked = (directory / f"{name}.xlsx" for name in ("sf9", "marked"))
        save_layout(source, blank, {})
        save_layout(source, marked, markers)
        subprocess.run(
            ["libreoffice", f"-env:UserInstallation={(directory / 'profile').as_uri()}",
             "--headless", "--convert-to", "pdf", "--outdir", str(directory), str(blank), str(marked)],
            check=True, timeout=60,
        )
        positions = locate_markers(marked.with_suffix(".pdf"))
        missing = markers.values() - positions.keys()
        if missing:
            raise ValueError(f"Missing PDF markers: {', '.join(sorted(missing))}")
        mapped_fields = []
        for coordinate, path, width in definitions:
            x, y, size = positions[markers[coordinate]]
            align = "left" if coordinate in {"C17", "C18"} else "center"
            if align == "center":
                x += 3 * 0.602 * size / 2
            mapped_fields.append({
                "page": 1, "path": path, "x": round(x, 2), "y": round(y, 2),
                "font_size": 8, "max_width": width, "align": align,
            })
        mapping = {"fields": mapped_fields}
        writer = PdfWriter()
        for page in PdfReader(blank.with_suffix(".pdf")).pages:
            writer.add_page(page, excluded_keys=set(page.keys()) - STATIC_PAGE_KEYS)
        flat = BytesIO()
        writer.write(flat)
        pdf, count = prepare_template(flat.getvalue(), TemplateMapping.model_validate(mapping))
        if count != 1:
            raise ValueError("The blank SF9 did not export as one page.")
    ASSETS.mkdir(exist_ok=True)
    (ASSETS / "sf9.pdf").write_bytes(pdf)
    (ASSETS / "sf9.json").write_text(json.dumps(mapping, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
