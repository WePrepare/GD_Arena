output "secret_arns" {
  value = merge(
    { for k, s in aws_secretsmanager_secret.generated : k => s.arn },
    { for k, s in aws_secretsmanager_secret.manual : k => s.arn },
  )
  depends_on = [aws_secretsmanager_secret_version.generated, aws_secretsmanager_secret_version.manual]
}

output "bucket" {
  value = aws_s3_bucket.media.bucket
}

output "bucket_arn" {
  value = aws_s3_bucket.media.arn
}

output "queue_url" {
  value = aws_sqs_queue.evaluation.url
}

output "queue_arn" {
  value = aws_sqs_queue.evaluation.arn
}

output "queue_name" {
  value = aws_sqs_queue.evaluation.name
}

output "dead_queue_url" {
  value = aws_sqs_queue.dead.url
}

output "dead_queue_arn" {
  value = aws_sqs_queue.dead.arn
}

output "dead_queue_name" {
  value = aws_sqs_queue.dead.name
}

output "kms_key_arn" {
  value = aws_kms_key.this.arn
}

output "redis_host" {
  value = aws_elasticache_replication_group.this.primary_endpoint_address
}

output "db_identifier" {
  value = aws_db_instance.this.identifier
}
