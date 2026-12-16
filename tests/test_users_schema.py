import tomllib
from pathlib import Path

import pytest

from harness.identity import UserRoster, _validate_users
from harness.resources import resource_text

_EXAMPLE = Path(__file__).resolve().parent.parent / "users.toml.example"


def test_example_roster_validates_and_loads():
    roster = UserRoster.load(_EXAMPLE)  # validate=True by default
    assert roster.username_for_target("gh-tts", "person.one@agency.gov") == "gh-login-1"


def test_roster_assets_are_available_as_runtime_resources():
    assert "[users." in resource_text("users.toml.example")
    assert '"groups"' in resource_text("schema/users.schema.json")


def test_valid_roster_passes():
    data = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\nhelix = "a_h"\ngitlab = "a_gl"\n'
    )
    _validate_users(data, _EXAMPLE)  # must not exit


def test_unknown_host_field_rejected():
    data = tomllib.loads('[users."a@agency.gov"]\ngh = "a"\nslack = "nope"\n')
    with pytest.raises(SystemExit, match="users.toml invalid"):
        _validate_users(data, _EXAMPLE)


def test_non_string_username_rejected():
    data = tomllib.loads('[users."a@agency.gov"]\ngh = 123\n')
    with pytest.raises(SystemExit, match="users.toml invalid"):
        _validate_users(data, _EXAMPLE)


def test_empty_username_placeholder_allowed():
    data = tomllib.loads('[users."a@agency.gov"]\ngh = "a"\nhelix = ""\n')
    _validate_users(data, _EXAMPLE)


def test_empty_entry_rejected():
    data = tomllib.loads('[users."a@agency.gov"]\n')
    with pytest.raises(SystemExit, match="users.toml invalid"):
        _validate_users(data, _EXAMPLE)


def test_group_with_known_members_passes():
    data = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\n'
        '[groups."example-team"]\nmembers = ["a@agency.gov"]\n'
        'github_org = "example-org"\ngithub_team = "example-team"\n'
    )
    _validate_users(data, _EXAMPLE)


def test_group_with_unknown_member_rejected():
    data = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\n'
        '[groups."example-team"]\nmembers = ["missing@agency.gov"]\n'
    )
    with pytest.raises(SystemExit, match="references unknown users"):
        _validate_users(data, _EXAMPLE)


def test_role_aware_team_with_known_members_passes():
    data = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\nhelix = "a_h"\n'
        '[teams."engineering"]\ngithub_org = "example-org"\ngithub_team = "engineering"\n'
        '[teams."engineering".members]\n"a@agency.gov" = "maintainer"\n'
    )
    _validate_users(data, _EXAMPLE)


def test_role_aware_team_rejects_unknown_members_and_invalid_roles():
    unknown = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\n'
        '[teams."engineering".members]\n"missing@agency.gov" = "member"\n'
    )
    with pytest.raises(SystemExit, match="team 'engineering' references unknown users"):
        _validate_users(unknown, _EXAMPLE)

    invalid_role = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\n'
        '[teams."engineering".members]\n"a@agency.gov" = "admin"\n'
    )
    with pytest.raises(SystemExit, match="users.toml invalid"):
        _validate_users(invalid_role, _EXAMPLE)


def test_group_slug_must_be_stable_kebab_case():
    data = tomllib.loads(
        '[users."a@agency.gov"]\ngh = "a"\n'
        '[groups."Example Team"]\nmembers = ["a@agency.gov"]\n'
    )
    with pytest.raises(SystemExit, match="users.toml invalid"):
        _validate_users(data, _EXAMPLE)
