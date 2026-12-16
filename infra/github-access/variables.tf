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
  description = "GitHub Enterprise direct repository-user access; teams are prohibited."
  type = object({
    enabled      = bool
    organization = string
    api_base_url = string
    repository_users = optional(map(object({
      repository = string
      username   = string
      permission = string
    })), {})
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
    condition = length(var.github_enterprise.teams) == 0 && alltrue([
      for grant in values(var.github_enterprise.repository_users) :
      contains(["pull", "triage", "push", "maintain"], grant.permission)
    ])
    error_message = "Enterprise teams and administrative/custom repository roles are prohibited."
  }
}
