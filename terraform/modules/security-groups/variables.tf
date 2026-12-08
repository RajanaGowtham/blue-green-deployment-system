################################################################################
# Security Groups Module - Variables
################################################################################

variable "vpc_id" {
  description = "ID of the VPC where security groups will be created"
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR block of the VPC, used for internal-only security group rules"
  type        = string
}

variable "admin_cidr_block" {
  description = "CIDR block allowed SSH access to the bastion host (e.g., your office IP)"
  type        = string

  validation {
    condition     = can(cidrhost(var.admin_cidr_block, 0))
    error_message = "The admin_cidr_block must be a valid CIDR block."
  }
}

variable "project_name" {
  description = "Name of the project, used for resource naming and tagging"
  type        = string
}

variable "environment" {
  description = "Deployment environment (e.g., dev, staging, prod)"
  type        = string
}

variable "tags" {
  description = "Additional tags to apply to all resources"
  type        = map(string)
  default     = {}
}
