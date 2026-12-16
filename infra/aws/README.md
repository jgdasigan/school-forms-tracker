# SMART on AWS with Terraform

This stack creates an API Gateway HTTP API, a Python 3.12 Lambda, a private encrypted S3 bucket, and a provisioned DynamoDB table. It does not create Amplify or Cognito.

The Lambda zip contains the SMART backend, but its pilot entry point exposes only `/api/health` and the optional `/api/health/authenticated`. The current app still uses SQLAlchemy and its own staff sessions, and stores file bytes in SQL. Provisioning these AWS resources does not migrate that data or make the school workflows work in Lambda. Keep real records out of this pilot.

## 1. Deploy the pilot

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

The health response should be `{"status":"ok"}`. This checks API Gateway and Lambda, not staff auth or a storage migration. The packager downloads Linux x86-64 wheels even when run on Windows; Docker is not required. Run it again before planning changes to backend code. Keep `terraform.tfstate` and its backups private so you can update or remove the same stack.

## 2. Connect your manually created services

- **Amplify:** Add the site's exact HTTPS origin to `frontend_origins` in `terraform.tfvars`, without a trailing slash. This enables API and S3 CORS for that origin.
- **Cognito:** Use a public app client with authorization code + PKCE and no client secret. In Cognito, open **Applications → App clients → your app client → Login pages → Edit**. Make sure `openid` is allowed and add the Amplify root URL to **Allowed callback URLs** and **Allowed sign-out URLs**, including the trailing slash (for example `https://main.example.amplifyapp.com/`). Keep any existing URLs that other deployments use. The callback URL must not have a hash route such as `/#/overview`.

Set the pool ID and app client ID in the `cognito` object in `terraform.tfvars`. Run `terraform plan '-out=pilot.tfplan'` and apply the reviewed plan if the AWS settings changed.

In the Amplify production environment, set these public build variables, then redeploy the updated frontend:

- `VITE_API_URL`: `terraform output -raw api_base_url`, without `/api`.
- `VITE_COGNITO_ISSUER`: `https://cognito-idp.<pool-region>.amazonaws.com/<pool-id>`. This is the token issuer, not the hosted sign-in domain.
- `VITE_COGNITO_CLIENT_ID`: the public Cognito app client ID.
- `VITE_COGNITO_SCOPE`: omit this for the default `openid`. If Terraform sets a custom `authorization_scope`, set this to that same scope and enable it on the app client.

Do not upload `backend/.env` to Amplify. Open the deployed app, choose **Sign in with Cognito**, and use a Cognito user created for testing. SMART verifies the **access token** against `/api/health/authenticated` and displays **Sign-in verified** when the API accepts it. This does not grant a SMART staff role or open school workflows. To keep the existing local password flow, leave the Cognito variables unset in local development.

## 3. Wire up the school workflows

- Lambda sets `SMART_RECORDS_TABLE` and `SMART_FILES_BUCKET`. The DynamoDB table has string `pk` and `sk` keys with no indexes yet. Define the query and migration design before replacing the SQL repositories.
- The Lambda role can use S3 object keys under `uploads/` and `files/` only. Implement authorized presigned uploads/downloads before exposing routes. Use direct S3 transfers for the app's large lesson attachments and PDFs.
- Keep the API's explicit route list. Add each staff route with the Cognito authorizer and enforce staff roles and section access inside FastAPI. Add the public SF10 routes separately when their storage and authorization checks are ported.

The table starts at **5 RCU / 5 WCU**, with no autoscaling. Check account-wide usage in the chosen region; the free provisioned capacity allowance is shared with other tables and indexes. API throttling and seven-day Lambda log retention help limit usage but are not billing caps. S3, API Gateway, CloudWatch, or other usage can cost money outside your allowances or credits.

## Verify or remove the pilot

`terraform test` checks the configuration with a mocked AWS provider and creates no cloud resources. Build the zip first. To check the Lambda handler locally, install `backend/requirements-lambda.txt` in a Python virtual environment, then run `python -m unittest discover -s ../infra/aws/tests -v` from `backend/`. Run `npm test` from `frontend/` to verify the Cognito code flow against mock endpoints.

If you're finished with the pilot, run `terraform plan -destroy` and review it before `terraform destroy`. S3 will refuse to delete a nonempty bucket; export anything you need before emptying it. Destroying the stack deletes the DynamoDB table and doesn't touch Amplify or Cognito.
