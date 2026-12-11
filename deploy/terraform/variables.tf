variable "project" {
  type        = string
  default     = "jobqueue"
  description = "Short name used in resource names."
}

variable "environment" {
  type        = string
  default     = "demo"
  description = "Environment name, for example demo, staging or prod."

  validation {
    condition     = can(regex("^[a-z0-9-]{2,12}$", var.environment))
    error_message = "environment must be 2 to 12 lowercase letters, digits or hyphens."
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "single_nat_gateway" {
  type        = bool
  default     = true
  description = "One NAT gateway (cheaper, less resilient). Set false for one per availability zone."
}

variable "db_engine_version" {
  type        = string
  default     = "15"
  description = "PostgreSQL major version. Pin a full minor version (for example 15.x) for production."
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_multi_az" {
  type    = bool
  default = false
}

# Days of automated backups. Free plan accounts are limited to 1 day. Production uses 7.
variable "db_backup_retention_days" {
  type    = number
  default = 1
}

variable "db_deletion_protection" {
  type    = bool
  default = false
}

variable "db_skip_final_snapshot" {
  type        = bool
  default     = true
  description = "Demo default. Set false for any data you need to keep."
}

variable "secret_recovery_window_days" {
  type        = number
  default     = 0
  description = "0 lets a destroyed secret be recreated at once. Use 7 or more in production."
}

variable "ecr_force_delete" {
  type        = bool
  default     = true
  description = "Allow terraform destroy to delete the image repository with images in it."
}

variable "alb_deletion_protection" {
  type    = bool
  default = false
}

variable "image_tag" {
  type        = string
  default     = "bootstrap"
  description = "Image tag to deploy. Set by the Ansible playbook on each release."
}

variable "deploy_services" {
  type        = bool
  default     = false
  description = "false: build the infrastructure only. true: start the ECS services."
}

variable "api_desired_count" {
  type    = number
  default = 2
}

variable "worker_desired_count" {
  type    = number
  default = 2
}

variable "worker_max_count" {
  type    = number
  default = 4
}

variable "partner_fail_rate" {
  type        = string
  default     = "0"
  description = "Failure injection for the mock partner, 0 to 1."
}

variable "partner_drop_rate" {
  type        = string
  default     = "0"
  description = "Lost-response injection for the mock partner, 0 to 1."
}

variable "ingress_cidrs" {
  type        = list(string)
  default     = ["0.0.0.0/0"]
  description = "Who may reach the load balancer."
}

variable "certificate_arn" {
  type        = string
  default     = null
  description = "ACM certificate for HTTPS. null means HTTP only."
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "alert_email" {
  type        = string
  default     = null
  description = "Optional. Alarm emails go here after you confirm the subscription."
}
