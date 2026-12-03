variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "name" {
  description = "Prefix for every resource, and the cluster name."
  type        = string
  default     = "ha-lab"
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "single_nat_gateway" {
  description = "true: one shared NAT gateway (cheaper). false: one per zone."
  type        = bool
  default     = true
}

variable "api_access_cidrs" {
  description = "CIDRs allowed to reach the Kubernetes API."
  type        = list(string)
}

variable "node_instance_types" {
  type    = list(string)
  default = ["t3.large"]
}

variable "node_max" {
  description = "Raise to add capacity. Nothing else has to change."
  type        = number
  default     = 6
}
