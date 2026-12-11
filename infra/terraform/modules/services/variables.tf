variable "name" {
  type = string
}

variable "app_env" {
  type = string
}

variable "domain" {
  type = string
}

variable "image_tag" {
  type = string
}

variable "repositories" {
  type        = map(string)
  description = "api, panel and web repository URLs"
}

variable "vpc_id" {
  type = string
}

variable "private_subnets" {
  type = list(string)
}

variable "security_group" {
  type = string
}

variable "zone_id" {
  type = string
}

variable "listener_arn" {
  type = string
}

variable "alb_dns_name" {
  type = string
}

variable "alb_zone_id" {
  type = string
}

variable "alb_arn_suffix" {
  type = string
}

variable "secret_arns" {
  type = map(string)
}

variable "bucket" {
  type = string
}

variable "bucket_arn" {
  type = string
}

variable "queue_url" {
  type = string
}

variable "queue_arn" {
  type = string
}

variable "queue_name" {
  type = string
}

variable "dead_queue_url" {
  type = string
}

variable "dead_queue_arn" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "livekit_url" {
  type = string
}

variable "llm_environment" {
  type        = map(string)
  description = "LLM_PROVIDER, LLM_MODEL, OPENAI_BASE_URL and the like"
}

variable "api_min" {
  type    = number
  default = 1
}

variable "api_max" {
  type    = number
  default = 4
}

variable "panel_instance_type" {
  type    = string
  default = "c6i.large"
}

variable "panel_min" {
  type    = number
  default = 1
}

variable "panel_max" {
  type    = number
  default = 4
}

variable "evaluation_max" {
  type    = number
  default = 4
}

variable "daily_session_cap" {
  type    = number
  default = 10
}

variable "audio_retention_days" {
  type    = number
  default = 90
}

variable "scheduled_scaling" {
  type = list(object({
    name     = string
    schedule = string
    minimum  = number
  }))
  default     = []
  description = "Raise capacity before placement drives, e.g. cron(30 8 * * ? *) in Asia/Kolkata"
}

variable "synthetic_email" {
  type        = string
  default     = ""
  description = "Account for the synthetic room; empty switches it off"
}
