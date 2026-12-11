output "url" {
  value = "wss://rtc.${var.domain}"
}

output "asg_name" {
  value = aws_autoscaling_group.node.name
}
