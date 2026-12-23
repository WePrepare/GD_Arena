output "vpc_id" {
  value = aws_vpc.this.id
}

output "public_subnets" {
  value = aws_subnet.public[*].id
}

output "private_subnets" {
  value = aws_subnet.private[*].id
}

output "sg" {
  value = {
    app   = aws_security_group.app.id
    media = aws_security_group.media.id
    db    = aws_security_group.db.id
    redis = aws_security_group.redis.id
  }
}

output "zone_id" {
  value = data.aws_route53_zone.this.zone_id
}

output "certificate_arn" {
  value = aws_acm_certificate_validation.this.certificate_arn
}

output "listener_arn" {
  value = aws_lb_listener.https.arn
}

output "alb_dns_name" {
  value = aws_lb.this.dns_name
}

output "alb_zone_id" {
  value = aws_lb.this.zone_id
}

output "alb_arn_suffix" {
  value = aws_lb.this.arn_suffix
}
