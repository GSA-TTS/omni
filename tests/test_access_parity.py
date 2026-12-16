import copy
from types import SimpleNamespace

import pytest

from harness.access_parity import export_grants, inventory, read_pages
from harness.identity import UserRoster


def inputs():
    roster = UserRoster(
        {"person@agency.gov": {"gh": "public-user", "ghe": "enterprise-user"}}
    )
    evidence = {
        "source_org": "example-org",
        "teams": [
            {
                "slug": "engineering",
                "members": [{"login": "public-user"}],
                "repositories": [
                    {"full_name": "example-org/source", "role_name": "write"}
                ],
            }
        ],
    }
    scope = {
        "source_org": "example-org",
        "source_teams": ["engineering"],
        "enterprise_org": "example-owner",
        "api_base_url": "https://ghe.example.invalid/api/v3/",
        "repositories": {"example-org/source": "destination"},
        "approved_emails": ["person@agency.gov"],
    }
    return roster, evidence, scope


def test_exports_only_direct_enterprise_grants():
    result = export_grants(*inputs())
    assert result["github_com"]["enabled"] is False
    assert result["github_enterprise"]["teams"] == {}
    assert result["github_enterprise"]["repository_users"] == {
        "destination:enterprise-user": {
            "repository": "destination",
            "username": "enterprise-user",
            "permission": "push",
        }
    }


@pytest.mark.parametrize("role", ["admin", "custom-owner", None])
def test_rejects_admin_custom_and_unknown_roles(role):
    roster, evidence, scope = inputs()
    evidence["teams"][0]["repositories"][0]["role_name"] = role
    with pytest.raises(ValueError, match="unsupported or administrative"):
        export_grants(roster, evidence, scope)


def test_overlapping_teams_choose_highest_standard_permission():
    roster, evidence, scope = inputs()
    other = copy.deepcopy(evidence["teams"][0])
    other["slug"] = "reviewers"
    other["repositories"][0]["role_name"] = "read"
    evidence["teams"].append(other)
    scope["source_teams"].append("reviewers")
    result = export_grants(roster, evidence, scope)
    assert len(result["github_enterprise"]["repository_users"]) == 1
    assert (
        next(iter(result["github_enterprise"]["repository_users"].values()))[
            "permission"
        ]
        == "push"
    )


def test_missing_enterprise_mapping_fails_closed():
    _, evidence, scope = inputs()
    roster = UserRoster({"person@agency.gov": {"gh": "public-user"}})
    with pytest.raises(ValueError, match="valid Enterprise login"):
        export_grants(roster, evidence, scope)


def test_unapproved_source_member_fails_closed():
    roster, evidence, scope = inputs()
    scope["approved_emails"] = []
    with pytest.raises(ValueError, match="explicitly approved"):
        export_grants(roster, evidence, scope)


def test_missing_selected_repository_fails_closed():
    roster, evidence, scope = inputs()
    scope["repositories"]["example-org/missing"] = "missing"
    with pytest.raises(ValueError, match="repository missing"):
        export_grants(roster, evidence, scope)


def test_inventory_reads_all_pages_without_writes(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["timeout"] == 120
        return SimpleNamespace(
            returncode=0, stdout='[[{"login":"one"}],[{"login":"two"}]]'
        )

    monkeypatch.setattr("harness.access_parity.subprocess.run", run)
    assert len(read_pages("orgs/example-org/teams/engineering/members")) == 2
    assert "GET" in calls[0] and "--paginate" in calls[0]
    assert "github.com" in calls[0]


def test_inventory_requires_explicit_scope():
    with pytest.raises(ValueError, match="source teams required"):
        inventory("example-org", [])


def test_inventory_api_failure_is_not_silent(monkeypatch):
    monkeypatch.setattr(
        "harness.access_parity.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1),
    )
    with pytest.raises(ValueError, match="request failed"):
        read_pages("orgs/example-org/teams/engineering/members")
