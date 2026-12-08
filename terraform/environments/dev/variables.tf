################################################################################
# Dev Environment - Variables
################################################################################

variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Name of the project, used for resource naming and tagging"
  type        = string
  default     = "cloud-release-platform"
}

variable "environment" {
  description = "Deployment environment"
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "Environment must be one of: dev, staging, prod."
  }
}

variable "key_pair_name" {
  description = "Name of an existing EC2 key pair for SSH access to instances"
  type        = string
}

variable "admin_cidr_block" {
  description = "CIDR block allowed SSH access to the bastion host (e.g., '203.0.113.10/32' for a single IP)"
  type        = string
  default     = "0.0.0.0/0"

  validation {
    condition     = can(cidrhost(var.admin_cidr_block, 0))
    error_message = "The admin_cidr_block must be a valid CIDR block."
  }
}

variable "instance_type" {
  description = "EC2 instance type for the deployment server"
  type        = string
  default     = "t3.medium"
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
  default     = "10.0.0.0/16"
}
