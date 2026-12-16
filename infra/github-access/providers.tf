# Credentials are injected only through the standard provider environment
# variables. Do not add tokens, app private keys, or endpoints to tfvars.
provider "github" {
  alias = "github_com"
  owner = var.github_com.organization
}

provider "github" {
  alias    = "github_enterprise"
  owner    = var.github_enterprise.organization
  base_url = var.github_enterprise.api_base_url
}
