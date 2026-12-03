variable "name" {
  description = "IAM role name."
  type        = string
}

variable "oidc_provider_arn" {
  type = string
}

variable "oidc_issuer" {
  description = "Issuer without the https:// prefix."
  type        = string
}

variable "namespace" {
  type = string
}

variable "service_account" {
  type = string
}

variable "managed_policy_arns" {
  type    = list(string)
  default = []
}

variable "inline_policy_json" {
  description = "Optional inline policy document."
  type        = string
  default     = null
}

variable "tags" {
  type    = map(string)
  default = {}
}
