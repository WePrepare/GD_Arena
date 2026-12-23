# The application on ECS: Fargate for web, API, realtime gateway and workers;
# EC2 capacity for the panel workers, which are long-lived and drain slowly.

data "aws_region" "current" {}

locals {
  region = data.aws_region.current.region

  images = { for k, url in var.repositories : k => "${url}:${var.image_tag}" }

  environment = merge(var.llm_environment, {
    APP_ENV              = var.app_env
    AWS_REGION           = local.region
    HUB_FANOUT           = "true"
    RUN_BACKGROUND_LOOPS = "false"
    OBJECT_STORE         = "s3"
    S3_BUCKET            = var.bucket
    QUEUE_BACKEND        = "sqs"
    SQS_QUEUE_URL        = var.queue_url
    SQS_DEAD_LETTER_URL  = var.dead_queue_url
    STT_PROVIDER         = "openai"
    TTS_PROVIDER         = "polly"
    CONSENT_REQUIRED     = "true"
    RATE_LIMIT_PER_MINUTE = "240"
    DAILY_SESSION_CAP    = tostring(var.daily_session_cap)
    AUDIO_RETENTION_DAYS = tostring(var.audio_retention_days)
    FRONTEND_ORIGIN      = "https://app.${var.domain}"
    LIVEKIT_URL          = var.livekit_url
    SYNTHETIC_EMAIL      = var.synthetic_email
  })

  secret_names = ["DATABASE_URL", "REDIS_URL", "JWT_SECRET", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "LLM_API_KEY", "ANTHROPIC_API_KEY"]

  # Behind the load balancer, released blue/green.
  web_services = {
    api      = { image = "api", port = 8000, health = "/health", cpu = 512, memory = 1024, command = null, host = "api", paths = null, priority = 30 }
    realtime = { image = "api", port = 8000, health = "/health", cpu = 1024, memory = 2048, command = null, host = "api", paths = ["/ws/*"], priority = 20 }
    web      = { image = "web", port = 3000, health = "/", cpu = 256, memory = 512, command = null, host = "app", paths = null, priority = 40 }
  }

  workers = {
    ticker     = { cpu = 256, memory = 512, spot = false, command = ["python", "-m", "services.workers", "ticker"] }
    observer   = { cpu = 256, memory = 1024, spot = false, command = ["python", "-m", "services.workers", "observer"] }
    evaluation = { cpu = 1024, memory = 2048, spot = true, command = ["python", "-m", "services.workers", "evaluation"] }
  }

  # Task definitions run on demand or on a schedule.
  jobs = {
    migrate   = { image = "api", command = ["alembic", "upgrade", "head"] }
    retention = { image = "api", command = ["python", "-m", "services.workers", "retention"] }
    synthetic = { image = "panel", command = ["python", "-m", "services.synthetic"] }
  }

  tasks = merge(
    { for k, s in local.web_services : k => { image = s.image, cpu = s.cpu, memory = s.memory, command = s.command, port = s.port } },
    { for k, w in local.workers : k => { image = "api", cpu = w.cpu, memory = w.memory, command = w.command, port = null } },
    { for k, j in local.jobs : k => { image = j.image, cpu = 512, memory = 1024, command = j.command, port = null } },
  )

  extra_environment = {
    synthetic = {
      SYNTHETIC_API_URL = "https://api.${var.domain}"
    }
  }
  extra_secrets = { synthetic = ["SYNTHETIC_PASSWORD"] }
}

resource "aws_ecs_cluster" "this" {
  name = var.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "task" {
  for_each          = toset(concat(keys(local.tasks), ["panel"]))
  name              = "/gd/${var.name}/${each.key}"
  retention_in_days = 30
}

# ---------------------------------------------------------------- roles

locals {
  ecs_assume = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-execution"
  assume_role_policy = local.ecs_assume
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "execution_secrets" {
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = values(var.secret_arns)
    }]
  })
}

resource "aws_iam_role" "task" {
  name               = "${var.name}-task"
  assume_role_policy = local.ecs_assume
}

resource "aws_iam_role_policy" "task" {
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
        Resource = [var.bucket_arn, "${var.bucket_arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
        Resource = [var.queue_arn, var.dead_queue_arn]
      },
      {
        Effect   = "Allow"
        Action   = ["polly:SynthesizeSpeech"]
        Resource = "*"
      },
    ]
  })
}

# ---------------------------------------------------------------- task definitions

resource "aws_ecs_task_definition" "task" {
  for_each                 = local.tasks
  family                   = "${var.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    cpu_architecture        = "X86_64"
    operating_system_family = "LINUX"
  }
  container_definitions = jsonencode([merge(
    {
      name      = each.key
      image     = local.images[each.value.image]
      essential = true
      environment = [
        for k, v in merge(local.environment, lookup(local.extra_environment, each.key, {})) :
        { name = k, value = v }
      ]
      secrets = [
        for k in concat(local.secret_names, lookup(local.extra_secrets, each.key, [])) :
        { name = k, valueFrom = var.secret_arns[k] }
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.task[each.key].name
          awslogs-region        = local.region
          awslogs-stream-prefix = each.key
        }
      }
    },
    each.value.command == null ? {} : { command = each.value.command },
    each.value.port == null ? {} : { portMappings = [{ containerPort = each.value.port }] },
  )])
}

# ---------------------------------------------------------------- web-facing services

resource "aws_lb_target_group" "blue" {
  for_each             = local.web_services
  name                 = "${var.name}-${substr(each.key, 0, 4)}-a"
  port                 = each.value.port
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = var.vpc_id
  deregistration_delay = 120
  health_check {
    path = each.value.health
  }
}

resource "aws_lb_target_group" "green" {
  for_each             = local.web_services
  name                 = "${var.name}-${substr(each.key, 0, 4)}-b"
  port                 = each.value.port
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = var.vpc_id
  deregistration_delay = 120
  health_check {
    path = each.value.health
  }
}

resource "aws_lb_listener_rule" "service" {
  for_each     = local.web_services
  listener_arn = var.listener_arn
  priority     = each.value.priority
  condition {
    host_header {
      values = ["${each.value.host}.${var.domain}"]
    }
  }
  dynamic "condition" {
    for_each = each.value.paths == null ? [] : [each.value.paths]
    content {
      path_pattern {
        values = condition.value
      }
    }
  }
  action {
    type = "forward"
    forward {
      target_group {
        arn    = aws_lb_target_group.blue[each.key].arn
        weight = 100
      }
      target_group {
        arn    = aws_lb_target_group.green[each.key].arn
        weight = 0
      }
    }
  }
  # ECS moves the weights during a release.
  lifecycle {
    ignore_changes = [action]
  }
}

resource "aws_iam_role" "bluegreen" {
  name = "${var.name}-bluegreen"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "bluegreen" {
  role       = aws_iam_role.bluegreen.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonECSInfrastructureRolePolicyForLoadBalancers"
}

# A release that raises server errors is rolled back.
resource "aws_cloudwatch_metric_alarm" "release" {
  alarm_name          = "${var.name}-release-5xx"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = var.alb_arn_suffix }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 20
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_ecs_service" "web" {
  for_each        = local.web_services
  name            = each.key
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.task[each.key].arn
  desired_count   = var.api_min
  launch_type     = "FARGATE"

  deployment_configuration {
    strategy             = "BLUE_GREEN"
    bake_time_in_minutes = 5
  }
  alarms {
    alarm_names = [aws_cloudwatch_metric_alarm.release.alarm_name]
    enable      = true
    rollback    = true
  }
  network_configuration {
    subnets         = var.private_subnets
    security_groups = [var.security_group]
  }
  load_balancer {
    target_group_arn = aws_lb_target_group.blue[each.key].arn
    container_name   = each.key
    container_port   = each.value.port
    advanced_configuration {
      alternate_target_group_arn = aws_lb_target_group.green[each.key].arn
      production_listener_rule   = aws_lb_listener_rule.service[each.key].arn
      role_arn                   = aws_iam_role.bluegreen.arn
    }
  }
  lifecycle {
    ignore_changes = [desired_count]
  }
  depends_on = [aws_iam_role_policy_attachment.bluegreen]
}

resource "aws_route53_record" "host" {
  for_each = toset(["api", "app"])
  zone_id  = var.zone_id
  name     = "${each.key}.${var.domain}"
  type     = "A"
  alias {
    name                   = var.alb_dns_name
    zone_id                = var.alb_zone_id
    evaluate_target_health = true
  }
}

# ---------------------------------------------------------------- workers

resource "aws_ecs_cluster_capacity_providers" "this" {
  cluster_name       = aws_ecs_cluster.this.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT", aws_ecs_capacity_provider.panel.name]
}

resource "aws_ecs_service" "worker" {
  for_each        = local.workers
  name            = each.key
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.task[each.key].arn
  desired_count   = 1

  capacity_provider_strategy {
    capacity_provider = each.value.spot ? "FARGATE_SPOT" : "FARGATE"
    weight            = 1
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  network_configuration {
    subnets         = var.private_subnets
    security_groups = [var.security_group]
  }
  lifecycle {
    ignore_changes = [desired_count]
  }
  depends_on = [aws_ecs_cluster_capacity_providers.this]
}

# ---------------------------------------------------------------- panel workers

data "aws_ssm_parameter" "ecs_ami" {
  name = "/aws/service/ecs/optimized-ami/amazon-linux-2023/recommended/image_id"
}

resource "aws_iam_role" "instance" {
  name = "${var.name}-panel-instance"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "instance" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEC2ContainerServiceforEC2Role"
}

resource "aws_iam_instance_profile" "instance" {
  name = "${var.name}-panel-instance"
  role = aws_iam_role.instance.name
}

resource "aws_launch_template" "panel" {
  name_prefix   = "${var.name}-panel-"
  image_id      = data.aws_ssm_parameter.ecs_ami.value
  instance_type = var.panel_instance_type
  iam_instance_profile {
    arn = aws_iam_instance_profile.instance.arn
  }
  vpc_security_group_ids = [var.security_group]
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }
  # A stopping panel worker gets twenty minutes to finish its discussions.
  user_data = base64encode(<<-EOT
    #!/bin/bash
    echo ECS_CLUSTER=${var.name} >> /etc/ecs/ecs.config
    echo ECS_CONTAINER_STOP_TIMEOUT=20m >> /etc/ecs/ecs.config
  EOT
  )
}

resource "aws_autoscaling_group" "panel" {
  name                  = "${var.name}-panel"
  min_size              = var.panel_min
  max_size              = var.panel_max
  vpc_zone_identifier   = var.private_subnets
  protect_from_scale_in = true
  launch_template {
    id      = aws_launch_template.panel.id
    version = aws_launch_template.panel.latest_version
  }
  tag {
    key                 = "AmazonECSManaged"
    value               = "true"
    propagate_at_launch = true
  }
  lifecycle {
    ignore_changes = [desired_capacity]
  }
}

resource "aws_ecs_capacity_provider" "panel" {
  name = "${var.name}-panel"
  auto_scaling_group_provider {
    auto_scaling_group_arn         = aws_autoscaling_group.panel.arn
    managed_termination_protection = "ENABLED"
    managed_draining               = "ENABLED"
    managed_scaling {
      status          = "ENABLED"
      target_capacity = 90
    }
  }
}

resource "aws_ecs_task_definition" "panel" {
  family             = "${var.name}-panel"
  network_mode       = "bridge"
  execution_role_arn = aws_iam_role.execution.arn
  task_role_arn      = aws_iam_role.task.arn
  container_definitions = jsonencode([{
    name        = "panel"
    image       = local.images["panel"]
    essential   = true
    cpu         = 1536
    memory      = 3072
    environment = [for k, v in local.environment : { name = k, value = v }]
    secrets     = [for k in local.secret_names : { name = k, valueFrom = var.secret_arns[k] }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.task["panel"].name
        awslogs-region        = local.region
        awslogs-stream-prefix = "panel"
      }
    }
  }])
}

resource "aws_ecs_service" "panel" {
  name            = "panel"
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.panel.arn
  desired_count   = var.panel_min
  capacity_provider_strategy {
    capacity_provider = aws_ecs_capacity_provider.panel.name
    weight            = 1
  }
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  lifecycle {
    ignore_changes = [desired_count]
  }
  depends_on = [aws_ecs_cluster_capacity_providers.this]
}

# ---------------------------------------------------------------- scaling

locals {
  scaled = {
    api        = { min = var.api_min, max = var.api_max }
    realtime   = { min = var.api_min, max = var.api_max }
    evaluation = { min = 1, max = var.evaluation_max }
    panel      = { min = var.panel_min, max = var.panel_max }
  }
  drive_scaling = {
    for pair in setproduct(["api", "realtime", "panel"], var.scheduled_scaling) :
    "${pair[0]}-${pair[1].name}" => { service = pair[0], rule = pair[1] }
  }
}

resource "aws_appautoscaling_target" "this" {
  for_each           = local.scaled
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.this.name}/${each.key}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = each.value.min
  max_capacity       = each.value.max
  depends_on         = [aws_ecs_service.web, aws_ecs_service.worker, aws_ecs_service.panel]
}

resource "aws_appautoscaling_policy" "cpu" {
  for_each           = toset(["api", "realtime", "panel"])
  name               = "cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.this[each.key].service_namespace
  resource_id        = aws_appautoscaling_target.this[each.key].resource_id
  scalable_dimension = aws_appautoscaling_target.this[each.key].scalable_dimension
  target_tracking_scaling_policy_configuration {
    target_value = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
    scale_in_cooldown = 600
  }
}

resource "aws_appautoscaling_policy" "queue" {
  name               = "queue-depth"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.this["evaluation"].service_namespace
  resource_id        = aws_appautoscaling_target.this["evaluation"].resource_id
  scalable_dimension = aws_appautoscaling_target.this["evaluation"].scalable_dimension
  target_tracking_scaling_policy_configuration {
    target_value = 4
    customized_metric_specification {
      namespace   = "AWS/SQS"
      metric_name = "ApproximateNumberOfMessagesVisible"
      statistic   = "Average"
      dimensions {
        name  = "QueueName"
        value = var.queue_name
      }
    }
  }
}

resource "aws_appautoscaling_scheduled_action" "drive" {
  for_each           = local.drive_scaling
  name               = each.key
  service_namespace  = aws_appautoscaling_target.this[each.value.service].service_namespace
  resource_id        = aws_appautoscaling_target.this[each.value.service].resource_id
  scalable_dimension = aws_appautoscaling_target.this[each.value.service].scalable_dimension
  schedule           = each.value.rule.schedule
  timezone           = "Asia/Kolkata"
  scalable_target_action {
    min_capacity = each.value.rule.minimum
    max_capacity = max(each.value.rule.minimum, local.scaled[each.value.service].max)
  }
}

# ---------------------------------------------------------------- scheduled jobs

locals {
  schedules = merge(
    { retention = "cron(15 2 * * ? *)" },
    var.synthetic_email == "" ? {} : { synthetic = "rate(10 minutes)" },
  )
}

resource "aws_iam_role" "scheduler" {
  name = "${var.name}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ecs:RunTask"
        Resource = [for k in keys(local.jobs) : "${aws_ecs_task_definition.task[k].arn_without_revision}:*"]
      },
      {
        Effect   = "Allow"
        Action   = "iam:PassRole"
        Resource = [aws_iam_role.execution.arn, aws_iam_role.task.arn]
      },
    ]
  })
}

resource "aws_scheduler_schedule" "job" {
  for_each                     = local.schedules
  name                         = "${var.name}-${each.key}"
  schedule_expression          = each.value
  schedule_expression_timezone = "Asia/Kolkata"
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_ecs_cluster.this.arn
    role_arn = aws_iam_role.scheduler.arn
    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.task[each.key].arn
      launch_type         = "FARGATE"
      network_configuration {
        subnets          = var.private_subnets
        security_groups  = [var.security_group]
        assign_public_ip = false
      }
    }
    retry_policy {
      maximum_retry_attempts = 1
    }
  }
}
