output "region" {
  value = var.region
}

output "api_url" {
  description = "Open this in a browser or use it with curl."
  value       = local.api_url
}

output "alb_dns_name" {
  value = aws_lb.main.dns_name
}

output "ecr_repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "cluster_name" {
  value = aws_ecs_cluster.main.name
}

output "private_subnet_ids" {
  value = aws_subnet.private[*].id
}

output "ecs_security_group_id" {
  value = aws_security_group.app.id
}

output "migrate_task_family" {
  value = aws_ecs_task_definition.migrate.family
}

output "api_service_name" {
  value = "${local.name}-api"
}

output "worker_service_name" {
  value = "${local.name}-worker"
}

output "partner_service_name" {
  value = "${local.name}-partner"
}

output "database_url_secret_arn" {
  value = aws_secretsmanager_secret.database_url.arn
}

output "admin_key_secret_arn" {
  description = "The admin key is here, not in this output. Read it with the AWS CLI."
  value       = aws_secretsmanager_secret.admin_key.arn
}

output "database_endpoint" {
  value = aws_db_instance.main.address
}
