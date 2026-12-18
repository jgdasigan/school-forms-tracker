# DepEd form templates

Advisers can preview, download, or print the current blank SF1, SF9, and SF10 PDFs under **Forms Management → DepEd Forms Templates**. Opening a form fetches the latest version saved by an administrator. The built-in SF1 is the [School Register published by DepEd Catanduanes](https://catanduanes.deped.gov.ph/files/SF1-School-Register.pdf). [DepEd’s school form guidance](https://www.deped.gov.ph/2018/03/07/do-11-s-2018-guidelines-on-the-preparation-and-checking-of-school-forms/) covers the SF9 report card and SF10 academic record.

## Generated SF9 and SF10-JHS PDFs

SMART overlays learner data onto a static PDF. The built-in SF9 template uses the Pateros National High School **SF9 - GRADE 4-10** worksheet supplied with the ECR sample, exported as a one-page A4 landscape PDF with both outer borders included. Single and section downloads use it unless an administrator uploads a replacement. SMART fills the learner name, LRN, age, sex, grade, section, year, signatory names, grades, and available attendance. Age is calculated in completed years from the recorded birth date and the current date in Manila. If the birth date is missing, age stays blank. Custom SF9 mappings can use `student.age`. Worksheet cells without corresponding SMART records, such as signatures and comments, remain blank. Final grades and the general average appear once saved in SMART.

An ECR masterlist or grade upload saves the section’s school head from `INPUT DATA!F19` and adviser from `INPUT DATA!F26`. Blank cells preserve previously saved names. Without a workbook adviser, SF9 uses the assigned adviser’s account name. These cells only set printed names; they do not assign staff accounts or add signatures. Re-upload a workbook for sections imported before this feature. Custom SF9 mappings can use `sf9.school_head_name` and `sf9.adviser_name`.

SF9 overlays use Arial for term grades and the general average, and Bookman Old Style for other fields. On Windows or WSL, SMART can read the installed TrueType fonts. On a hosted backend, mount the font files and set `RAPID_SF9_ARIAL_FONT_PATH` and `RAPID_SF9_BOOKMAN_FONT_PATH` to their paths. Without an installed or configured font, SMART uses its bundled PDF font for that text. The worksheet labels and SF10 fonts are unchanged.

The supplied legal-size (8.5 × 14 in) **SF10-JHS** front and back are built in. SMART fills the learner’s LRN, birth date, sex and recorded name parts; the full name is printed in certification even when the profile stores only a full name. The school name, ID, district, division, and region are from Pateros National High School’s ECR header. Every scholastic block uses its own year, grade, section, adviser, final ratings, and available promotion remarks. Certification uses the latest locked year and that section’s recorded school head. Printed names do not constitute signatures.

The built-in form fits five locked enrollments in chronological order, including repeated grades. For longer histories, upload a mapping and PDF with additional scholastic blocks. Unlocked grades are excluded, and the quarterly fields stay blank because SMART’s three terms are not the form’s four quarters. SMART also leaves signatures, certification dates, seals, elementary entry credentials, remedial records, and any unrecorded learner details blank. Add confirmed first, middle, last, and extension fields through the masterlist template if they should print in separate boxes; SMART does not guess them from the full name.

## Replace a template (optional)

1. As an administrator, obtain the approved official worksheet through your school’s authorized DepEd access. Start with a **blank** copy: do not upload learner details, signatures, or a previously filled form.
2. Export the worksheet's intended print area to a static PDF using the school's approved paper size, orientation, and margins. Keep all pages you want in each download. Export again if the PDF has editable fields, links, comments, scripts, attachments, or password protection.
3. In **School Data Management → Manage Form Templates**, select the form type and submit the PDF. For SF9 and SF10, measure the boxes on the PDF and provide the JSON field mapping. SF1 only needs the blank PDF because SMART does not generate a filled SF1. A valid upload overrides the built-in layout for adviser previews and, for SF9 and SF10, generated forms. An invalid replacement leaves the previous configuration in place.
4. Verify all pages using the blank preview in **Current templates**. For SF9 and SF10, also generate a form with a test record and check long names and missing term records. Print at **Actual size / 100%** on the matching paper, with scaling disabled. SMART retains the template’s page size, crop, rotation, and printed content; it does not calculate the worksheet’s formulas.

## Coordinate mapping

The mapping is an object containing a `fields` array. Use `page` (1-based), `path`, `x`, and `y` for every field. Measurements are **PDF points** (72 points per inch, approximately 2.8346 points per millimeter), from the lower-left of the **visible page as displayed upright**, after cropping and rotation. `x` is the horizontal alignment anchor and `y` is the text baseline. Larger `y` values position text higher on the page.

Optional settings are `font_size` (default 9, range 4–36), `align` (`left`, `center`, or `right`; default `left`), and `max_width` in points (default is the space available on the visible page according to the alignment). SMART can shrink the text to 4 points when necessary. It reports an error if a value still cannot fit or the embedded font cannot print a character; it does not truncate official data. A missing or null value leaves the box blank. Text is printed on one line; consecutive whitespace is collapsed. Only scalar values can be printed; booleans print as `Yes` or `No`. Field positions in error messages refer to the 1-based position in `fields`.

These are illustrative positions only, not coordinates for an official worksheet:

```json
{
  "fields": [
    {"page": 1, "path": "student.full_name", "x": 95, "y": 680, "max_width": 250},
    {"page": 1, "path": "student.lrn", "x": 95, "y": 660, "max_width": 100},
    {"page": 1, "path": "subjects_by_key.science.term_grades.1", "x": 350, "y": 285, "align": "right", "max_width": 40},
    {"page": 1, "path": "attendance_by_term.1.days_present", "x": 350, "y": 425, "align": "right", "max_width": 40}
  ]
}
```

### Supported paths

- **Learner and enrollment:** `student.full_name` (`student.name` is an alias), `student.lrn`, `school_year`, `grade_level`, `section_name`, `general_average`, `promotion_eligible`, or `enrollment.status`, `enrollment.locked` and `enrollment.start_term`. Optional masterlist fields include `student.first_name`, `student.middle_name`, `student.last_name`, `student.extension_name`, `student.birth_date` (ISO date), and `student.sex`. The academic detail's existing fields remain available, including `section.name`, `section.grade_level`, and `year.name`.
- **Grades:** `subjects_by_key.science.term_grades.1`, `subjects_by_key.science.final_grade`, and `subjects_by_key.science.subject`. A subject key is its lowercase name with accents removed and nonalphanumeric runs converted to underscores (for example, `araling_panlipunan`). A mapping that resolves to an ambiguous normalized subject is rejected; use an indexed path or resolve the conflicting subject names. Use term keys `1`–`3` for SMART’s stored terms. The original arrays remain available as `grades.0.subject`, `grades.0.term`, `grades.0.grade`, `finals.0.subject`, and `finals.0.grade`. Indices start at 0; a named subject path is preferable for a fixed printed row.
- **Attendance:** `attendance_by_month.7.days_present` reads July’s attendance. Monthly school days start from the June–April calendar (201 days) and use saved monthly values where available. `attendance_totals` counts each month once; only recorded values contribute to days present or absent. Manual entries override the workbook for the same month without discarding imported days present when only school days were edited. `attendance_by_term` uses manual monthly records in that term when available. Workbook months aren’t assigned to a term. Existing term totals remain the school-year fallback for records with no monthly data.
- **SF10-JHS history:** `history.0.school_year` and `history.0.subjects_by_key.science.final_grade` refer to the oldest locked enrollment. `history_by_grade_level.7.subjects_by_key.science.final_grade` selects the latest locked Grade 7 record; use `history.N` to include multiple records for repeated grades. `history.0.sf10.adviser_name` and `history.0.sf10.school_head_name` read that section’s printed names. Unprefixed fields refer to the latest locked enrollment. For example, `sf10.birth_date` formats the birth date as `MM/DD/YYYY`, and `sf10.school_head_name` prints the latest locked record’s school head. Unlocked records are excluded.

Only map information recorded in SMART. Blank values cannot distinguish an unmapped or misspelled path from a missing data point, so check the output against known values. A school may need to complete other official fields separately.

## Rebuild the bundled forms

From the project root, run `.venv/bin/python backend/tools/build_sf9_template.py /path/to/ecr-workbook.xlsx` with LibreOffice Calc and the DejaVu Sans Mono font available. The tool exports the print layout without the workbook’s sample values or formulas and rebuilds the PDF and mapping in `backend/app/assets`. LibreOffice is not needed to run SMART or print the forms.

For SF10-JHS, run `.venv/bin/python backend/tools/build_sf10_template.py /path/to/front.pdf /path/to/back.pdf` with the supplied blank layouts. It combines the two pages in print order and rebuilds the matching JSON coordinates. A revised layout must be measured again.

## HTTP API

All routes require an active staff bearer token. Responses do not expose stored field mappings.

- `GET /api/forms/templates` — Any authorized staff member. A built-in template reports `configured: true`, its page count, and `updated_at: null`. Uploaded templates report their upload timestamp. Unconfigured forms have `configured: false` and a null page count.
- `GET /api/forms/templates/{form_type}/preview` — Any authorized staff member. Returns the blank PDF for preview, download, or printing.
- `POST /api/forms/templates/{form_type}` — Administrator only; `form_type` is `sf1`, `sf9`, or `sf10`. Send `multipart/form-data` with file part `template`. SF9 and SF10 also require the JSON string part `mapping`. Returns the saved form’s status object.
- `GET /api/forms/sf9/{enrollment_id}` — Administrator or assigned adviser. Returns the current enrollment’s SF9.
- `GET /api/forms/sf10/{lrn}` — Supply a 12-digit LRN. Administrators receive all locked history. Advisers receive only locked history from sections assigned to them; the PDF may not cover all years.
- `GET /api/forms/{form_type}/sections/{section_id}` — Administrator or assigned adviser. Returns one merged PDF with the template repeated for each learner in name order. If any learner has no locked history visible to the caller, the SF10-JHS batch is rejected so it cannot silently omit a learner.

Downloads are PDF attachments with `Cache-Control: no-store`; filenames do not include learner names or LRNs. Disable access logging or redact the SF10-JHS learner URL at the API server, proxies, and observability tools because its path contains an LRN.

Missing or out-of-scope records return `404`, insufficient role returns `403`, history that does not fit the built-in SF10-JHS layout returns `409`, invalid mappings or unusable template PDFs return `422`, and upload or download budget errors return `413`. Upload limits are 5 MiB for the PDF, 128 KiB for the JSON mapping, 12 pages, and 1,000 mapped fields. Batches are limited to 100 learners and 240 pages, and PDF output to 32 MiB. Overly complex page content is also rejected.
