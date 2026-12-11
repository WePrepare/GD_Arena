variable "name" {
  type = string
}

variable "alarm_email" {
  type    = string
  default = ""
}

variable "log_groups" {
  type = map(string)
}

variable "alb_arn_suffix" {
  type = string
}

variable "db_identifier" {
  type = string
}

variable "queue_name" {
  type = string
}

variable "dead_queue_name" {
  type = string
}

variable "grafana" {
  type        = bool
  default     = false
  description = "Create an Amazon Managed Grafana workspace (needs IAM Identity Center)"
}
