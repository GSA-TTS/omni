variable "github_com" {
  description = "GitHub.com organization and declared team access to manage."
  type = object({
    enabled      = bool
    organization = string
    teams = map(object({
      name        = string
      description = optional(string, "Managed by OpenTofu")
      privacy     = optional(string, "closed")
      members     = map(string)
    }))
  })

  validation {
    condition     = !var.github_com.enabled || length(trimspace(var.github_com.organization)) > 0
    error_message = "github_com.organization must be set when GitHub.com management is enabled."
  }

  validation {
    condition = alltrue(flatten([
      for team in values(var.github_com.teams) : [
        for role in values(team.members) : contains(["member", "maintainer"], role)
      ]
    ]))
    error_message = "GitHub.com team member roles must be member or maintainer."
  }
}

variable "github_enterprise" {
  description = "GitHub Enterprise organization, API endpoint, and declared team access to manage."
  type = object({
    enabled      = bool
    organization = string
    api_base_url = string
    teams = map(object({
      name        = string
      description = optional(string, "Managed by OpenTofu")
      privacy     = optional(string, "closed")
      members     = map(string)
    }))
  })

  validation {
    condition = !var.github_enterprise.enabled || (
      length(trimspace(var.github_enterprise.organization)) > 0 &&
      can(regex("^https://", var.github_enterprise.api_base_url))
    )
    error_message = "github_enterprise.organization and an HTTPS github_enterprise.api_base_url are required when GitHub Enterprise management is enabled."
  }

  validation {
    condition = alltrue(flatten([
      for team in values(var.github_enterprise.teams) : [
        for role in values(team.members) : contains(["member", "maintainer"], role)
      ]
    ]))
    error_message = "GitHub Enterprise team member roles must be member or maintainer."
  }
}
