variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "cluster_name" {
  description = "EKS cluster name, used for the subnet discovery tags."
  type        = string
}

variable "cidr" {
  description = "VPC CIDR block."
  type        = string
  default     = "10.20.0.0/16"
}

variable "azs" {
  description = "Exactly three availability zones."
  type        = list(string)

  validation {
    condition     = length(var.azs) == 3
    error_message = "This design spreads one node per zone, so exactly three zones are required."
  }
}

variable "single_nat_gateway" {
  description = "One shared NAT gateway (cheaper, staging) instead of one per zone (production)."
  type        = bool
  default     = false
}

variable "tags" {
  type    = map(string)
  default = {}
}
