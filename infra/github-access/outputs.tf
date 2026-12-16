output "github_com_team_keys" {
  description = "Managed GitHub.com team keys; no identities are emitted."
  value       = sort(keys(github_team.github_com))
}

output "github_enterprise_team_keys" {
  description = "Managed GitHub Enterprise team keys; no identities are emitted."
  value       = sort(keys(github_team.github_enterprise))
}
