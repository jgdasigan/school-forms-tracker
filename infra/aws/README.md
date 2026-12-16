# SMART on AWS with Terraform

This stack creates an API Gateway HTTP API, a Python 3.12 Lambda, a private encrypted S3 bucket, and a provisioned DynamoDB table. It does not create Amplify or Cognito.

The Lambda zip contains the SMART backend, but its pilot entry point exposes only `/api/health` and the optional `/api/health/authenticated`. The current app still uses SQLAlchemy and its own staff sessions, and stores file bytes in SQL. Provisioning these AWS resources does not migrate that data or make the school workflows work in Lambda. Keep real records out of this pilot.

## 1. Deploy the pilot

Install Terraform 1.7+, Python with pip, and AWS CLI v2. Sign in to the AWS account where you want the stack (for an SSO profile, use `aws sso login --profile my-profile` and set `$env:AWS_PROFILE = "my-profile"`). In **Billing and Cost Management → Free Tier**, check your active offers and credits. Set a zero-spend alert in **Budgets** if you haven't already.

From the repository root in PowerShell:

```powershell
cd infra/aws
aws sts get-caller-identity
Copy-Item terraform.tfvars.example terraform.tfvars
```

In `terraform.tfvars`, change the region or `name` prefix if needed. Leave `frontend_origins` empty and `cognito` commented out for the first deployment. Then run:

```powershell
python package_lambda.py
terraform init
terraform validate
terraform plan -out=pilot.tfplan
terraform apply pilot.tfplan
Invoke-RestMethod (terraform output -raw api_health_url)
```

The health response should be `{"status":"ok"}`. This checks API Gateway and Lambda, not staff auth or a storage migration. The packager downloads Linux x86-64 wheels even when run on Windows; Docker is not required. Run it again before planning changes to backend code. Keep `terraform.tfstate` and its backups private so you can update or remove the same stack.

## 2. Connect your manually created services

- **Amplify:** Use `terraform output -raw api_base_url` for `VITE_API_URL` (no `/api` suffix). Add the site's exact HTTPS origin to `frontend_origins` in `terraform.tfvars`, e.g. `["https://main.example.amplifyapp.com"]`. This enables API and S3 CORS for that origin. Hosting the current frontend still won't make its sign-in or record screens work against the health-only API.
- **Cognito:** Use a public app client with authorization code + PKCE and no client secret. In the pool, create a resource server with identifier `smart-api` and scope `staff`, then allow `smart-api/staff` on the app client. Set the `cognito` object in `terraform.tfvars` using the pool ID, app client ID, and scope. No credentials or secrets belong in Terraform vars or Amplify's `VITE_*` settings.

Run `terraform plan -out=pilot.tfplan` and `terraform apply pilot.tfplan` again. `terraform output -raw authenticated_health_url` now returns the protected URL. In your OAuth client, request `smart-api/staff` and send the resulting **access token** as `Authorization: Bearer …` to that URL. A request without a token should return `401`; a valid scoped access token should get `200`. The check verifies sign-in wiring, not a SMART registrar or adviser role.

## 3. Wire up the school workflows

- Lambda sets `SMART_RECORDS_TABLE` and `SMART_FILES_BUCKET`. The DynamoDB table has string `pk` and `sk` keys with no indexes yet. Define the query and migration design before replacing the SQL repositories.
- The Lambda role can use S3 object keys under `uploads/` and `files/` only. Implement authorized presigned uploads/downloads before exposing routes. Use direct S3 transfers for the app's large lesson attachments and PDFs.
- Keep the API's explicit route list. Add each staff route with the Cognito authorizer and enforce staff roles and section access inside FastAPI. Add the public SF10 routes separately when their storage and authorization checks are ported.

The table starts at **5 RCU / 5 WCU**, with no autoscaling. Check account-wide usage in the chosen region; the free provisioned capacity allowance is shared with other tables and indexes. API throttling and seven-day Lambda log retention help limit usage but are not billing caps. S3, API Gateway, CloudWatch, or other usage can cost money outside your allowances or credits.

## Verify or remove the pilot

`terraform test` runs the two configuration checks with a mocked AWS provider and creates no cloud resources. Build the zip first. To check the Lambda handler locally, install `backend/requirements-lambda.txt` in a Python virtual environment, then run `python -m unittest discover -s ../infra/aws/tests -v` from `backend/`.

If you're finished with the pilot, run `terraform plan -destroy` and review it before `terraform destroy`. S3 will refuse to delete a nonempty bucket; export anything you need before emptying it. Destroying the stack deletes the DynamoDB table and doesn't touch Amplify or Cognito.
