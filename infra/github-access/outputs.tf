output "github_com_team_keys" {
  description = "Managed GitHub.com team keys; no identities are emitted."
  value       = sort(keys(github_team.github_com))
}

output "github_enterprise_repository_grant_count" {
  description = "Number of individually managed Enterprise repository grants."
  value       = length(github_repository_collaborator.github_enterprise)
}
