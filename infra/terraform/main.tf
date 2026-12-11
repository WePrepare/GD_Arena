locals {
  name    = "gd-${var.env}"
  protect = var.env == "prod"
}

data "aws_ecr_repository" "image" {
  for_each = toset(["api", "panel", "web"])
  name     = "${local.name}/${each.key}"
}

module "network" {
  source     = "./modules/network"
  name       = local.name
  domain     = var.domain
  single_nat = var.single_nat
}

module "data" {
  source               = "./modules/data"
  name                 = local.name
  private_subnets      = module.network.private_subnets
  db_security_group    = module.network.sg.db
  redis_security_group = module.network.sg.redis
  db_instance_class    = var.db_instance_class
  db_multi_az          = var.db_multi_az
  redis_nodes          = var.redis_nodes
  protect              = local.protect
}

module "media" {
  source            = "./modules/media"
  name              = local.name
  vpc_id            = module.network.vpc_id
  public_subnets    = module.network.public_subnets
  security_group    = module.network.sg.media
  domain            = var.domain
  zone_id           = module.network.zone_id
  certificate_arn   = module.network.certificate_arn
  listener_arn      = module.network.listener_arn
  alb_dns_name      = module.network.alb_dns_name
  alb_zone_id       = module.network.alb_zone_id
  redis_host        = module.data.redis_host
  key_secret_arn    = module.data.secret_arns["LIVEKIT_API_KEY"]
  secret_secret_arn = module.data.secret_arns["LIVEKIT_API_SECRET"]
  nodes             = var.livekit_nodes
}

module "services" {
  source            = "./modules/services"
  name              = local.name
  app_env           = var.env
  domain            = var.domain
  image_tag         = var.image_tag
  repositories      = { for k, r in data.aws_ecr_repository.image : k => r.repository_url }
  vpc_id            = module.network.vpc_id
  private_subnets   = module.network.private_subnets
  security_group    = module.network.sg.app
  zone_id           = module.network.zone_id
  listener_arn      = module.network.listener_arn
  alb_dns_name      = module.network.alb_dns_name
  alb_zone_id       = module.network.alb_zone_id
  alb_arn_suffix    = module.network.alb_arn_suffix
  secret_arns       = module.data.secret_arns
  bucket            = module.data.bucket
  bucket_arn        = module.data.bucket_arn
  queue_url         = module.data.queue_url
  queue_arn         = module.data.queue_arn
  queue_name        = module.data.queue_name
  dead_queue_url    = module.data.dead_queue_url
  dead_queue_arn    = module.data.dead_queue_arn
  kms_key_arn       = module.data.kms_key_arn
  livekit_url       = module.media.url
  llm_environment   = var.llm_environment
  api_min           = var.api_min
  panel_min         = var.panel_min
  panel_max         = var.panel_max
  scheduled_scaling = var.scheduled_scaling
  synthetic_email   = var.synthetic_email
}

module "observability" {
  source          = "./modules/observability"
  name            = local.name
  alarm_email     = var.alarm_email
  log_groups      = module.services.log_groups
  alb_arn_suffix  = module.network.alb_arn_suffix
  db_identifier   = module.data.db_identifier
  queue_name      = module.data.queue_name
  dead_queue_name = module.data.dead_queue_name
  grafana         = var.grafana

  monthly_budget_usd = var.monthly_budget_usd
}
