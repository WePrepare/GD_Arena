# Alarms, panel latency and synthetic-room metrics, and one dashboard.

data "aws_region" "current" {}

resource "aws_sns_topic" "alarms" {
  name = "${var.name}-alarms"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alarm_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_log_metric_filter" "latency" {
  for_each       = toset(["first_sound", "yield"])
  name           = "${var.name}-${each.key}"
  log_group_name = var.log_groups["panel"]
  pattern        = "{ $.measure = \"${each.key}\" }"
  metric_transformation {
    namespace = var.name
    name      = "${each.key}_seconds"
    value     = "$.seconds"
  }
}

resource "aws_cloudwatch_log_metric_filter" "synthetic" {
  name           = "${var.name}-synthetic-failed"
  log_group_name = var.log_groups["synthetic"]
  pattern        = "{ $.message = \"synthetic room\" && $.ok IS FALSE }"
  metric_transformation {
    namespace = var.name
    name      = "synthetic_failures"
    value     = "1"
  }
}

locals {
  alarms = {
    server-errors = { namespace = "AWS/ApplicationELB", metric = "HTTPCode_Target_5XX_Count", dimensions = { LoadBalancer = var.alb_arn_suffix }, statistic = "Sum", threshold = 20 }
    dead-letters  = { namespace = "AWS/SQS", metric = "ApproximateNumberOfMessagesVisible", dimensions = { QueueName = var.dead_queue_name }, statistic = "Maximum", threshold = 0 }
    report-delay  = { namespace = "AWS/SQS", metric = "ApproximateAgeOfOldestMessage", dimensions = { QueueName = var.queue_name }, statistic = "Maximum", threshold = 600 }
    database-cpu  = { namespace = "AWS/RDS", metric = "CPUUtilization", dimensions = { DBInstanceIdentifier = var.db_identifier }, statistic = "Average", threshold = 80 }
    synthetic     = { namespace = var.name, metric = "synthetic_failures", dimensions = {}, statistic = "Sum", threshold = 1 }
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each            = local.alarms
  alarm_name          = "${var.name}-${each.key}"
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.statistic
  threshold           = each.value.threshold
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

locals {
  widgets = [
    { title = "Reply latency (s)", stat = "p95", metrics = [[var.name, "first_sound_seconds"], [var.name, "yield_seconds"]] },
    { title = "Evaluation queue", stat = "Maximum", metrics = [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", var.queue_name], ["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", var.queue_name]] },
    { title = "Requests and errors", stat = "Sum", metrics = [["AWS/ApplicationELB", "RequestCount", "LoadBalancer", var.alb_arn_suffix], ["AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", "LoadBalancer", var.alb_arn_suffix]] },
    { title = "Database CPU", stat = "Average", metrics = [["AWS/RDS", "CPUUtilization", "DBInstanceIdentifier", var.db_identifier]] },
  ]
}

resource "aws_cloudwatch_dashboard" "this" {
  dashboard_name = var.name
  dashboard_body = jsonencode({
    widgets = [
      for i, w in local.widgets : {
        type   = "metric"
        x      = (i % 2) * 12
        y      = floor(i / 2) * 6
        width  = 12
        height = 6
        properties = {
          title   = w.title
          stat    = w.stat
          region  = data.aws_region.current.region
          metrics = w.metrics
          period  = 300
        }
      }
    ]
  })
}

resource "aws_grafana_workspace" "this" {
  count                    = var.grafana ? 1 : 0
  name                     = var.name
  account_access_type      = "CURRENT_ACCOUNT"
  authentication_providers = ["AWS_SSO"]
  permission_type          = "SERVICE_MANAGED"
  data_sources             = ["CLOUDWATCH"]
}

resource "aws_budgets_budget" "spend" {
  count        = var.monthly_budget_usd > 0 && var.alarm_email != "" ? 1 : 0
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alarm_email]
  }
}
