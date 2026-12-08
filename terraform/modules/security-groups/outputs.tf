################################################################################
# Security Groups Module - Outputs
################################################################################

output "alb_security_group_id" {
  description = "ID of the ALB/Nginx security group"
  value       = aws_security_group.alb.id
}

output "app_security_group_id" {
  description = "ID of the application security group"
  value       = aws_security_group.app.id
}

output "monitoring_security_group_id" {
  description = "ID of the monitoring stack security group"
  value       = aws_security_group.monitoring.id
}

output "bastion_security_group_id" {
  description = "ID of the bastion host security group"
  value       = aws_security_group.bastion.id
}
