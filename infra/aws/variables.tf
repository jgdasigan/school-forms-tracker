variable "name" {
  description = "Lowercase name prefix for this SMART deployment."
  type        = string
  default     = "smart-pilot"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,22}[a-z0-9]$", var.name))
    error_message = "Use 3 to 24 lowercase letters, digits, or hyphens; start with a letter and end with a letter or digit."
  }
}

variable "aws_region" {
  description = "AWS Region for the API, Lambda, S3, and DynamoDB."
  type        = string
  default     = "ap-southeast-1"
}

variable "frontend_origins" {
  description = "Exact HTTPS Amplify origins for CORS, without a trailing slash."
  type        = set(string)
  default     = []

  validation {
    condition     = alltrue([for origin in var.frontend_origins : can(regex("^https://[a-zA-Z0-9]+([.-][a-zA-Z0-9]+)+$", origin))])
    error_message = "Each origin must be an exact HTTPS hostname, without paths, wildcards, or a trailing slash."
  }
}

variable "dynamodb_billing_mode" {
  description = "DynamoDB capacity mode. PAY_PER_REQUEST handles bursty workbook imports without fixed capacity."
  type        = string
  default     = "PROVISIONED"

  validation {
    condition     = contains(["PROVISIONED", "PAY_PER_REQUEST"], var.dynamodb_billing_mode)
    error_message = "Use PROVISIONED or PAY_PER_REQUEST."
  }
}

variable "dynamodb_read_capacity" {
  description = "Provisioned read capacity for the records table."
  type        = number
  default     = 5

  validation {
    condition     = var.dynamodb_read_capacity >= 1 && var.dynamodb_read_capacity <= 25 && floor(var.dynamodb_read_capacity) == var.dynamodb_read_capacity
    error_message = "Read capacity must be a whole number from 1 through 25."
  }
}

variable "dynamodb_write_capacity" {
  description = "Provisioned write capacity for the records table."
  type        = number
  default     = 5

  validation {
    condition     = var.dynamodb_write_capacity >= 1 && var.dynamodb_write_capacity <= 25 && floor(var.dynamodb_write_capacity) == var.dynamodb_write_capacity
    error_message = "Write capacity must be a whole number from 1 through 25."
  }
}

variable "staff_route_throttle" {
  description = "Per-route API Gateway token bucket for Cognito-protected workspace routes."
  type = object({
    rate  = number
    burst = number
  })
  default = {
    rate  = 20
    burst = 40
  }

  validation {
    condition     = var.staff_route_throttle.rate > 0 && var.staff_route_throttle.burst >= 1 && floor(var.staff_route_throttle.burst) == var.staff_route_throttle.burst
    error_message = "Set a positive request rate and a positive whole-number burst limit."
  }
}

variable "cognito" {
  description = "Manually created Cognito settings for staff sign-in and the authenticated SMART workspace. Set no client secret."
  type = object({
    user_pool_id        = string
    app_client_id       = string
    authorization_scope = optional(string, "aws.cognito.signin.user.admin")
  })
  default = null

  validation {
    condition = var.cognito == null ? true : (
      can(regex("^[a-z]{2}(-[a-z0-9]+)+-[0-9]+_[A-Za-z0-9]+$", var.cognito.user_pool_id)) &&
      can(regex("^[A-Za-z0-9]+$", var.cognito.app_client_id)) &&
      (
        contains(["aws.cognito.signin.user.admin", "openid"], var.cognito.authorization_scope) ||
        can(regex("^\\S+/[^/\\s]+$", var.cognito.authorization_scope))
      )
    )
    error_message = "Provide a Cognito user pool ID and app client ID. Use a supported standard scope or a custom scope in resource-identifier/scope form."
  }
}
