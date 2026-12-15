import argparse
import json
import sys
from io import BytesIO
from pathlib import Path

from pypdf import PdfWriter

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.forms import FORM_ASSETS, TemplateMapping, prepare_template, read_template  # noqa: E402

SUBJECTS = (
    "filipino", "english", "mathematics", "science", "araling_panlipunan",
    "values_education", "technology_and_livelihood_education", "mapeh",
    "music", "arts", "physical_education", "health",
)


def field(page, path, x, y, width, *, align="left", size=7.5):
    return {
        "page": page, "path": path, "x": x, "y": round(y, 2),
        "max_width": width, "align": align, "font_size": size,
    }


def scholastic_fields(page, index, offset):
    prefix = f"history.{index}"
    if page == 1:
        school_y, class_y, filipino_y, row_height, average_y = 766.06, 754.42, 717.94, 11.64, 554.95
        school_columns = ((63, 107), (219, 51), (310, 93), (435, 90), (561, 20))
        class_columns = ((112, 20), (168, 28), (250, 42), (361, 104))
        final_x, remarks_x = 404, 508
    else:
        school_y, class_y, filipino_y, row_height, average_y = 969.24, 958.08, 923.04, 11.16, 766.78
        school_columns = ((62, 103), (212, 51), (300, 91), (422, 86), (543, 20))
        class_columns = ((109, 20), (164, 27), (243, 41), (350, 100))
        final_x, remarks_x = 391.5, 492

    for suffix, (x, width) in zip(("name", "id", "district", "division", "region"), school_columns, strict=True):
        yield field(page, f"{prefix}.sf10.school.{suffix}", x, school_y + offset, width)
    for suffix, (x, width), align in zip(
        ("grade_level", "section_name", "school_year", "sf10.adviser_name"),
        class_columns, ("center", "center", "center", "left"), strict=True,
    ):
        yield field(page, f"{prefix}.{suffix}", x, class_y + offset, width, align=align)

    # RAPID terms are not equivalent to this form's four quarters.
    for row, subject in enumerate(SUBJECTS):
        y = filipino_y + offset - row * row_height
        yield field(page, f"{prefix}.subjects_by_key.{subject}.final_grade", final_x, y, 52, align="center")
        yield field(page, f"{prefix}.sf10.subject_remarks.{subject}", remarks_x, y, 134, align="center")
    yield field(page, f"{prefix}.general_average", final_x, average_y + offset, 52, align="center")
    yield field(page, f"{prefix}.sf10.promotion_remark", remarks_x, average_y + offset, 134, align="center")


def certification_fields(page, y, columns):
    for (path, shift), (x, width, align) in zip(
        (
            ("student.full_name", 0), ("student.lrn", 0), ("sf10.next_grade", 0),
            ("sf10.school.name", -11.64 if page == 1 else -11.16),
            ("sf10.school.id", -11.64 if page == 1 else -11.16),
            ("school_year", -11.64 if page == 1 else -11.16),
            ("sf10.school_head_name", -46.56 if page == 1 else -44.64),
        ),
        columns, strict=True,
    ):
        yield field(page, path, x, y + shift, width, align=align)


def mapping_fields():
    for path, x, width in (
        ("student.last_name", 80, 102), ("student.first_name", 235, 111),
        ("student.extension_name", 418, 25), ("student.middle_name", 517, 64),
    ):
        yield field(1, path, x, 909, width)
    for path, x, width in (
        ("student.lrn", 208, 112), ("sf10.birth_date", 407.8, 114), ("student.sex", 541.8, 78),
    ):
        yield field(1, path, x, 897.34, width, align="center")
    for index, (page, offset) in enumerate(((1, 0), (1, -294.53), (2, 0), (2, -278.57), (2, -557.11))):
        yield from scholastic_fields(page, index, offset)
    yield from certification_fields(1, 153.62, (
        (221, 125, "center"), (360.5, 70, "center"), (571, 19, "center"),
        (173, 162, "center"), (336, 74, "center"), (524.6, 111, "center"), (296, 198, "center"),
    ))
    yield field(2, "sf10.page_count", 548, 983.4, 29, align="center", size=6.36)
    yield from certification_fields(2, 100.58, (
        (214.8, 120, "center"), (349.4, 68, "center"), (553, 19, "center"),
        (168.3, 157, "center"), (325.5, 72, "center"), (508, 107, "center"), (287, 192, "center"),
    ))


def main():
    parser = argparse.ArgumentParser(description="Bundle the supplied SF10-JHS front and back.")
    parser.add_argument("front", type=Path)
    parser.add_argument("back", type=Path)
    args = parser.parse_args()

    writer = PdfWriter()
    for path in (args.front, args.back):
        reader, layouts, _ = read_template(path.read_bytes(), check_static=True)
        if len(layouts) != 1 or (layouts[0].width, layouts[0].height) != (612, 1008):
            parser.error(f"{path.name} must be a single page in the supplied legal-size layout.")
        writer.add_page(reader.pages[0])
    combined = BytesIO()
    writer.write(combined)
    mapping = TemplateMapping.model_validate({"fields": list(mapping_fields())})
    printable, _ = prepare_template(combined.getvalue(), mapping)
    (FORM_ASSETS / "sf10.pdf").write_bytes(printable)
    (FORM_ASSETS / "sf10.json").write_text(json.dumps(mapping.model_dump(), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
