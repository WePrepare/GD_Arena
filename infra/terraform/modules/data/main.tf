# PostgreSQL, Redis, the recordings bucket, the evaluation queue and the secrets.

data "aws_caller_identity" "me" {}

resource "aws_kms_key" "this" {
  description         = var.name
  enable_key_rotation = true
}

resource "aws_kms_alias" "this" {
  name          = "alias/${var.name}"
  target_key_id = aws_kms_key.this.key_id
}

# ---------------------------------------------------------------- database

resource "random_password" "db" {
  length  = 32
  special = false
}

resource "aws_db_subnet_group" "this" {
  name       = var.name
  subnet_ids = var.private_subnets
}

resource "aws_db_instance" "this" {
  identifier                   = var.name
  engine                       = "postgres"
  engine_version               = "16"
  instance_class               = var.db_instance_class
  allocated_storage            = 20
  max_allocated_storage        = 200
  storage_type                 = "gp3"
  storage_encrypted            = true
  kms_key_id                   = aws_kms_key.this.arn
  db_name                      = "gd"
  username                     = "gd"
  password                     = random_password.db.result
  multi_az                     = var.db_multi_az
  db_subnet_group_name         = aws_db_subnet_group.this.name
  vpc_security_group_ids       = [var.db_security_group]
  backup_retention_period      = 7
  deletion_protection          = var.protect
  skip_final_snapshot          = !var.protect
  final_snapshot_identifier    = var.protect ? "${var.name}-final" : null
  auto_minor_version_upgrade   = true
  performance_insights_enabled = true
}

# ---------------------------------------------------------------- redis

resource "aws_elasticache_subnet_group" "this" {
  name       = var.name
  subnet_ids = var.private_subnets
}

resource "aws_elasticache_replication_group" "this" {
  replication_group_id       = var.name
  description                = var.name
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = var.redis_node_type
  num_cache_clusters         = var.redis_nodes
  automatic_failover_enabled = var.redis_nodes > 1
  subnet_group_name          = aws_elasticache_subnet_group.this.name
  security_group_ids         = [var.redis_security_group]
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
}

# ---------------------------------------------------------------- recordings

resource "aws_s3_bucket" "media" {
  bucket = "${var.name}-media-${data.aws_caller_identity.me.account_id}"
}

resource "aws_s3_bucket_public_access_block" "media" {
  bucket                  = aws_s3_bucket.media.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "media" {
  bucket = aws_s3_bucket.media.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.this.arn
    }
    bucket_key_enabled = true
  }
}

# A backstop: the retention job deletes audio first, and keeps the database right.
resource "aws_s3_bucket_lifecycle_configuration" "media" {
  bucket = aws_s3_bucket.media.id
  rule {
    id     = "expire-audio"
    status = "Enabled"
    filter {
      prefix = "sessions/"
    }
    expiration {
      days = var.audio_retention_days + 7
    }
  }
}

resource "aws_s3_bucket_policy" "media" {
  bucket = aws_s3_bucket.media.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.media.arn, "${aws_s3_bucket.media.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.media]
}

# ---------------------------------------------------------------- queue

resource "aws_sqs_queue" "dead" {
  name                      = "${var.name}-evaluation-dead"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "evaluation" {
  name                       = "${var.name}-evaluation"
  visibility_timeout_seconds = 1800
  receive_wait_time_seconds  = 20
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dead.arn
    maxReceiveCount     = 5
  })
}

# ---------------------------------------------------------------- secrets

resource "random_password" "jwt" {
  length  = 48
  special = false
}

resource "random_password" "livekit_key" {
  length  = 16
  special = false
}

resource "random_password" "livekit_secret" {
  length  = 48
  special = false
}

locals {
  generated = {
    DATABASE_URL       = "postgresql+asyncpg://gd:${random_password.db.result}@${aws_db_instance.this.address}:5432/gd?ssl=require"
    REDIS_URL          = "rediss://${aws_elasticache_replication_group.this.primary_endpoint_address}:6379/0"
    JWT_SECRET         = random_password.jwt.result
    LIVEKIT_API_KEY    = "API${random_password.livekit_key.result}"
    LIVEKIT_API_SECRET = random_password.livekit_secret.result
  }
  # Set these by hand after the first apply; Terraform never overwrites them.
  manual = ["LLM_API_KEY", "ANTHROPIC_API_KEY", "SYNTHETIC_PASSWORD"]
}

resource "aws_secretsmanager_secret" "generated" {
  for_each                = toset(["DATABASE_URL", "REDIS_URL", "JWT_SECRET", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"])
  name                    = "${var.name}/${each.key}"
  recovery_window_in_days = var.protect ? 30 : 0
}

resource "aws_secretsmanager_secret_version" "generated" {
  for_each      = aws_secretsmanager_secret.generated
  secret_id     = each.value.id
  secret_string = local.generated[each.key]
}

resource "aws_secretsmanager_secret" "manual" {
  for_each                = toset(local.manual)
  name                    = "${var.name}/${each.key}"
  recovery_window_in_days = var.protect ? 30 : 0
}

resource "aws_secretsmanager_secret_version" "manual" {
  for_each      = aws_secretsmanager_secret.manual
  secret_id     = each.value.id
  secret_string = "replace-me"
  lifecycle {
    ignore_changes = [secret_string]
  }
}
