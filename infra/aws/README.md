# SMART on AWS with Terraform

This stack creates an API Gateway HTTP API, a Python 3.12 Lambda, a private encrypted S3 bucket, and a provisioned DynamoDB table. It does not create Amplify or Cognito.

The AWS workspace uses the same SMART screens as local development, with Cognito staff sign-in, DynamoDB records, and private S3 transfers. Terraform does not copy local data to AWS.

## 1. Deploy the infrastructure

Install Terraform 1.7+, Python with pip, and AWS CLI v2. In **Billing and Cost Management → Free Tier**, check your active offers and credits. Set a zero-spend alert in **Budgets** if you haven't already.

SMART defaults to `ap-southeast-2` (Sydney). If your account uses the AWS project experience, confirm the approved region under **AWS Settings → Project → Additional Info → Region**. Use the same region in `terraform.tfvars`, regional deployment policy ARNs, and any `aws:RequestedRegion` condition on that policy. An organization's service control policy can explicitly deny requests in other regions, even for an administrator.

Sign in to the AWS account where you want the stack and set `$env:AWS_PROFILE = "my-profile"` in the PowerShell terminal that will run Terraform:

- If you use AWS IAM Identity Center, run `aws sso login --profile my-profile`.
- If you use `aws login` with console credentials, pass the same region as `aws_region` in `terraform.tfvars`, for example `aws login --profile my-profile --region ap-southeast-2`. AWS only accepts a token refresh in the region where the token was issued. If Terraform reports a `CreateOAuth2Token` error, sign in again in the deployment region before changing IAM permissions.

From the repository root in PowerShell:

```powershell
cd infra/aws
aws sts get-caller-identity
Copy-Item terraform.tfvars.example terraform.tfvars
```

In `terraform.tfvars`, confirm `aws_region` and adjust the `name` prefix if needed. An existing `terraform.tfvars` overrides the default in `variables.tf`. Leave `frontend_origins` empty and `cognito` commented out for the first health-check deployment. Then run:

```powershell
python package_lambda.py
terraform init
terraform validate
terraform plan '-out=pilot.tfplan'
```

Keep the `-out` argument quoted in Windows PowerShell. Once the plan succeeds, review it before applying:

```powershell
terraform apply pilot.tfplan
Invoke-RestMethod (terraform output -raw api_health_url)
```

The health response should be `{"status":"ok"}`. This checks API Gateway and Lambda, not staff sign-in. The packager downloads Linux x86-64 wheels even when run on Windows; Docker is not required. Run it again before planning changes to backend code. Keep `terraform.tfstate` and its backups private so you can update or remove the same stack.

If `UpdateFunctionCode` reports `Signature expired`, check that your system clock is synchronized. If the upload itself took several minutes, rebuild with the current packager, which includes only the AWS workspace dependencies, then generate a fresh Terraform plan.

## 2. Connect your manually created services

- **Amplify:** Add the site's exact HTTPS origin to `frontend_origins` in `terraform.tfvars`, without a trailing slash. This enables API and S3 CORS for that origin.
- **Cognito:** Use a public app client with no client secret and enable `ALLOW_USER_SRP_AUTH` and `ALLOW_REFRESH_TOKEN_AUTH`. Allow email sign-in with a password, and keep passwordless sign-in and self-registration disabled so Cognito generates temporary passwords. No hosted login domain, callback URL, or sign-out URL is needed.
- **Staff roles:** Create the `admin` and `adviser` groups. Bootstrap the first SMART administrator (registrar) in **Users → Create user** and add them to `admin`. Users in neither group cannot open the workspace. Changes to group membership take effect when Cognito issues a new access token; sign out and back in to apply them immediately.
- **Invitation email:** Configure email delivery in the pool and make sure any custom invitation template includes both `{username}` and `{####}`. Add the Amplify sign-in URL to the template so recipients know where to use the temporary password. Cognito generates the password and controls its expiry. After bootstrapping, admins invite staff from **School Data Management** and can resend pending invitations in **Grade Level Advisers**, which generates a fresh temporary password and restarts its validity period. SMART shows invited users as pending until they complete the first-login password change; existing confirmed accounts show as active.
- **Account deletion:** In **Grade Level Advisers**, an administrator can delete another staff account. SMART revokes access and clears section assignments before deleting the Cognito identity, so an existing API access token cannot be reused. Student records and audit history are retained. If the Cognito step fails, retry from the directory; the account remains blocked in SMART.

For a single-region deployment, create Amplify and Cognito in the same AWS region as the Terraform stack. Set the pool ID and app client ID in the `cognito` object in `terraform.tfvars`. Leave `authorization_scope` unset for this flow: Cognito issues `aws.cognito.signin.user.admin` on access tokens from direct sign-in. Despite its name, this scope does not grant a SMART or AWS administrator role.

In the Amplify production environment, set these public build variables. Redeploy the frontend after the backend cutover checks pass:

- `VITE_API_URL`: `terraform output -raw api_base_url`, without `/api`.
- `VITE_COGNITO_USER_POOL_ID`: the Cognito user pool ID. An existing `VITE_COGNITO_ISSUER` setting still works as a fallback.
- `VITE_COGNITO_CLIENT_ID`: the public Cognito app client ID.

Do not upload `backend/.env` to Amplify. On the SMART page, enter the Cognito user's email and temporary password. SMART prompts for a new password if Cognito requires one, then opens the workspace with the user's staff role. In staging, invite an adviser with an assigned section, verify receipt and resend, then complete a first sign-in and check that the directory shows the account as active. To use the existing local SQL-backed sign-in, leave the Cognito variables unset in local development. Local staff creation generates a password for testing and does not send email.

If sign-in doesn't open the dashboard, check the deployed API first. Visiting `/api/auth/me` without credentials should return `401`; a `404` means the workspace route hasn't been deployed. A `403` after sign-in usually means the user needs a SMART group assignment.

If **Create an Adviser Account** shows **Not found**, verify that Amplify's `VITE_API_URL` points to the intended API Gateway stack. In PowerShell, run `curl.exe -i -X POST "<api-base-url>/api/staff/invitations"` without an authorization header. Expect `401`; this checks route registration without creating an account. If it returns `404`, rebuild the Lambda package with `python package_lambda.py` and plan/apply the current Terraform configuration from the deployed stack's state. An Amplify frontend redeploy alone does not publish this route. Then verify the signed-in flow with a staging adviser who can receive the invitation email.

## 3. Storage configuration

- Lambda sets `SMART_RECORDS_TABLE` and `SMART_FILES_BUCKET`. The DynamoDB table has string `pk` and `sk` keys. School years use the `SCHOOL_YEARS` partition and a single `ACTIVE` item, so only one year is active at a time.
- The Lambda role can use S3 object keys under `uploads/`, `downloads/`, and `files/` only. Direct S3 uploads require a short-lived staff-owned upload ID. S3 lifecycle expires temporary uploads and on-demand renderings after one day; it does not delete saved attachments or released PDFs.

SF10 status emails are deferred. The public request, status, and PDF workflows do not require an email service.

The table starts at **5 RCU / 5 WCU**, with no autoscaling. Check account-wide usage in the chosen region; the free provisioned capacity allowance is shared with other tables and indexes. API throttling and seven-day Lambda log retention help limit usage but are not billing caps. S3, API Gateway, CloudWatch, or other usage can cost money outside your allowances or credits.

Whole-class workbook imports write many grades and attendance entries at once. If DynamoDB shows throttling during imports, set `dynamodb_billing_mode = "PAY_PER_REQUEST"` in `terraform.tfvars` to use on-demand capacity. On-demand DynamoDB charges per request and does not use the free provisioned capacity allowance.

ECR grade and attendance imports bundle worksheet entries by learner to reduce DynamoDB writes. A 40-learner combined import is covered by a test that verifies 41 transaction actions (one bundle per learner plus the revision). Existing individual records remain readable without a migration. After a bundled import has been saved, use a backend that supports bundled records if you need to roll back a release; earlier packages only read individual records.

### Roster lookup rollout

Deploy the updated Lambda, then backfill existing roster rows. New enrollments, learner name changes, and enrollment status changes update the DynamoDB roster summary in the same commit as the source record. A backfilled roster page reads summaries directly instead of loading each enrollment and profile. Older rows still work and use the original reads until backfilled.

Run from the repository root with `backend/requirements-lambda.txt` installed and your AWS profile selected:

```powershell
python infra/aws/backfill_rosters.py --region '<stack-region>' --table '<records_table_name>'
```

The command reports counts without writing. Add `--section <id>` to verify one section first, and add `--apply` to populate missing summaries. Rerun after interruption or after a SQLite migration. If another academic write conflicts, completed sections stay committed; rerun to finish. Use the summary-aware Lambda for subsequent academic writes so stored summaries stay current.

Authenticated workspace routes default to **20 requests/sec, burst 40 per route**, configurable via `staff_route_throttle`. Public routes retain **2 requests/sec, burst 5**. After deployment, check the browser's roster request count and median/p95 latency, API Gateway `4xx` and `IntegrationLatency`, Lambda `Duration` and cold-start `Init Duration` in logs, and DynamoDB `ReadThrottleEvents` / `WriteThrottleEvents`. A higher API Gateway limit does not increase DynamoDB capacity.

### Staff directory and pre-deployment checks

The first directory read populates a DynamoDB snapshot from the Cognito staff groups. Normal reads reuse it for two minutes; a refresh in progress or a temporary Cognito failure can serve a snapshot up to 15 minutes old. SMART account changes invalidate the snapshot, and resend, delete, and adviser assignment verify the account directly in Cognito.

On staging, compare cold and warm timings for a 40-learner roster, a combined ECR import, and an SF9/SF10 class download. Confirm advisers see only their assigned records and that released requests leave the active queue and appear in the audit. Audit date filters use Philippine time and read the matching DynamoDB date range; free-text search within that range still examines matching-date entries.

## Migrate an existing SQLite database

Skip this step if you have no local records to carry over. Back up `backend/rapid.db` using a SQLite backup tool or stop local writes before taking the copy. Create the corresponding Cognito users for non-deleted accounts first, using their original email addresses and equivalent staff groups.

Run from the repository root with `backend/requirements-aws-dev.txt` installed and your AWS profile selected:

```powershell
python infra/aws/migrate_records.py --source 'C:\backups\smart.db' --pool '<existing-user-pool-id>'
```

The default run reads the backup and Cognito directory and prints counts, without writing records or files. Rehearse on a staging table and bucket. To copy into the existing production stack, keep both data-entry environments idle and append `--apply --table '<records_table_name>' --bucket '<files_bucket_name>'` with the values from `terraform output` in `infra/aws/`. The command does not overwrite differing target items or files. Rerun the same backup to resume an interrupted copy; do not make concurrent writes while the copy runs. Staff passwords, login sessions, and email subscriptions stay in the local database.

## Full production cutover

To measure API route coverage, install `backend/requirements-aws-dev.txt` into a test environment and run this from the repository root:

```powershell
python infra/aws/check_production_parity.py
```

The check exits with a nonzero status while a route is missing. Before applying the production plan, run `python infra/aws/check_production_parity.py --plan infra/aws/production.tfplan` against the plan you intend to deploy. This also checks the API Gateway routes, access-token scopes, and public routes. If the local API changes, regenerate the explicit Gateway routes with `python infra/aws/check_production_parity.py --write-route-manifest` and review `gateway_routes.json`. Cognito replaces SQL sessions and the legacy manual-password staff endpoint in AWS. Matching route names alone doesn't prove feature parity.

Before switching production to the complete migration, verify both an administrator and an adviser can use the same permitted features as in the local app. Cover staff and section assignment, learner records and promotions, bulk imports and grade locking, DepEd templates and PDF output, public SF10 intake/status/download, registrar releases and audit, and planner/calendar/task actions including 10 MiB attachments. Use synthetic data for this verification and test that users cannot access another adviser's unassigned records or planner attachments. Time representative large imports on provisioned DynamoDB in staging; mocked tests do not model throughput or Lambda and API Gateway timeouts.

## Verify or remove the stack

`terraform test` checks the configuration with a mocked AWS provider and creates no cloud resources. Build the zip first. To check the Lambda handler locally, install `backend/requirements-lambda.txt` in a Python virtual environment, then run `python -m unittest discover -s ../infra/aws/tests -v` from `backend/`. Run `npm test` from `frontend/` to verify Cognito sign-in and the first-login password change against mock endpoints.

With `backend/requirements-aws-dev.txt` installed, run `python -m pytest -q` from `backend/` to include the mocked DynamoDB planner tests and the local SQL regression suite.

To remove the stack, run `terraform plan -destroy` and review it before `terraform destroy`. S3 will refuse to delete a nonempty bucket; export anything you need before emptying it. Destroying the stack deletes the DynamoDB table and doesn't touch Amplify or Cognito.
