output "github_com_team_keys" {
  description = "Managed GitHub.com team keys; no identities are emitted."
  value       = sort(keys(github_team.github_com))
}

output "github_com_membership_count" {
  description = "Count of managed GitHub.com organization memberships; no identities are emitted."
  value       = length(github_membership.github_com)
}

output "github_enterprise_team_keys" {
  description = "Managed GitHub Enterprise team keys; no identities are emitted."
  value       = sort(keys(github_team.github_enterprise))
}

output "github_enterprise_membership_count" {
  description = "Count of managed GitHub Enterprise organization memberships; no identities are emitted."
  value       = length(github_membership.github_enterprise)
}
