################################################################################
# Security Groups Module - Blue-Green Deployment Platform
#
# Defines security groups for all platform components:
# - ALB/Nginx: Public-facing load balancer
# - Application: Backend services (Django, etc.)
# - Monitoring: Prometheus, Grafana, Node Exporter, cAdvisor, Nagios
# - Bastion: SSH jump host for administrative access
################################################################################

# ---------------------------------------------------------------------------
# ALB / Nginx Security Group
# ---------------------------------------------------------------------------

resource "aws_security_group" "alb" {
  name        = "${var.project_name}-${var.environment}-alb-sg"
  description = "Security group for ALB/Nginx - allows HTTP and HTTPS from the internet"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, {
    Name = "${var.project_name}-${var.environment}-alb-sg"
  })
}

resource "aws_vpc_security_group_ingress_rule" "alb_http" {
  security_group_id = aws_security_group.alb.id
  description       = "Allow HTTP from the internet"
  from_port         = 80
  to_port           = 80
  ip_protocol       = "tcp"
  cidr_ipv4         = "0.0.0.0/0"

  tags = { Name = "alb-http-inbound" }
}

resource "aws_vpc_security_group_ingress_rule" "alb_https" {
  security_group_id = aws_security_group.alb.id
  description       = "Allow HTTPS from the internet"
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
  cidr_ipv4         = "0.0.0.0/0"

  tags = { Name = "alb-https-inbound" }
}

resource "aws_vpc_security_group_egress_rule" "alb_all_outbound" {
  security_group_id = aws_security_group.alb.id
  description       = "Allow all outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"

  tags = { Name = "alb-all-outbound" }
}

# ---------------------------------------------------------------------------
# Application Security Group
# ---------------------------------------------------------------------------

resource "aws_security_group" "app" {
  name        = "${var.project_name}-${var.environment}-app-sg"
  description = "Security group for application servers - allows traffic from ALB and SSH from bastion"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, {
    Name = "${var.project_name}-${var.environment}-app-sg"
  })
}

resource "aws_vpc_security_group_ingress_rule" "app_from_alb" {
  security_group_id            = aws_security_group.app.id
  description                  = "Allow application traffic from ALB (ports 8000-8002)"
  from_port                    = 8000
  to_port                      = 8002
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.alb.id

  tags = { Name = "app-from-alb" }
}

resource "aws_vpc_security_group_ingress_rule" "app_ssh_from_bastion" {
  security_group_id            = aws_security_group.app.id
  description                  = "Allow SSH from bastion host"
  from_port                    = 22
  to_port                      = 22
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.bastion.id

  tags = { Name = "app-ssh-from-bastion" }
}

resource "aws_vpc_security_group_egress_rule" "app_all_outbound" {
  security_group_id = aws_security_group.app.id
  description       = "Allow all outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"

  tags = { Name = "app-all-outbound" }
}

# ---------------------------------------------------------------------------
# Monitoring Security Group
# ---------------------------------------------------------------------------

resource "aws_security_group" "monitoring" {
  name        = "${var.project_name}-${var.environment}-monitoring-sg"
  description = "Security group for monitoring stack - Prometheus, Grafana, Node Exporter, cAdvisor, Nagios"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, {
    Name = "${var.project_name}-${var.environment}-monitoring-sg"
  })
}

resource "aws_vpc_security_group_ingress_rule" "monitoring_prometheus" {
  security_group_id = aws_security_group.monitoring.id
  description       = "Allow Prometheus access from VPC"
  from_port         = 9090
  to_port           = 9090
  ip_protocol       = "tcp"
  cidr_ipv4         = var.vpc_cidr

  tags = { Name = "monitoring-prometheus" }
}

resource "aws_vpc_security_group_ingress_rule" "monitoring_grafana" {
  security_group_id = aws_security_group.monitoring.id
  description       = "Allow Grafana access from VPC"
  from_port         = 3000
  to_port           = 3000
  ip_protocol       = "tcp"
  cidr_ipv4         = var.vpc_cidr

  tags = { Name = "monitoring-grafana" }
}

resource "aws_vpc_security_group_ingress_rule" "monitoring_node_exporter" {
  security_group_id = aws_security_group.monitoring.id
  description       = "Allow Node Exporter access from VPC"
  from_port         = 9100
  to_port           = 9100
  ip_protocol       = "tcp"
  cidr_ipv4         = var.vpc_cidr

  tags = { Name = "monitoring-node-exporter" }
}

resource "aws_vpc_security_group_ingress_rule" "monitoring_cadvisor" {
  security_group_id = aws_security_group.monitoring.id
  description       = "Allow cAdvisor access from VPC"
  from_port         = 8080
  to_port           = 8080
  ip_protocol       = "tcp"
  cidr_ipv4         = var.vpc_cidr

  tags = { Name = "monitoring-cadvisor" }
}

resource "aws_vpc_security_group_ingress_rule" "monitoring_nagios" {
  security_group_id = aws_security_group.monitoring.id
  description       = "Allow Nagios NRPE access from VPC"
  from_port         = 5667
  to_port           = 5667
  ip_protocol       = "tcp"
  cidr_ipv4         = var.vpc_cidr

  tags = { Name = "monitoring-nagios" }
}

resource "aws_vpc_security_group_egress_rule" "monitoring_all_outbound" {
  security_group_id = aws_security_group.monitoring.id
  description       = "Allow all outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"

  tags = { Name = "monitoring-all-outbound" }
}

# ---------------------------------------------------------------------------
# Bastion Security Group
# ---------------------------------------------------------------------------

resource "aws_security_group" "bastion" {
  name        = "${var.project_name}-${var.environment}-bastion-sg"
  description = "Security group for bastion host - allows SSH from admin CIDR"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, {
    Name = "${var.project_name}-${var.environment}-bastion-sg"
  })
}

resource "aws_vpc_security_group_ingress_rule" "bastion_ssh" {
  security_group_id = aws_security_group.bastion.id
  description       = "Allow SSH from admin CIDR block"
  from_port         = 22
  to_port           = 22
  ip_protocol       = "tcp"
  cidr_ipv4         = var.admin_cidr_block

  tags = { Name = "bastion-ssh-inbound" }
}

resource "aws_vpc_security_group_egress_rule" "bastion_all_outbound" {
  security_group_id = aws_security_group.bastion.id
  description       = "Allow all outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"

  tags = { Name = "bastion-all-outbound" }
}
