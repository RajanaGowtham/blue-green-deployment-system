################################################################################
# Dev Environment - Backend Configuration
#
# INSTRUCTIONS FOR BOOTSTRAPPING REMOTE STATE:
#
# 1. First, run the bootstrap configuration to create the S3 bucket
#    and DynamoDB table:
#
#      cd ../../bootstrap
#      terraform init
#      terraform apply
#
# 2. Then uncomment the backend block below and run:
#
#      terraform init -migrate-state
#
#    This will migrate your local state to the S3 backend.
#
# 3. After migration, all team members can use the same remote state.
################################################################################

# Uncomment after creating the S3 bucket and DynamoDB table
# terraform {
#   backend "s3" {
#     bucket         = "cloud-release-platform-tfstate"
#     key            = "dev/terraform.tfstate"
#     region         = "us-east-1"
#     dynamodb_table = "terraform-state-lock"
#     encrypt        = true
#   }
# }
