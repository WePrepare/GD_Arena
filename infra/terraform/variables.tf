variable "env" {
  type = string
  validation {
    condition     = contains(["dev", "staging", "prod"], var.env)
    error_message = "env must be dev, staging or prod."
  }
}

variable "region" {
  type    = string
  default = "ap-south-1"
}

variable "domain" {
  type        = string
  description = "A Route 53 hosted zone you own; app., api., rtc. and turn. are created in it"
}

variable "image_tag" {
  type = string
}

variable "alarm_email" {
  type    = string
  default = ""
}

variable "llm_environment" {
  type = map(string)
  default = {
    LLM_PROVIDER = "openai"
    LLM_MODEL    = "gpt-4o-mini"
  }
}

variable "single_nat" {
  type    = bool
  default = true
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.small"
}

variable "db_multi_az" {
  type    = bool
  default = false
}

variable "redis_nodes" {
  type    = number
  default = 1
}

variable "livekit_nodes" {
  type    = number
  default = 1
}

variable "api_min" {
  type    = number
  default = 1
}

variable "panel_min" {
  type    = number
  default = 1
}

variable "panel_max" {
  type    = number
  default = 4
}

variable "scheduled_scaling" {
  type = list(object({
    name     = string
    schedule = string
    minimum  = number
  }))
  default = []
}

variable "synthetic_email" {
  type    = string
  default = ""
}

variable "grafana" {
  type    = bool
  default = false
}

variable "monthly_budget_usd" {
  type    = number
  default = 100
}
