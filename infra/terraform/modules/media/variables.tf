variable "name" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "public_subnets" {
  type = list(string)
}

variable "security_group" {
  type = string
}

variable "domain" {
  type = string
}

variable "zone_id" {
  type = string
}

variable "certificate_arn" {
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

variable "redis_host" {
  type = string
}

variable "key_secret_arn" {
  type = string
}

variable "secret_secret_arn" {
  type = string
}

variable "instance_type" {
  type    = string
  default = "c7g.large"
}

variable "nodes" {
  type    = number
  default = 1
}

variable "livekit_version" {
  type    = string
  default = "v1.8.0"
}
