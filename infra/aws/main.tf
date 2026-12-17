terraform {
  required_version = ">= 1.7.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = { Project = var.name }
  }
}

data "aws_partition" "current" {}
data "aws_caller_identity" "current" {}

locals {
  lambda_zip = "${path.module}/.build/smart-api.zip"
  health_routes = merge(
    { "/api/health" = false },
    var.cognito == null ? {} : { "/api/health/authenticated" = true },
  )
  workspace_routes = {
    for route, authorization in jsondecode(file("${path.module}/gateway_routes.json")) :
    route => authorization if var.cognito != null && !contains(keys(local.health_routes), split(" ", route)[1])
  }
}

resource "aws_s3_bucket" "files" {
  bucket_prefix = "${var.name}-files-"
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "files" {
  bucket = aws_s3_bucket.files.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "files" {
  bucket = aws_s3_bucket.files.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.files.arn, "${aws_s3_bucket.files.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}

resource "aws_s3_bucket_cors_configuration" "files" {
  count  = length(var.frontend_origins) == 0 ? 0 : 1
  bucket = aws_s3_bucket.files.id

  cors_rule {
    allowed_origins = sort(tolist(var.frontend_origins))
    allowed_methods = ["GET", "HEAD", "POST"]
    allowed_headers = ["Content-Type"]
    max_age_seconds = 300
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket = aws_s3_bucket.files.id

  dynamic "rule" {
    for_each = toset(["downloads", "uploads"])
    content {
      id     = "expire-temporary-${rule.value}"
      status = "Enabled"
      filter {
        prefix = "${rule.value}/"
      }
      expiration {
        days = 1
      }
    }
  }
}

resource "aws_dynamodb_table" "records" {
  name           = "${var.name}-records"
  billing_mode   = var.dynamodb_billing_mode
  table_class    = "STANDARD"
  read_capacity  = var.dynamodb_billing_mode == "PROVISIONED" ? var.dynamodb_read_capacity : null
  write_capacity = var.dynamodb_billing_mode == "PROVISIONED" ? var.dynamodb_write_capacity : null
  hash_key       = "pk"
  range_key      = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  ttl {
    attribute_name = "upload_expires_at"
    enabled        = true
  }
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${var.name}-api"
  retention_in_days = 7
}

resource "aws_iam_role" "api" {
  name = "${var.name}-api"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "runtime" {
  name = "smart-runtime"
  role = aws_iam_role.api.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.api.arn}:*"
      },
      {
        Effect = "Allow"
        Action = [
          "dynamodb:BatchGetItem", "dynamodb:BatchWriteItem", "dynamodb:ConditionCheckItem",
          "dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query",
          "dynamodb:UpdateItem",
        ]
        Resource = aws_dynamodb_table.records.arn
      },
      {
        Effect   = "Allow"
        Action   = ["s3:DeleteObject", "s3:GetObject", "s3:PutObject"]
        Resource = [for prefix in ["downloads", "files", "uploads"] : "${aws_s3_bucket.files.arn}/${prefix}/*"]
      },
      ], var.cognito == null ? [] : [{
        Effect = "Allow"
        Action = [
          "cognito-idp:ListUsersInGroup",
          "cognito-idp:AdminGetUser",
          "cognito-idp:AdminListGroupsForUser",
          "cognito-idp:AdminCreateUser",
          "cognito-idp:AdminAddUserToGroup",
          "cognito-idp:AdminDeleteUser",
        ]
        Resource = "arn:${data.aws_partition.current.partition}:cognito-idp:${split("_", var.cognito.user_pool_id)[0]}:${data.aws_caller_identity.current.account_id}:userpool/${var.cognito.user_pool_id}"
    }])
  })
}

resource "aws_lambda_function" "api" {
  function_name    = "${var.name}-api"
  role             = aws_iam_role.api.arn
  runtime          = "python3.12"
  handler          = "lambda_handler.handler"
  architectures    = ["x86_64"]
  filename         = local.lambda_zip
  source_code_hash = fileexists(local.lambda_zip) ? filebase64sha256(local.lambda_zip) : null
  memory_size      = 512
  # Leave room for workbook parsing and DynamoDB retries within the HTTP API timeout.
  timeout = 28

  environment {
    variables = merge(
      {
        SMART_FILES_BUCKET     = aws_s3_bucket.files.bucket
        SMART_RECORDS_TABLE    = aws_dynamodb_table.records.name
        RAPID_FRONTEND_ORIGINS = join(",", sort(tolist(var.frontend_origins)))
      },
      var.cognito == null ? {} : {
        SMART_COGNITO_REGION  = split("_", var.cognito.user_pool_id)[0]
        SMART_COGNITO_POOL_ID = var.cognito.user_pool_id
      },
    )
  }

  lifecycle {
    precondition {
      condition     = fileexists(local.lambda_zip)
      error_message = "Build the Lambda zip with python package_lambda.py before planning."
    }
  }

  depends_on = [aws_iam_role_policy.runtime]
}

resource "aws_apigatewayv2_api" "api" {
  name          = "${var.name}-api"
  protocol_type = "HTTP"

  dynamic "cors_configuration" {
    for_each = length(var.frontend_origins) == 0 ? [] : [sort(tolist(var.frontend_origins))]

    content {
      allow_origins  = cors_configuration.value
      allow_methods  = var.cognito == null ? ["GET"] : ["GET", "POST", "PUT", "PATCH", "DELETE"]
      allow_headers  = var.cognito == null ? ["Authorization"] : ["Authorization", "Content-Type"]
      expose_headers = ["Retry-After"]
      max_age        = 300
    }
  }
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.api.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit  = 2
    throttling_burst_limit = 5
  }

  dynamic "route_settings" {
    for_each = {
      for key, route in aws_apigatewayv2_route.workspace : key => route.route_key
      if local.workspace_routes[key] == "JWT"
    }

    content {
      route_key              = route_settings.value
      throttling_rate_limit  = var.staff_route_throttle.rate
      throttling_burst_limit = var.staff_route_throttle.burst
    }
  }
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  integration_method     = "POST"
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_authorizer" "cognito" {
  for_each = var.cognito == null ? {} : { staff = var.cognito }

  api_id           = aws_apigatewayv2_api.api.id
  name             = "${var.name}-cognito"
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]

  jwt_configuration {
    audience = [each.value.app_client_id]
    issuer   = "https://cognito-idp.${split("_", each.value.user_pool_id)[0]}.${data.aws_partition.current.dns_suffix}/${each.value.user_pool_id}"
  }
}

resource "aws_apigatewayv2_route" "health" {
  for_each = local.health_routes

  api_id               = aws_apigatewayv2_api.api.id
  route_key            = "GET ${each.key}"
  target               = "integrations/${aws_apigatewayv2_integration.api.id}"
  authorization_type   = each.value ? "JWT" : "NONE"
  authorizer_id        = each.value ? aws_apigatewayv2_authorizer.cognito["staff"].id : null
  authorization_scopes = each.value ? [var.cognito.authorization_scope] : null
}

resource "aws_lambda_permission" "health" {
  for_each = local.health_routes

  statement_id  = each.value ? "AllowAuthenticatedHealth" : "AllowHealth"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.api.execution_arn}/${aws_apigatewayv2_stage.default.name}/GET${each.key}"
}

resource "aws_apigatewayv2_route" "workspace" {
  for_each = local.workspace_routes

  api_id               = aws_apigatewayv2_api.api.id
  route_key            = each.key
  target               = "integrations/${aws_apigatewayv2_integration.api.id}"
  authorization_type   = each.value
  authorizer_id        = each.value == "JWT" ? aws_apigatewayv2_authorizer.cognito["staff"].id : null
  authorization_scopes = each.value == "JWT" ? [var.cognito.authorization_scope] : null
}

resource "aws_lambda_permission" "workspace" {
  count = var.cognito == null ? 0 : 1

  statement_id  = "AllowSmartWorkspace"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.api.execution_arn}/${aws_apigatewayv2_stage.default.name}/*/api/*"
}
