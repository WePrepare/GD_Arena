# Self-hosted LiveKit on EC2: signalling through the shared load balancer, media
# directly to the nodes, TURN over TLS on 443 for college networks.

data "aws_region" "current" {}

data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_iam_role" "node" {
  name = "${var.name}-livekit"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "node" {
  role = aws_iam_role.node.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = [var.key_secret_arn, var.secret_secret_arn]
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.node.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "node" {
  name = "${var.name}-livekit"
  role = aws_iam_role.node.name
}

resource "aws_launch_template" "node" {
  name_prefix   = "${var.name}-livekit-"
  image_id      = data.aws_ssm_parameter.ami.value
  instance_type = var.instance_type
  iam_instance_profile {
    arn = aws_iam_instance_profile.node.arn
  }
  metadata_options {
    http_tokens = "required"
  }
  network_interfaces {
    associate_public_ip_address = true
    security_groups             = [var.security_group]
  }
  user_data = base64encode(templatefile("${path.module}/user_data.sh.tftpl", {
    region      = data.aws_region.current.region
    key_arn     = var.key_secret_arn
    secret_arn  = var.secret_secret_arn
    redis_host  = var.redis_host
    turn_domain = "turn.${var.domain}"
    version     = var.livekit_version
  }))
}

resource "aws_lb_target_group" "signal" {
  name     = "${var.name}-rtc"
  port     = 7880
  protocol = "HTTP"
  vpc_id   = var.vpc_id
  health_check {
    path = "/"
  }
}

resource "aws_lb_listener_rule" "signal" {
  listener_arn = var.listener_arn
  priority     = 10
  condition {
    host_header {
      values = ["rtc.${var.domain}"]
    }
  }
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.signal.arn
  }
}

resource "aws_lb" "turn" {
  name               = "${var.name}-turn"
  load_balancer_type = "network"
  subnets            = var.public_subnets
}

resource "aws_lb_target_group" "turn" {
  name     = "${var.name}-turn"
  port     = 5349
  protocol = "TCP"
  vpc_id   = var.vpc_id
}

resource "aws_lb_listener" "turn" {
  load_balancer_arn = aws_lb.turn.arn
  port              = 443
  protocol          = "TLS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.certificate_arn
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.turn.arn
  }
}

resource "aws_autoscaling_group" "node" {
  name                      = "${var.name}-livekit"
  min_size                  = var.nodes
  desired_capacity          = var.nodes
  max_size                  = var.nodes * 3
  vpc_zone_identifier       = var.public_subnets
  target_group_arns         = [aws_lb_target_group.signal.arn, aws_lb_target_group.turn.arn]
  health_check_type         = "ELB"
  health_check_grace_period = 180
  launch_template {
    id      = aws_launch_template.node.id
    version = aws_launch_template.node.latest_version
  }
  instance_refresh {
    strategy = "Rolling"
    preferences {
      min_healthy_percentage = 100
      max_healthy_percentage = 200
    }
  }
  tag {
    key                 = "Name"
    value               = "${var.name}-livekit"
    propagate_at_launch = true
  }
  lifecycle {
    ignore_changes = [desired_capacity]
  }
}

resource "aws_route53_record" "rtc" {
  zone_id = var.zone_id
  name    = "rtc.${var.domain}"
  type    = "A"
  alias {
    name                   = var.alb_dns_name
    zone_id                = var.alb_zone_id
    evaluate_target_health = true
  }
}

resource "aws_route53_record" "turn" {
  zone_id = var.zone_id
  name    = "turn.${var.domain}"
  type    = "A"
  alias {
    name                   = aws_lb.turn.dns_name
    zone_id                = aws_lb.turn.zone_id
    evaluate_target_health = true
  }
}
