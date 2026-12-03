output "cluster_name" {
  value = module.eks.cluster_name
}

output "cluster_endpoint" {
  value = module.eks.cluster_endpoint
}

output "push_worker_role_arn" {
  value = module.push_worker_role.role_arn
}
