output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "log_groups" {
  value = { for k, g in aws_cloudwatch_log_group.task : k => g.name }
}
