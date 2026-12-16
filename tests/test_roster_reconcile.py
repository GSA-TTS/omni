import tomllib

import pytest

from harness.roster_reconcile import reconcile


def test_reconcile_preserves_logins_removes_departure_and_leaves_new_mapping_blank():
    text = """[groups]
legacy = [{}]
active = ["departed@gsa.gov", "retained@gsa.gov"]
[users."departed@gsa.gov"]
gh = "old-user"
helix = ""
[users."retained@gsa.gov"]
gh = "public-user"
helix = "enterprise-user"
"""
    result = tomllib.loads(reconcile(text, {"departed@gsa.gov"}, {"new@gsa.gov"}))
    assert set(result["users"]) == {"retained@gsa.gov", "new@gsa.gov"}
    assert result["users"]["retained@gsa.gov"]["ghe"] == "enterprise-user"
    assert result["users"]["new@gsa.gov"]["ghe"] == ""
    assert result["groups"] == {"active": {"members": ["retained@gsa.gov"]}}


def test_reconcile_rejects_ambiguous_group_members():
    with pytest.raises(ValueError, match="unsupported group member"):
        reconcile('[groups]\nx = [{unknown = "value"}]', set(), set())


def test_reconcile_handles_trailing_legacy_empty_group_tables():
    result = reconcile(
        '[users."retained@gsa.gov"]\ngh = "user"\n[[groups.legacy]]\n', set(), set()
    )
    assert tomllib.loads(result)["groups"] == {}
