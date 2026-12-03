variable "cluster_name" {
  type = string
}

variable "kubernetes_version" {
  type    = string
  default = "1.31"
}

variable "private_subnet_ids" {
  description = "One private subnet per zone. Nodes are spread across them."
  type        = list(string)
}

variable "public_access_cidrs" {
  description = "CIDRs allowed to reach the Kubernetes API endpoint."
  type        = list(string)
}

variable "node_instance_types" {
  type    = list(string)
  default = ["m6i.large"]
}

variable "node_min" {
  type    = number
  default = 3
}

variable "node_desired" {
  type    = number
  default = 3
}

variable "node_max" {
  description = "Raise this to add capacity. Nothing else has to change."
  type        = number
  default     = 6
}

variable "tags" {
  type    = map(string)
  default = {}
}
