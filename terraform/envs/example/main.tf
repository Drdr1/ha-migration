# Example environment: a three-zone VPC and an EKS cluster with one node
# per zone. This is the skeleton only. Workloads, ingress, database
# backups and the production environment are outside this lab.

terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }

  # Remote state with locking. Bucket and region are passed at init time:
  #   terraform init -backend-config=backend.hcl
  backend "s3" {
    key            = "example/platform.tfstate"
    dynamodb_table = "terraform-locks"
    encrypt        = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = "ha-migration"
      ManagedBy = "terraform"
    }
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

module "network" {
  source = "../../modules/network"

  name               = var.name
  cluster_name       = var.name
  cidr               = var.vpc_cidr
  azs                = slice(data.aws_availability_zones.available.names, 0, 3)
  single_nat_gateway = var.single_nat_gateway
}

module "eks" {
  source = "../../modules/eks"

  cluster_name        = var.name
  private_subnet_ids  = module.network.private_subnet_ids
  public_access_cidrs = var.api_access_cidrs
  node_instance_types = var.node_instance_types
  node_max            = var.node_max
}

# Pattern for giving one workload its own AWS permissions with no stored
# keys. Shown here for a service account named "push-worker".
module "push_worker_role" {
  source = "../../modules/irsa"

  name              = "${var.name}-push-worker"
  oidc_provider_arn = module.eks.oidc_provider_arn
  oidc_issuer       = module.eks.oidc_issuer
  namespace         = "app"
  service_account   = "push-worker"
}
