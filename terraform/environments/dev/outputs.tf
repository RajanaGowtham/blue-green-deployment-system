################################################################################
# Dev Environment - Outputs
################################################################################

# ---------------------------------------------------------------------------
# Compute
# ---------------------------------------------------------------------------

output "instance_public_ip" {
  description = "Public IP address of the application server"
  value       = module.ec2_app.public_ip
}

output "instance_private_ip" {
  description = "Private IP address of the application server"
  value       = module.ec2_app.private_ip
}

output "instance_id" {
  description = "ID of the application EC2 instance"
  value       = module.ec2_app.instance_id
}

# ---------------------------------------------------------------------------
# Container Registry
# ---------------------------------------------------------------------------

output "ecr_repository_url" {
  description = "URL of the ECR repository for Docker images"
  value       = module.ecr.repository_url
}

output "ecr_repository_arn" {
  description = "ARN of the ECR repository"
  value       = module.ecr.repository_arn
}

# ---------------------------------------------------------------------------
# Networking
# ---------------------------------------------------------------------------

output "vpc_id" {
  description = "ID of the VPC"
  value       = module.vpc.vpc_id
}

output "public_subnet_ids" {
  description = "List of public subnet IDs"
  value       = module.vpc.public_subnet_ids
}

output "private_subnet_ids" {
  description = "List of private subnet IDs"
  value       = module.vpc.private_subnet_ids
}

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

output "alb_security_group_id" {
  description = "ID of the ALB security group"
  value       = module.security_groups.alb_security_group_id
}

output "app_security_group_id" {
  description = "ID of the application security group"
  value       = module.security_groups.app_security_group_id
}

output "monitoring_security_group_id" {
  description = "ID of the monitoring security group"
  value       = module.security_groups.monitoring_security_group_id
}

# ---------------------------------------------------------------------------
# IAM
# ---------------------------------------------------------------------------

output "iam_instance_profile_name" {
  description = "Name of the IAM instance profile"
  value       = module.iam.instance_profile_name
}

output "iam_role_arn" {
  description = "ARN of the EC2 IAM role"
  value       = module.iam.role_arn
}

# ---------------------------------------------------------------------------
# Connection Info
# ---------------------------------------------------------------------------

output "ssh_connection_command" {
  description = "SSH command to connect to the application server"
  value       = "ssh -i ~/.ssh/${var.key_pair_name}.pem ec2-user@${module.ec2_app.public_ip}"
}

output "ssm_connection_command" {
  description = "SSM Session Manager command to connect (no SSH key needed)"
  value       = "aws ssm start-session --target ${module.ec2_app.instance_id} --region ${var.aws_region}"
}
