from pathlib import Path

from harness.identity import UserRoster

# Placeholder identities only -- real team data lives in gitignored
# users.toml, never in the repo (phishing concern).
_ROSTER = UserRoster(
    {
        "dev.user@agency.gov": {
            "gh": "gh-login",
            "ghe": "ghes-login",
            "gitlab": "gitlab-login",
        }
    }
)


def test_username_for_target_per_host():
    assert (
        _ROSTER.username_for_target("gh-enterprise", "dev.user@agency.gov")
        == "ghes-login"
    )
    assert _ROSTER.username_for_target("gh-tts", "dev.user@agency.gov") == "gh-login"
    assert _ROSTER.username_for_target("gl-cg", "dev.user@agency.gov") == "gitlab-login"


def test_lookup_is_case_insensitive_on_email():
    assert _ROSTER.username_for_target("gh-tts", "Dev.User@AGENCY.gov") == "gh-login"


def test_unmapped_email_returns_none():
    assert _ROSTER.username_for_target("gh-tts", "nobody@agency.gov") is None


def test_reverse_lookup():
    assert (
        _ROSTER.email_for_username("gh-enterprise", "ghes-login")
        == "dev.user@agency.gov"
    )


def test_translate_across_hosts():
    # GitHub Enterprise username -> github.com username for the same person.
    assert _ROSTER.translate("gh-enterprise", "gh-tts", "ghes-login") == "gh-login"


def test_resolve_assignee_email_maps():
    assert _ROSTER.resolve_assignee("gh-tts", "dev.user@agency.gov") == "gh-login"


def test_resolve_assignee_username_passthrough():
    assert _ROSTER.resolve_assignee("gh-tts", "someuser") == "someuser"


def test_resolve_assignee_unmapped_email_is_none():
    assert _ROSTER.resolve_assignee("gh-tts", "nobody@agency.gov") is None


def test_resolve_issue_user_keeps_current_identity_and_jira_email():
    assert _ROSTER.resolve_issue_user("gh-tts", "@me") == "@me"
    assert (
        _ROSTER.resolve_issue_user("jira-mod", "dev.user@agency.gov")
        == "dev.user@agency.gov"
    )


def test_resolve_issue_user_maps_email_for_host():
    assert (
        _ROSTER.resolve_issue_user("gh-enterprise", "dev.user@agency.gov")
        == "ghes-login"
    )


def test_github_login_to_jira_email_covers_both_hosts():
    mapping = _ROSTER.github_login_to_jira_email()
    assert mapping["gh-login"] == "dev.user@agency.gov"
    assert mapping["ghes-login"] == "dev.user@agency.gov"


def test_team_members_resolve_email_keyed_roles_per_github_host():
    roster = UserRoster(
        {
            "dev.user@agency.gov": {"gh": "public-login", "ghe": "ghe-user"},
            "member.user@agency.gov": {"gh": "member-login", "ghe": "member-ghe"},
        },
        {
            "engineering": {
                "members": {
                    "dev.user@agency.gov": "maintainer",
                    "member.user@agency.gov": "member",
                }
            }
        },
    )
    assert roster.team_members_for_target("engineering", "gh-tts") == {
        "public-login": "maintainer",
        "member-login": "member",
    }
    assert roster.team_members_for_target("engineering", "gh-enterprise") == {
        "ghe-user": "maintainer",
        "member-ghe": "member",
    }


def test_team_members_fail_closed_when_target_login_is_missing():
    roster = UserRoster(
        {"dev.user@agency.gov": {"gh": "public-login"}},
        {"engineering": {"members": {"dev.user@agency.gov": "member"}}},
    )
    try:
        roster.team_members_for_target("engineering", "gh-enterprise")
    except ValueError as exc:
        assert "has no ghe username" in str(exc)
    else:
        raise AssertionError("expected a missing target-host login to fail closed")


def test_load_reads_example_roster():
    # The committed template uses placeholders; the real file is gitignored.
    path = Path(__file__).resolve().parent.parent / "users.toml.example"
    loaded = UserRoster.load(path)
    assert loaded.username_for_target("gh-tts", "person.one@agency.gov") == "gh-login-1"


def test_load_missing_file_is_empty():
    loaded = UserRoster.load(Path("/nonexistent/users.toml"))
    assert loaded.username_for_target("gh-tts", "person.one@agency.gov") is None
