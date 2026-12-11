variable "name" {
  type = string
}

variable "cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "single_nat" {
  type    = bool
  default = true
}

variable "domain" {
  type        = string
  description = "A Route 53 hosted zone you already own, e.g. gd.example.com"
}

variable "rate_limit_per_5_minutes" {
  type    = number
  default = 3000
}
