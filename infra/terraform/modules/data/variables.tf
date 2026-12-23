variable "name" {
  type = string
}

variable "private_subnets" {
  type = list(string)
}

variable "db_security_group" {
  type = string
}

variable "redis_security_group" {
  type = string
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.small"
}

variable "db_multi_az" {
  type    = bool
  default = false
}

variable "redis_node_type" {
  type    = string
  default = "cache.t4g.small"
}

variable "redis_nodes" {
  type    = number
  default = 1
}

variable "audio_retention_days" {
  type    = number
  default = 90
}

variable "protect" {
  type        = bool
  default     = false
  description = "Refuse deletion of the database (production)"
}
