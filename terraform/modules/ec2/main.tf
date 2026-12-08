################################################################################
# EC2 Module - Blue-Green Deployment Platform
#
# Provisions an EC2 instance with Docker, docker-compose, and git
# pre-installed via user data. Designed for running containerized
# blue-green deployment workloads.
################################################################################

# ---------------------------------------------------------------------------
# Data Sources
# ---------------------------------------------------------------------------

# Fetch the latest Amazon Linux 2023 AMI
data "aws_ami" "amazon_linux_2023" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-*-x86_64"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }

  filter {
    name   = "root-device-type"
    values = ["ebs"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
}

# ---------------------------------------------------------------------------
# User Data Script
# ---------------------------------------------------------------------------

locals {
  user_data = <<-USERDATA
    #!/bin/bash
    set -euo pipefail

    # Log all output for debugging
    exec > >(tee /var/log/user-data.log) 2>&1
    echo "=== User data script started at $(date) ==="

    # Update system packages
    dnf update -y

    # Install Docker
    dnf install -y docker
    systemctl enable docker
    systemctl start docker

    # Add ec2-user to docker group
    usermod -aG docker ec2-user

    # Install Docker Compose v2 (plugin)
    mkdir -p /usr/local/lib/docker/cli-plugins
    COMPOSE_VERSION=$(curl -s https://api.github.com/repos/docker/compose/releases/latest | grep '"tag_name"' | cut -d'"' -f4)
    curl -SL "https://github.com/docker/compose/releases/download/$${COMPOSE_VERSION}/docker-compose-linux-x86_64" \
      -o /usr/local/lib/docker/cli-plugins/docker-compose
    chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

    # Create symlink for backward compatibility (docker-compose v1 style)
    ln -sf /usr/local/lib/docker/cli-plugins/docker-compose /usr/local/bin/docker-compose

    # Install git
    dnf install -y git

    # Install AWS CLI v2 (already on AL2023, but ensure latest)
    dnf install -y aws-cli

    # Install useful utilities
    dnf install -y jq htop tmux

    # Configure Docker daemon for log rotation
    cat > /etc/docker/daemon.json <<'DOCKER_DAEMON'
    {
      "log-driver": "json-file",
      "log-opts": {
        "max-size": "10m",
        "max-file": "3"
      },
      "storage-driver": "overlay2"
    }
    DOCKER_DAEMON

    # Restart Docker to apply daemon configuration
    systemctl restart docker

    echo "=== User data script completed at $(date) ==="
  USERDATA
}

# ---------------------------------------------------------------------------
# EC2 Instance
# ---------------------------------------------------------------------------

resource "aws_instance" "main" {
  ami                    = data.aws_ami.amazon_linux_2023.id
  instance_type          = var.instance_type
  key_name               = var.key_pair_name
  subnet_id              = var.subnet_id
  vpc_security_group_ids = var.security_group_ids
  iam_instance_profile   = var.iam_instance_profile

  user_data                   = base64encode(local.user_data)
  user_data_replace_on_change = true

  root_block_device {
    volume_size           = 30
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true

    tags = merge(var.tags, {
      Name = "${var.project_name}-${var.environment}-root-volume"
    })
  }

  metadata_options {
    http_tokens                 = "required" # IMDSv2 enforced
    http_endpoint               = "enabled"
    http_put_response_hop_limit = 2
  }

  tags = merge(var.tags, {
    Name = "${var.project_name}-${var.environment}-instance"
  })

  lifecycle {
    ignore_changes = [ami] # Prevent forced replacement on AMI updates
  }
}
