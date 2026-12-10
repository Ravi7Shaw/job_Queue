data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  name  = "${var.project}-${var.environment}"
  azs   = slice(data.aws_availability_zones.available.names, 0, 2)
  image = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"

  # Non-secret settings shared by every application container.
  app_env = [
    { name = "LEASE_SECONDS", value = "30" },
    { name = "HEARTBEAT_SECONDS", value = "10" },
    { name = "SHUTDOWN_GRACE_SECONDS", value = "30" },
    { name = "PARTNER_URL", value = "http://partner.${var.project}.internal:8001" },
  ]

  api_url = var.certificate_arn == null ? "http://${aws_lb.main.dns_name}" : "https://${aws_lb.main.dns_name}"
}

# A random password for the database and a random admin key. Both are stored in
# Secrets Manager. Neither is written to the repository or printed by Terraform.
resource "random_password" "db" {
  length  = 40
  special = false
}

resource "random_password" "admin" {
  length  = 48
  special = false
}
