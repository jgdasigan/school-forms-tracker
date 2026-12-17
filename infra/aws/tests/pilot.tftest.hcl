mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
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
      aws_dynamodb_table.records.write_capacity == var.dynamodb_write_capacity &&
      one(aws_dynamodb_table.records.ttl).attribute_name == "upload_expires_at"
    )
    error_message = "The table must use the configured provisioned capacity."
  }

  assert {
    condition     = length(aws_s3_bucket_cors_configuration.files) == 0
    error_message = "No browser origin should be allowed before Amplify is configured."
  }
}

run "workspace_with_existing_cognito_and_no_custom_scope" {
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
      toset([
        for key, route in aws_apigatewayv2_route.workspace : key if route.authorization_type == "NONE"
        ]) == toset([
        "GET /api/public/requests/options",
        "POST /api/public/requests",
        "POST /api/public/requests/lrn-check",
        "POST /api/public/requests/pdf",
        "POST /api/public/requests/status",
      ]) &&
      alltrue([
        for route in aws_apigatewayv2_route.workspace :
        route.authorization_type == "JWT" &&
        toset(route.authorization_scopes) == toset(["aws.cognito.signin.user.admin"])
        if route.authorization_type != "NONE"
      ])
    )
    error_message = "Only public transcript intake routes may omit the Cognito access-token scope."
  }

  assert {
    condition = (
      aws_apigatewayv2_route.workspace["GET /api/staff"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.workspace["GET /api/staff/directory"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.workspace["POST /api/staff/invitations"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.workspace["POST /api/staff/invitations/{id1}/resend"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.workspace["DELETE /api/staff/{id1}"].authorization_type == "JWT" &&
      aws_apigatewayv2_route.workspace["POST /api/transfers"].authorization_type == "JWT" &&
      !contains(keys(aws_apigatewayv2_route.workspace), "POST /api/staff") &&
      length(aws_lambda_permission.workspace) == 1
    )
    error_message = "Staff invitations, directory, and uploads must require Cognito; local password-based account creation must not be exposed."
  }
}

run "workspace_can_use_on_demand_records_capacity" {
  command = plan

  variables {
    dynamodb_billing_mode = "PAY_PER_REQUEST"
  }

  assert {
    condition     = aws_dynamodb_table.records.billing_mode == "PAY_PER_REQUEST"
    error_message = "Bursty import workloads must be able to use DynamoDB on-demand capacity."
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
      toset(one(aws_apigatewayv2_api.api.cors_configuration).allow_methods) == toset(["GET", "POST", "PUT", "PATCH", "DELETE"]) &&
      contains(one(aws_apigatewayv2_api.api.cors_configuration).allow_headers, "Content-Type") &&
      contains(one(aws_apigatewayv2_api.api.cors_configuration).expose_headers, "Retry-After") &&
      toset(one(aws_s3_bucket_cors_configuration.files[0].cors_rule).allowed_origins) == var.frontend_origins
    )
    error_message = "The API and bucket CORS allowlists must match the Amplify origin."
  }

  assert {
    condition = (
      one(aws_apigatewayv2_stage.default.default_route_settings).throttling_rate_limit == 2 &&
      one(aws_apigatewayv2_stage.default.default_route_settings).throttling_burst_limit == 5 &&
      toset([for settings in aws_apigatewayv2_stage.default.route_settings : settings.route_key]) ==
      toset([for key, route in aws_apigatewayv2_route.workspace : key if route.authorization_type == "JWT"]) &&
      alltrue([
        for settings in aws_apigatewayv2_stage.default.route_settings :
        settings.throttling_rate_limit == 20 && settings.throttling_burst_limit == 40
      ])
    )
    error_message = "Only Cognito-protected workspace routes should receive higher request and burst limits."
  }
}
