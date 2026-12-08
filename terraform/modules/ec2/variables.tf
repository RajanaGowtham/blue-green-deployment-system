################################################################################
# EC2 Module - Variables
################################################################################

variable "instance_type" {
  description = "EC2 instance type for the deployment server"
  type        = string
  default     = "t3.medium"

  validation {
    condition     = can(regex("^t[23]\\.", var.instance_type)) || can(regex("^m[5-7]\\.", var.instance_type))
    error_message = "Instance type must be a t2, t3, or m5/m6/m7 family instance."
  }
}

variable "key_pair_name" {
  description = "Name of an existing EC2 key pair for SSH access"
  type        = string
}

variable "subnet_id" {
  description = "ID of the subnet to launch the instance in"
  type        = string
}

variable "security_group_ids" {
  description = "List of security group IDs to attach to the instance"
  type        = list(string)
}

variable "iam_instance_profile" {
  description = "Name of the IAM instance profile to attach (for ECR, CloudWatch, SSM access)"
  type        = string
  default     = null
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
