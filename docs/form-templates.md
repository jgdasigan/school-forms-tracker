# Configure official SF9 and SF10-JHS PDFs

RAPID overlays learner data onto a school-approved blank SF9 or SF10-JHS (Junior High School Learner’s Permanent Academic Record) PDF. The API uses `sf10` for SF10-JHS. [DepEd LIS Support](https://support.lis.deped.gov.ph/support/) is the official starting point; access to LIS/EBEIS materials requires authorized credentials. RAPID does not ship, download, or substitute a blank form.

## Set up the template

1. As registrar, obtain the approved official worksheet through your school’s authorized DepEd access. Start with a **blank** copy: do not upload learner details, signatures, or a previously filled form.
2. Export the worksheet's intended print area to a static PDF using the school's approved paper size, orientation, and margins. Keep all pages you want in each download. Export again if the PDF has editable fields, links, comments, scripts, attachments, or password protection.
3. Measure the boxes on the actual PDF and write the JSON mapping. In RAPID’s School Setup, select the form type and submit the PDF and mapping together. A valid upload replaces that form’s configuration for all backend instances sharing the database. An invalid replacement leaves the previous configuration in place.
4. Verify the result against the approved worksheet using a permitted test record. Print at **Actual size / 100%** on the matching paper, with scaling disabled. Check all pages, long names, and a learner with missing term records before using the template for official records. RAPID retains the template’s page size, crop, rotation, and printed content; it does not calculate the worksheet’s formulas.

## Coordinate mapping

The mapping is an object containing a `fields` array. Use `page` (1-based), `path`, `x`, and `y` for every field. Measurements are **PDF points** (72 points per inch, approximately 2.8346 points per millimeter), from the lower-left of the **visible page as displayed upright**, after cropping and rotation. `x` is the horizontal alignment anchor and `y` is the text baseline. Larger `y` values position text higher on the page.

Optional settings are `font_size` (default 9, range 4–36), `align` (`left`, `center`, or `right`; default `left`), and `max_width` in points (default is the space available on the visible page according to the alignment). RAPID can shrink the text to 4 points when necessary. It reports an error if a value still cannot fit or the embedded font cannot print a character; it does not truncate official data. A missing or null value leaves the box blank. Text is printed on one line; consecutive whitespace is collapsed. Only scalar values can be printed; booleans print as `Yes` or `No`. Field positions in error messages refer to the 1-based position in `fields`.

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
- **Grades:** `subjects_by_key.science.term_grades.1`, `subjects_by_key.science.final_grade`, and `subjects_by_key.science.subject`. A subject key is its lowercase name with accents removed and nonalphanumeric runs converted to underscores (for example, `araling_panlipunan`). A mapping that resolves to an ambiguous normalized subject is rejected; use an indexed path or resolve the conflicting subject names. Use term keys `1`–`3` for RAPID’s stored terms. The original arrays remain available as `grades.0.subject`, `grades.0.term`, `grades.0.grade`, `finals.0.subject`, and `finals.0.grade`. Indices start at 0; a named subject path is preferable for a fixed printed row.
- **Attendance:** `attendance_by_month.7.days_present` reads July's SF2 data. For term totals, use `attendance_by_term.1.school_days`, `attendance_by_term.1.days_present`, or `attendance_by_term.1.days_absent`. RAPID uses the entered term total when present and otherwise adds the recorded monthly rows for that term. `attendance_totals.days_present` sums those terms without counting a month twice. Direct data is available as `attendance.0.days_present` and `monthly_attendance.0.days_present`.
- **SF10-JHS history:** `history.0.school_year` and `history.0.subjects_by_key.science.final_grade` refer to the oldest locked enrollment. `history_by_grade_level.7.subjects_by_key.science.final_grade` selects the latest locked Grade 7 record; use `history.N` to include multiple records for repeated grades. Unprefixed fields refer to the latest locked enrollment. Each history entry supports the same paths as SF9; unlocked records are excluded.

Only map information recorded in RAPID. Blank values cannot distinguish an unmapped or misspelled path from a missing data point, so check the output against known values. A school may need to complete other official fields separately.

## HTTP API

All routes require an active staff bearer token. Responses do not expose stored template files or mappings.

- `GET /api/forms/templates` — Any authorized staff member. Returns `{"sf9":{"configured":false,"page_count":null,"updated_at":null},"sf10":{"configured":true,"page_count":2,"updated_at":"2026-07-12T08:30:00+00:00"}}`, with no stored values for unconfigured forms.
- `POST /api/forms/templates/{form_type}` — Registrar only; `form_type` is `sf9` or `sf10`. Send `multipart/form-data` with file part `template` and a JSON string part `mapping`. Returns the saved form’s status object.
- `GET /api/forms/sf9/{enrollment_id}` — Registrar or assigned adviser. Returns the current enrollment’s SF9.
- `GET /api/forms/sf10/{lrn}` — Registrar only. Supply a 12-digit LRN; the form uses locked history only.
- `GET /api/forms/{form_type}/sections/{section_id}` — Returns one merged PDF with the complete template repeated for each learner in name order. SF9 is available to the registrar and assigned adviser; SF10-JHS is registrar-only. If any learner has no locked academic history, the SF10-JHS batch is rejected so it cannot silently omit a learner.

Downloads are PDF attachments with `Cache-Control: no-store`; filenames do not include learner names or LRNs. Disable access logging or redact the SF10-JHS learner URL at the API server, proxies, and observability tools because its path contains an LRN.

An unconfigured form returns `409` to authorized callers; there is no fallback PDF. Missing or out-of-scope records return `404`, insufficient role returns `403`, invalid mappings or unusable template PDFs return `422`, and upload or download budget errors return `413`. Upload limits are 5 MiB for the PDF, 128 KiB for the JSON mapping, 12 pages, and 1,000 mapped fields. Batches are limited to 100 learners and 240 pages, and PDF output to 32 MiB. Overly complex page content is also rejected.
