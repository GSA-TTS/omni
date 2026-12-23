locals {
  github_com_memberships_org        = var.github_com.enabled ? var.github_com.memberships : {}
  github_enterprise_memberships_org = var.github_enterprise.enabled ? var.github_enterprise.memberships : {}
  github_com_teams                  = var.github_com.enabled ? var.github_com.teams : {}
  github_enterprise_teams           = var.github_enterprise.enabled ? var.github_enterprise.teams : {}

  github_com_memberships = {
    for membership in flatten([
      for team_key, team in local.github_com_teams : [
        for username, role in team.members : {
          key      = "${team_key}:${username}"
          team_key = team_key
          username = username
          role     = role
        }
      ]
    ]) : membership.key => membership
  }

  github_enterprise_memberships = {
    for membership in flatten([
      for team_key, team in local.github_enterprise_teams : [
        for username, role in team.members : {
          key      = "${team_key}:${username}"
          team_key = team_key
          username = username
          role     = role
        }
      ]
    ]) : membership.key => membership
  }
}

resource "github_membership" "github_com" {
  provider = github.github_com
  for_each = local.github_com_memberships_org
  username = each.key
  role     = each.value
}

resource "github_team" "github_com" {
  provider       = github.github_com
  for_each       = local.github_com_teams
  name           = each.value.name
  description    = each.value.description
  privacy        = each.value.privacy
  parent_team_id = each.value.parent_team_id

  lifecycle {
    # notification_setting is not modeled in the catalog yet; ignore it so
    # imported teams keep their live setting instead of the provider default.
    ignore_changes = [notification_setting]
  }
}

resource "github_team_membership" "github_com" {
  provider = github.github_com
  for_each = local.github_com_memberships
  team_id  = github_team.github_com[each.value.team_key].id
  username = each.value.username
  role     = each.value.role
}

resource "github_membership" "github_enterprise" {
  provider = github.github_enterprise
  for_each = local.github_enterprise_memberships_org
  username = each.key
  role     = each.value
}

resource "github_team" "github_enterprise" {
  provider       = github.github_enterprise
  for_each       = local.github_enterprise_teams
  name           = each.value.name
  description    = each.value.description
  privacy        = each.value.privacy
  parent_team_id = each.value.parent_team_id

  lifecycle {
    # notification_setting is not modeled in the catalog yet; ignore it so
    # imported teams keep their live setting instead of the provider default.
    ignore_changes = [notification_setting]
  }
}

resource "github_team_membership" "github_enterprise" {
  provider = github.github_enterprise
  for_each = local.github_enterprise_memberships
  team_id  = github_team.github_enterprise[each.value.team_key].id
  username = each.value.username
  role     = each.value.role
}
