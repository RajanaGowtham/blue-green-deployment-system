################################################################################
# Dev Environment - Main Configuration
#
# Orchestrates all infrastructure modules for the dev environment of the
# Blue-Green Deployment Platform.
################################################################################

locals {
  common_tags = {
    Project     = var.project_name
    Environment = var.environment
  }
}

# ---------------------------------------------------------------------------
# Networking
# ---------------------------------------------------------------------------

module "vpc" {
  source = "../../modules/vpc"

  vpc_cidr     = var.vpc_cidr
  project_name = var.project_name
  environment  = var.environment
  tags         = local.common_tags
}

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

module "security_groups" {
  source = "../../modules/security-groups"

  vpc_id           = module.vpc.vpc_id
  vpc_cidr         = module.vpc.vpc_cidr_block
  admin_cidr_block = var.admin_cidr_block
  project_name     = var.project_name
  environment      = var.environment
  tags             = local.common_tags
}

# ---------------------------------------------------------------------------
# IAM
# ---------------------------------------------------------------------------

module "iam" {
  source = "../../modules/iam"

  project_name = var.project_name
  environment  = var.environment
  tags         = local.common_tags
}

# ---------------------------------------------------------------------------
# Container Registry
# ---------------------------------------------------------------------------

module "ecr" {
  source = "../../modules/ecr"

  repository_name = var.project_name
  max_image_count = 10
  force_delete    = true # Safe for dev environment
  project_name    = var.project_name
  environment     = var.environment
  tags            = local.common_tags
}

# ---------------------------------------------------------------------------
# Compute - Application Server
# ---------------------------------------------------------------------------

module "ec2_app" {
  source = "../../modules/ec2"

  instance_type        = var.instance_type
  key_pair_name        = var.key_pair_name
  subnet_id            = module.vpc.public_subnet_ids[0]
  iam_instance_profile = module.iam.instance_profile_name

  security_group_ids = [
    module.security_groups.app_security_group_id,
    module.security_groups.monitoring_security_group_id,
    module.security_groups.alb_security_group_id,
  ]

  project_name = var.project_name
  environment  = var.environment
  tags         = local.common_tags
}
