import pytest

from harness.access_export import export_access_vars
from harness.identity import UserRoster


def test_export_separates_github_com_and_enterprise_usernames_and_roles():
    roster = UserRoster(
        {
            "person@agency.gov": {"gh": "public-user", "ghe": "ghe-user"},
        },
        {
            "engineering": {
                "github_team": "engineering",
                "ghe_team": "engineering",
                "members": {"person@agency.gov": "maintainer"},
            }
        },
    )
    rendered = export_access_vars(
        roster,
        "GSA-TTS",
        "example-owner",
        "https://ghe.example.invalid/api/v3/",
    )
    assert rendered["github_com"]["teams"]["engineering"]["members"] == {
        "public-user": "maintainer"
    }
    assert rendered["github_enterprise"]["teams"]["engineering"]["members"] == {
        "ghe-user": "maintainer"
    }


def test_export_requires_only_the_login_for_each_declared_host():
    roster = UserRoster(
        {"person@agency.gov": {"gh": "public-user"}},
        {
            "public-only": {
                "github_team": "public-only",
                "members": {"person@agency.gov": "member"},
            }
        },
    )
    rendered = export_access_vars(
        roster,
        "GSA-TTS",
        "example-owner",
        None,
    )
    assert rendered["github_com"]["enabled"] is True
    assert rendered["github_enterprise"]["enabled"] is False


def test_export_fails_closed_when_a_declared_host_login_is_missing():
    roster = UserRoster(
        {"person@agency.gov": {"gh": "public-user"}},
        {
            "both-hosts": {
                "github_team": "both-hosts",
                "ghe_team": "both-hosts",
                "members": {"person@agency.gov": "member"},
            }
        },
    )
    with pytest.raises(ValueError, match="has no ghe username"):
        export_access_vars(
            roster,
            "GSA-TTS",
            "example-owner",
            None,
        )


def test_export_fails_closed_when_a_declared_enterprise_team_has_no_endpoint():
    roster = UserRoster(
        {"person@agency.gov": {"ghe": "ghe-user"}},
        {
            "enterprise-only": {
                "ghe_team": "enterprise-only",
                "members": {"person@agency.gov": "member"},
            }
        },
    )
    with pytest.raises(ValueError, match="GITHUB_ENTERPRISE_API_BASE_URL"):
        export_access_vars(roster, "GSA-TTS", "example-owner", None)
