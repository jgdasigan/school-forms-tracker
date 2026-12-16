mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      dns_suffix = "amazonaws.com"
    }
  }
}

run "pilot_without_cognito" {
  command = plan

  variables {
    cognito          = null
    frontend_origins = []
  }

  assert {
    condition = (
      length(aws_apigatewayv2_route.health) == 1 &&
      aws_apigatewayv2_route.health["/api/health"].authorization_type == "NONE" &&
      length(aws_apigatewayv2_route.workspace) == 0
    )
    error_message = "The only route before Cognito setup must be public health."
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.files.block_public_policy && aws_s3_bucket_public_access_block.files.restrict_public_buckets && aws_s3_bucket_public_access_block.files.block_public_acls && aws_s3_bucket_public_access_block.files.ignore_public_acls
    error_message = "All S3 Block Public Access settings must stay enabled."
  }

  assert {
    condition = (
      aws_dynamodb_table.records.billing_mode == "PROVISIONED" &&
      aws_dynamodb_table.records.read_capacity == var.dynamodb_read_capacity &&
      aws_dynamodb_table.records.write_capacity == var.dynamodb_write_capacity
    )
    error_message = "The table must use the configured provisioned capacity."
  }

  assert {
    condition     = length(aws_s3_bucket_cors_configuration.files) == 0
    error_message = "No browser origin should be allowed before Amplify is configured."
  }
}

run "pilot_with_existing_cognito_and_no_custom_scope" {
  command = plan

  variables {
    cognito = {
      user_pool_id  = "ap-southeast-2_Example"
      app_client_id = "exampleclient"
    }
  }

  assert {
    condition = (
      aws_apigatewayv2_route.health["/api/health/authenticated"].authorization_type == "JWT" &&
      toset(aws_apigatewayv2_route.health["/api/health/authenticated"].authorization_scopes) == toset(["aws.cognito.signin.user.admin"])
    )
    error_message = "The authenticated health route must require the scope issued by Cognito direct sign-in."
  }

  assert {
    condition = (
      toset(keys(aws_apigatewayv2_route.workspace)) == toset([
        "GET /api/auth/me", "GET /api/years", "POST /api/years", "POST /api/years/{year_id}/activate",
      ]) &&
      alltrue([
        for route in aws_apigatewayv2_route.workspace :
        route.authorization_type == "JWT" &&
        toset(route.authorization_scopes) == toset(["aws.cognito.signin.user.admin"])
      ])
    )
    error_message = "Only implemented workspace routes should be public-facing, and all must require a Cognito access token."
  }
}

run "pilot_with_manual_cognito_and_amplify" {
  command = plan

  variables {
    frontend_origins = ["https://main.example.amplifyapp.com"]
    cognito = {
      user_pool_id        = "ap-southeast-1_Example"
      app_client_id       = "exampleclient"
      authorization_scope = "smart-api/staff"
    }
  }

  assert {
    condition = (
      length(aws_apigatewayv2_route.health) == 2 &&
      aws_apigatewayv2_route.health["/api/health/authenticated"].authorization_type == "JWT" &&
      contains(aws_apigatewayv2_route.health["/api/health/authenticated"].authorization_scopes, "smart-api/staff")
    )
    error_message = "The authenticated health route must require the configured access token scope."
  }

  assert {
    condition = (
      toset(one(aws_apigatewayv2_api.api.cors_configuration).allow_origins) == var.frontend_origins &&
      toset(one(aws_apigatewayv2_api.api.cors_configuration).allow_methods) == toset(["GET", "POST"]) &&
      contains(one(aws_apigatewayv2_api.api.cors_configuration).allow_headers, "Content-Type") &&
      toset(one(aws_s3_bucket_cors_configuration.files[0].cors_rule).allowed_origins) == var.frontend_origins
    )
    error_message = "The API and bucket CORS allowlists must match the Amplify origin."
  }
}
