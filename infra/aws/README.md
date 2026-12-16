# SMART on AWS with Terraform

This stack creates an API Gateway HTTP API, a Python 3.12 Lambda, a private encrypted S3 bucket, and a provisioned DynamoDB table. It does not create Amplify or Cognito.

The AWS deployment opens the SMART dashboard after Cognito sign-in and stores school years in DynamoDB. Registrars can create and activate school years; advisers can view them. The other workflows still run against the local SQL backend and aren't exposed by Lambda. Terraform does not copy local data to AWS.

## 1. Deploy the infrastructure

Install Terraform 1.7+, Python with pip, and AWS CLI v2. In **Billing and Cost Management → Free Tier**, check your active offers and credits. Set a zero-spend alert in **Budgets** if you haven't already.

If your account uses the new AWS project experience, check **AWS Settings → Project → Additional Info → Region** and use that region in `terraform.tfvars`. An organization's service control policy can explicitly deny requests in other regions, even for an administrator.

Sign in to the AWS account where you want the stack and set `$env:AWS_PROFILE = "my-profile"` in the PowerShell terminal that will run Terraform:

- If you use AWS IAM Identity Center, run `aws sso login --profile my-profile`.
- If you use `aws login` with console credentials, pass the same region as `aws_region` in `terraform.tfvars`, for example `aws login --profile my-profile --region ap-southeast-2`. AWS only accepts a token refresh in the region where the token was issued. If Terraform reports a `CreateOAuth2Token` error, sign in again in the deployment region before changing IAM permissions.

From the repository root in PowerShell:

```powershell
cd infra/aws
aws sts get-caller-identity
Copy-Item terraform.tfvars.example terraform.tfvars
```

In `terraform.tfvars`, set `aws_region` to your allowed region and adjust the `name` prefix if needed. Leave `frontend_origins` empty and `cognito` commented out for the first deployment. Then run:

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

## 2. Connect your manually created services

- **Amplify:** Add the site's exact HTTPS origin to `frontend_origins` in `terraform.tfvars`, without a trailing slash. This enables API and S3 CORS for that origin.
- **Cognito:** Use a public app client with no client secret and enable `ALLOW_USER_SRP_AUTH` and `ALLOW_REFRESH_TOKEN_AUTH`. Use a pool that allows email sign-in, and keep self-registration disabled. No hosted login domain, callback URL, or sign-out URL is needed.
- **Staff roles:** In the pool's **Groups** page, use `admin` for SMART administrators (registrars) and `adviser` for advisers. In **Users → Create user**, enter the staff member's email and first and last names and send their temporary password by email. Add each user to the appropriate group. Users in neither group cannot open the workspace. Changes to group membership are reflected when Cognito issues a new access token; sign out and back in to apply them immediately.

Set the pool ID and app client ID in the `cognito` object in `terraform.tfvars`. Leave `authorization_scope` unset for this flow: Cognito issues `aws.cognito.signin.user.admin` on access tokens from direct sign-in. Despite its name, this scope does not grant a SMART or AWS administrator role. Rebuild the Lambda zip, then plan and apply Terraform to publish the protected `/api/auth/me` and `/api/years` routes before deploying the frontend.

In the Amplify production environment, set these public build variables, then redeploy the updated frontend:

- `VITE_API_URL`: `terraform output -raw api_base_url`, without `/api`.
- `VITE_COGNITO_USER_POOL_ID`: the Cognito user pool ID. An existing `VITE_COGNITO_ISSUER` setting still works as a fallback.
- `VITE_COGNITO_CLIENT_ID`: the public Cognito app client ID.

Do not upload `backend/.env` to Amplify. On the SMART page, enter the Cognito user's email and temporary password. SMART prompts for a new password if Cognito requires one, then opens the workspace with the user's staff role. Use **School Data Management** to verify that a registrar can create and activate a school year and an adviser can view it. To use the existing local SQL-backed sign-in, leave the Cognito variables unset in local development.

If sign-in doesn't open the dashboard, check the deployed API first. Visiting `/api/auth/me` without credentials should return `401`; a `404` means the workspace route hasn't been deployed. A `403` after sign-in usually means the user needs a SMART group assignment.

## 3. Remaining school workflows

- Lambda sets `SMART_RECORDS_TABLE` and `SMART_FILES_BUCKET`. The DynamoDB table has string `pk` and `sk` keys with no indexes yet. School years use the `SCHOOL_YEARS` partition, with year items and a single `ACTIVE` item so only one year is active. Sections, student records, grades, forms, SF10 requests, and planner data still need to be migrated.
- The Lambda role can use S3 object keys under `uploads/` and `files/` only. Implement authorized presigned uploads/downloads before exposing routes. Use direct S3 transfers for the app's large lesson attachments and PDFs.
- Keep the API's explicit route list. Add each staff route with the Cognito authorizer and enforce staff roles and section access inside FastAPI. Add the public SF10 routes separately when their storage and authorization checks are ported.

The table starts at **5 RCU / 5 WCU**, with no autoscaling. Check account-wide usage in the chosen region; the free provisioned capacity allowance is shared with other tables and indexes. API throttling and seven-day Lambda log retention help limit usage but are not billing caps. S3, API Gateway, CloudWatch, or other usage can cost money outside your allowances or credits.

## Verify or remove the stack

`terraform test` checks the configuration with a mocked AWS provider and creates no cloud resources. Build the zip first. To check the Lambda handler locally, install `backend/requirements-lambda.txt` in a Python virtual environment, then run `python -m unittest discover -s ../infra/aws/tests -v` from `backend/`. Run `npm test` from `frontend/` to verify Cognito sign-in and the first-login password change against mock endpoints.

To remove the stack, run `terraform plan -destroy` and review it before `terraform destroy`. S3 will refuse to delete a nonempty bucket; export anything you need before emptying it. Destroying the stack deletes the DynamoDB table and doesn't touch Amplify or Cognito.
