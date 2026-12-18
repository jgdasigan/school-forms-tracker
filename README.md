## TO DO

- DepEd Forms should provide a feature that lets the users edit the forms and saved changes will reflect across the app 

 ================================================ 

# SMART — School Forms Tracker

School Forms Management and Automated Records Tracking. SMART is a Junior High School workspace for Grades 7–10, with a FastAPI API and a React frontend. The teacher planner keeps recurring classes, dated events, and optional calendar deadlines for personal tasks.

## Run locally

Prerequisites: Python 3.12 and Node.js 22.

From the project directory:

**Windows PowerShell**

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe create_local_credentials.py
.\.venv\Scripts\python.exe -m uvicorn app.main:app --env-file .env --no-access-log --reload --reload-dir app
```

Skip the `cd backend` step if your prompt is already in `backend`, and skip venv creation if you already have a compatible venv there.

**macOS / Linux**

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
.venv/bin/python backend/create_local_credentials.py
cd backend
../.venv/bin/uvicorn app.main:app --env-file .env --no-access-log --reload --reload-dir app
```

In another terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open [http://127.0.0.1:5174](http://127.0.0.1:5174). On first startup, SMART creates the registrar account using `RAPID_REGISTRAR_EMAIL` and `RAPID_REGISTRAR_PASSWORD` from the gitignored `backend/.env`. If the account already exists, use its existing password; changing `.env` does not reset it. The generator creates a random password and leaves an existing `.env` untouched unless you request a repair. By default, Vite proxies API calls to port 8000, and the API stores data in `backend/rapid.db`. Use separate backend secrets for production and remove the bootstrap password from the service environment after initial setup.

If port 8000 is occupied, add `--port 8001` to the Uvicorn command and set `SMART_DEV_API_URL` to `http://127.0.0.1:8001` before running Vite. In PowerShell, run `$env:SMART_DEV_API_URL = 'http://127.0.0.1:8001'` in the frontend terminal before `npm run dev`.

If startup rejects the registrar password, rerun the credential generator with `--repair-password` after `create_local_credentials.py`. This replaces a missing password or one outside the 12–128 character limit in `backend/.env`, leaving the other settings intact. Stop and restart Uvicorn. Once it reports `Application startup complete`, [the API health endpoint](http://127.0.0.1:8000/api/health) should return `{"status":"ok"}`.

### Test an adviser account locally

1. Sign in as the local registrar and select the school year to test. If needed, use **School Data Management → Setup A School Year** and **Configure Grade Levels and Advisers** to create a year and an unassigned section.
2. Open **School Data Management → Create an Adviser Account**. Enter a first and last name and an unused test email (for example, `adviser@school.test`). Keep the role set to **Adviser**, select the section, and submit. Copy the generated sign-in password from the success notice. Local development does not send an email.
3. Open [SMART](http://127.0.0.1:5174) in a private window and sign in with that email and password. Check that the dashboard lists only assigned sections for the selected year and that the adviser can create a calendar event and a task. In the registrar window, refresh **Grade Level Advisers** and check that the account changed from **Pending** to **Active**.

## School workflows

Advisers have a dashboard and full access to their own **My Calendar** and **Task Board**, plus **Student Masterlist**, **Grade Management**, and **Promotion & Sectioning**. **Forms Management** contains **DepEd Forms Templates** and **DepEd Form Generation**. Learner records and uploads are limited to assigned sections. Advisers can review placement decisions but cannot lock grades or transfer learners. Their SF10 includes only locked history from their assigned sections. Setup and SF10 releases stay with administrators.

- **School Year & Class Setup:** Set the active year, invite advisers, configure Grade 7–10 sections, and assign advisers. Upload a class masterlist here to create or update profiles. Create past-year sections before importing or entering historical final grades.
- **Grade Level Advisers (admins only):** Search staff accounts, filter section assignments by grade, and check first-sign-in status. In AWS, Cognito emails temporary passwords and admins can resend pending invitations. Local development shows a generated test password instead of sending email.
- **Student Masterlist:** Search by learner name or LRN and view profiles, grades, and available school forms. Choose a school year to see the records for that year.
- **Grade Management:** Choose a class and term, search for a learner, and open their record to review or edit grades and attendance. To import workbook grades and school-year attendance, use the masterlist upload described below.
- **Promotion & Sectioning:** Review each learner. Use the pencil beside **Provisional final** to save grade corrections without locking the record. Then lock the final grades and assign the next school year's section. Retained learners stay in the same grade; promoted Grades 7–9 move up, and eligible Grade 10 learners are marked completed. The provisional default uses the mean of the three terms per subject, the mean of the subject finals, and a passing floor of 75 per subject; it is **not** a DepEd conversion, rounding, or remediation policy. Supply confirmed final grades or promotion decisions for the school's policy, including for Term 3 onboarding.
- **DepEd Forms:** Preview, download, or print a blank SF1, SF9, or SF10. Staff can also generate SF9 and SF10 for one learner or merge a section into one PDF. SF10 uses locked academic history. In **School Data Management → Manage Form Templates**, an administrator can replace any blank PDF. SF9 and SF10 replacements also require field mappings. See [form template setup](docs/form-templates.md).
- **SF10 Requests & Releases:** Share `/#/request` with families and receiving schools. New requests get a reference in `XXX-XXXXX` format; older `RPD-` references still work. Requesters can open **Check request status** from the sign-in or request page to see the current stage. When email updates are enabled, requesters can opt in on the intake form. Administrators can log walk-in or letter requests, preview the SF10, and advance the request. Before releasing an SF10 or publishing a PDF for an older release, lock the learner’s final grades for the last school year listed on the request. Releasing records the verified recipient’s name and phone number or email address and saves the PDF. Share the reference and download code with the verified recipient so they can get the PDF from **Check request status**. Use **View download details** to reopen the modal. **Reports & Audit** lists the release date, staff member, recipient, and contact. **View PDF** opens the saved release with its download code.
- **My Calendar:** Add color-coded recurring classes on one or more weekdays, events, and optional Task Board deadlines. Select a tile to open its details, outline assignments, and attach a lesson plan. Each date of a recurring class has a separate plan. Select an attachment’s thumbnail or filename to preview, zoom, and print PDFs, PNGs, and JPEGs. Word (`.docx`) files are available to download. Attachments are private and limited to 10 MB. The calendar uses Manila time.
- **Task Board:** Switch between Board and List views, filter by deadline or priority, and drag cards between stages or edit their status.
- **Ask SMART:** Use the bottom-right button when signed in to look up a learner by name or LRN, summarize active-year sections, check upcoming tasks, or get help with forms and grades. Administrators can also check recent SF10 tickets. The chat is read-only, uses only SMART's API, and clears on refresh or sign-out.

### Import an SF1 School Register

Open **Student Masterlist → Upload masterlist**, choose the matching school year and section, and upload the SF1 Excel file (`.xls` or `.xlsx`). Administrators can select **From workbook** to find or create the class named in the file. SMART reads LRN, full name, and birth date from columns `A`, `C`, and `H` under the row 5 headers. It skips roster totals, ignores the SF1 age column, and calculates age from the saved birth date using the current date in Manila.

### Import the ECR Summary of Grades workbook

1. In **Student Masterlist → Upload masterlist** (also available under **School Year & Class Setup → Manage Student Masterlists**), select the school year and upload the full `.xlsx`. If no section exists, an administrator can upload directly: SMART reads the grade from `F27` and the section name from `F28`, then creates the class along with the masterlist. If other sections exist, the administrator can choose **From workbook** in the **Grade level & section** dropdown to find or create the matching class. The school year in `F18`, when filled, must match the selected year. SMART reads only `INPUT DATA` for this upload and maps the learner blocks at `L:N` (male) and `Q:S` (female), preserving the full name, 12-digit LRN, birth date, and sex.
2. When the masterlist workbook contains term grades or monthly attendance, SMART lets you select which to import and whether to preview the section SF9 PDF. SMART links grades to learners in `INPUT DATA` through the name and LRN cells in columns `C` and `F`. Keep those formulas intact. SMART resolves the supported internal references without running Excel formulas or relying on saved formula results.
3. Columns `K:Q` become Filipino, English, Mathematics, Science, Araling Panlipunan, Values Education, and Technology and Livelihood Education. Columns `R:S` are the two MAPEH components; SMART rounds their mean to the nearest whole grade, rounding halves up. The workbook’s final grade, rank, and SF9 display sheet are not imported as grades. Blank grade cells do not erase existing grades.
4. SMART reads days present from columns `F:P` (June–April) in **ATTENDANCE RECORD SUMMARY**, school days from row `117`, and the learner’s LRN through the name link in column `C` back to `INPUT DATA`. Attendance belongs to the school year, not a term. The default calendar has 201 school days; saved monthly school days adjust that total. Blank entries do not overwrite saved attendance or count as absences; use `0` for an actual zero. Monthly counts must be whole numbers from 0 to 31. SMART keeps days present above the school-day total, flags the month for review, and reports zero days absent for that month on SF9. For individual corrections before locking, open **Attendance → Monthly SF2 attendance** in the learner’s grade record. Saved manual entries override the workbook for those months only.

SMART skips grade cells on `MALE` and `FEMALE` headings with no learner links. Skipped ranges are available in the API response but do not appear in the app’s success message. Other rows with grades and missing or mismatched learner links still block the import. The original sample includes grades on the `FEMALE` heading (`K65:S65` in each term), a linked learner in row 88 with no grades, and 40 invalid 13-digit LRNs. Verify grades and LRNs against the source records; SMART never shifts grades to another row or truncates LRNs. The attendance sample also contains days present above the corresponding school-day totals.

For a dry run, use [SMART_ECR_upload_test.xlsx](docs/SMART_ECR_upload_test.xlsx) in a test database. It contains 40 synthetic learners and grades for all three terms. Select school year `2026-2027` and Grade 7 `COURAGE`.

## Host on AWS with Lambda and DynamoDB

The [Terraform setup](infra/aws/README.md) deploys API Gateway, Lambda, private S3 storage, and DynamoDB with Amplify and Cognito configured separately. It covers the full workspace, including DepEd forms, SF10 releases, and planning. Use the data migration and staging checks in that guide before publishing it.

## Host on AWS Amplify with the existing SQL backend

1. Deploy the backend separately from Amplify Hosting. Build the image from the `backend` directory (`docker build -t smart-api backend` from the project root), expose port 8000 behind HTTPS, and use `/api/health` for health checks. Set `DATABASE_URL` to a persistent PostgreSQL database URL, bootstrap the administrator, and set `RAPID_FRONTEND_ORIGINS` to the exact HTTPS Amplify/custom frontend origins, comma-separated. Use a private database with backups and keep credentials in the backend service's secret configuration.
2. Connect Amplify Hosting to a repository with this folder as its application root. The included `amplify.yml` installs the locked frontend dependencies and publishes `frontend/dist`. If this directory is nested in your repository, configure Amplify's monorepo app root accordingly and use the build spec from this directory.
3. In Amplify set `VITE_API_URL` to the API's HTTPS origin (without `/api`), then trigger a build. This is a public build-time setting; do not put credentials in any `VITE_*` setting. Built-in links use hash routing and work without a catch-all rewrite.
4. Configure API ingress limits for internet-facing sign-in, public intake, and request status lookup, and redact learner paths and request bodies from infrastructure logs. Verify sign-in, a protected PDF, public request intake and lookup, and theme switching against the deployed endpoints before importing student data.

This alternate deployment uses the SQL backend; it doesn't use the Lambda Terraform stack.

### Enable SF10 status emails

Set `SMART_SMTP_HOST` and `SMART_SMTP_FROM` in the backend environment, plus `SMART_SMTP_USERNAME` and `SMART_SMTP_PASSWORD` if the relay requires authentication. `SMART_SMTP_PORT` defaults to `587` (STARTTLS); set it to `465` for implicit TLS. Use a sender address authorized by your provider and keep credentials in backend secrets.

SMART sends an email after a registrar saves a status change. The message includes the reference and status, but no learner details. Delivery failures are logged without addresses and do not roll back status changes. If SMTP is not configured, public intake and reference-only lookup still work.

## Checks

From the project directory on Windows PowerShell:

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
cd ..\frontend
npm run build
```

From the project directory on macOS / Linux:

```bash
.venv/bin/pip install -r backend/requirements-dev.txt
cd backend
../.venv/bin/python -m pytest -q
cd ../frontend
npm run build
```
