# RAPID — School Forms Tracker

Records Automation and Permanent Instant Database for School Forms. RAPID is a Junior High School workspace for Grades 7–10, with a FastAPI API and a React frontend. The teacher planner keeps recurring classes, dated events, and optional calendar deadlines for personal tasks.

## Run locally

Prerequisites: Python 3.12 and Node.js 22.

From the project directory:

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

Open [http://127.0.0.1:5173](http://127.0.0.1:5173). Use `RAPID_REGISTRAR_EMAIL` and `RAPID_REGISTRAR_PASSWORD` from the gitignored `backend/.env` to sign in. The generator creates a random password and leaves an existing `.env` untouched. The Vite dev server proxies API calls to port 8000, and the API stores data in `backend/rapid.db` by default. These variables create a missing account on startup; editing them does not reset or expire an existing login. Use separate backend secrets for production and remove the bootstrap password from the service environment after initial setup.

## School workflows

- **School Year & Class Setup:** Set the active year, create Grade 7–10 sections, and assign advisers. Upload a class masterlist here to create or update profiles. Create past-year sections before importing or entering historical final grades.
- **Student Masterlist:** Search by learner name or LRN and view profiles, grades, and available school forms. Choose a school year to see the records for that year.
- **Grade Management:** Download the pre-filled Summary of Grades workbook and upload it with SF2 attendance. Keep 12-digit LRNs as text. Grade 7 learners can begin in Term 3. Enter school-day and present-day totals by term or by month; RAPID computes days absent. Imports reject invalid rows without partially applying the workbook. Open a learner’s record to make small grade or attendance corrections.
- **Promotion & Sectioning:** Review and lock each learner, then assign the next school year's section. Retained learners stay in the same grade; promoted Grades 7–9 move up, and eligible Grade 10 learners are marked completed. The provisional default uses the mean of the three terms per subject, the mean of the subject finals, and a passing floor of 75 per subject; it is **not** a DepEd conversion, rounding, or remediation policy. Supply confirmed final grades or promotion decisions for the school's policy, including for Term 3 onboarding.
- **DepEd Forms:** In **Official form templates**, upload the school’s blank SF9 and SF10-JHS PDFs and field mappings. RAPID fills the provided pages and can download one learner's form or merge a section into one PDF. No unofficial forms are generated. See [form template setup](docs/form-templates.md).
- **SF10 Requests & Releases:** Share `/#/request` with families and receiving schools. The public form returns a ticket reference only. Staff can log a walk-in or letter, download the locked SF10 record by LRN, and record the recipient. **Reports & Audit** displays the date, staff member, and recipient recorded when SF10 was released.
- **My Calendar:** Add color-coded recurring classes on one or more weekdays, events, and optional Task Board deadlines. Select a tile to open its details, outline assignments, and attach a lesson plan. Each date of a recurring class has a separate plan. Select an attachment’s thumbnail or filename to preview, zoom, and print PDFs, PNGs, and JPEGs. Word (`.docx`) files are available to download. Attachments are private and limited to 10 MB. The calendar uses Manila time.
- **Task Board:** Switch between Board and List views, filter by deadline or priority, and drag cards between stages or edit their status.

## Host on AWS Amplify

1. Deploy the backend separately from Amplify Hosting. Build the image from the `backend` directory (`docker build -t rapid-api backend` from the project root), expose port 8000 behind HTTPS, and use `/api/health` for health checks. Set `DATABASE_URL` to a persistent PostgreSQL database URL, bootstrap the registrar, and set `RAPID_FRONTEND_ORIGINS` to the exact HTTPS Amplify/custom frontend origins, comma-separated. Use a private database with backups and keep credentials in the backend service's secret configuration.
2. Connect Amplify Hosting to a repository with this folder as its application root. The included `amplify.yml` installs the locked frontend dependencies and publishes `frontend/dist`. If this directory is nested in your repository, configure Amplify's monorepo app root accordingly and use the build spec from this directory.
3. In Amplify set `VITE_API_URL` to the API's HTTPS origin (without `/api`), then trigger a build. This is a public build-time setting; do not put credentials in any `VITE_*` setting. Built-in links use hash routing and work without a catch-all rewrite.
4. Configure API ingress limits for internet-facing sign-in and public intake, and redact learner paths and request bodies from infrastructure logs. Verify sign-in, a protected PDF, public request intake, and theme switching against the deployed endpoints before importing student data.

This repository contains the app and build configuration; it does not provision AWS resources.

## Checks

```bash
.venv/bin/pip install -r backend/requirements-dev.txt
cd backend
../.venv/bin/python -m pytest -q
cd ../frontend
npm run build
```
