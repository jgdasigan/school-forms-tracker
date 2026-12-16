output "api_base_url" {
  description = "Set Amplify's VITE_API_URL to this URL, without /api."
  value       = aws_apigatewayv2_api.api.api_endpoint
}

output "api_health_url" {
  description = "Public API health check."
  value       = "${aws_apigatewayv2_api.api.api_endpoint}/api/health"
}

output "authenticated_health_url" {
  description = "Optional health check that requires a scoped Cognito access token."
  value       = var.cognito == null ? null : "${aws_apigatewayv2_api.api.api_endpoint}/api/health/authenticated"
}

output "files_bucket_name" {
  description = "Private S3 bucket supplied to Lambda as SMART_FILES_BUCKET."
  value       = aws_s3_bucket.files.bucket
}

output "records_table_name" {
  description = "DynamoDB table supplied to Lambda as SMART_RECORDS_TABLE."
  value       = aws_dynamodb_table.records.name
}
