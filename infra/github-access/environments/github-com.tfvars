# Commit only non-sensitive, plan-safe structure. Populate memberships through
# the ignored access.auto.tfvars.json generated from local users.toml.
github_com = {
  enabled      = false
  organization = ""
  teams        = {}
}

github_enterprise = {
  enabled      = false
  organization = ""
  api_base_url = ""
  teams        = {}
}
