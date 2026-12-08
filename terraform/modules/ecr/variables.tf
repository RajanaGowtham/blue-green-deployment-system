################################################################################
# ECR Module - Variables
################################################################################

variable "repository_name" {
  description = "Name of the ECR repository"
  type        = string
  default     = "cloud-release-platform"
}

variable "max_image_count" {
  description = "Maximum number of images to retain in the repository"
  type        = number
  default     = 10

  validation {
    condition     = var.max_image_count >= 1 && var.max_image_count <= 1000
    error_message = "max_image_count must be between 1 and 1000."
  }
}

variable "force_delete" {
  description = "Whether to force-delete the repository even if it contains images"
  type        = bool
  default     = false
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
