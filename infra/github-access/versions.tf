terraform {
  required_version = ">= 1.10.9"

  required_providers {
    github = {
      source  = "opentofu/github"
      version = "= 6.13.0"
    }
  }
}
