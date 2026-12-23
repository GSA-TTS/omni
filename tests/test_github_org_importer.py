"""Tests for cache-aware GitHub organization importer and OpenTofu artifact renderer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness.github_org_importer import (
    CuratedCatalog,
    DiscoveredTeam,
    curate_org_catalog,
    discover_github_org,
    load_curated_catalog,
    reconcile_f2_org_chart,
    render_opentofu_artifacts,
    write_curated_catalog,
)


class _StubGraphQLClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def graphql(
        self, query: str, variables: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((query, variables))
        v = variables or {}
        if "OrgMembers" in query:
            if v.get("cursor") is None:
                return {
                    "data": {
                        "organization": {
                            "login": "GSA-TTS",
                            "membersWithRole": {
                                "edges": [
                                    {
                                        "role": "ADMIN",
                                        "node": {
                                            "login": "admin-user",
                                            "databaseId": 1,
                                        },
                                    },
                                    {
                                        "role": "MEMBER",
                                        "node": {"login": "dev-user", "databaseId": 2},
                                    },
                                ],
                                "pageInfo": {
                                    "hasNextPage": True,
                                    "endCursor": "m-cur-1",
                                },
                            },
                        }
                    }
                }
            return {
                "data": {
                    "organization": {
                        "login": "GSA-TTS",
                        "membersWithRole": {
                            "edges": [
                                {
                                    "role": "MEMBER",
                                    "node": {"login": "orphan-user", "databaseId": 3},
                                }
                            ],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        },
                    }
                }
            }

        if "OrgTeams" in query:
            return {
                "data": {
                    "organization": {
                        "teams": {
                            "nodes": [
                                {
                                    "slug": "tts-admins",
                                    "databaseId": 1001,
                                    "name": "TTS Admins",
                                    "description": "Organization administrators",
                                    "privacy": "VISIBLE",
                                    "parentTeam": None,
                                    "members": {
                                        "edges": [
                                            {
                                                "role": "MAINTAINER",
                                                "node": {"login": "admin-user"},
                                            }
                                        ],
                                        "pageInfo": {
                                            "hasNextPage": False,
                                            "endCursor": None,
                                        },
                                    },
                                },
                                {
                                    "slug": "cloud-gov",
                                    "databaseId": 1002,
                                    "name": "cloud.gov",
                                    "description": "cloud.gov platform team",
                                    "privacy": "SECRET",
                                    "parentTeam": {
                                        "slug": "tts-admins",
                                        "databaseId": 1001,
                                    },
                                    "members": {
                                        "edges": [
                                            {
                                                "role": "MAINTAINER",
                                                "node": {"login": "admin-user"},
                                            }
                                        ],
                                        "pageInfo": {
                                            "hasNextPage": True,
                                            "endCursor": "tm-cur-1",
                                        },
                                    },
                                },
                            ],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        }
                    }
                }
            }

        if "TeamMembers" in query:
            return {
                "data": {
                    "organization": {
                        "team": {
                            "members": {
                                "edges": [
                                    {
                                        "role": "MEMBER",
                                        "node": {"login": "dev-user"},
                                    }
                                ],
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                            }
                        }
                    }
                }
            }

        raise AssertionError(f"Unexpected query: {query}")


def test_discover_curate_and_render_opentofu_pipeline(tmp_path: Path) -> None:
    stub = _StubGraphQLClient()
    discovered = discover_github_org(stub, "GSA-TTS")

    assert discovered.organization == "GSA-TTS"
    assert discovered.members == {
        "admin-user": "admin",
        "dev-user": "member",
        "orphan-user": "member",
    }
    assert set(discovered.teams) == {"cloud-gov", "tts-admins"}
    assert discovered.teams["cloud-gov"].privacy == "secret"
    assert discovered.teams["cloud-gov"].parent_slug == "tts-admins"
    assert discovered.teams["cloud-gov"].members == {
        "admin-user": "maintainer",
        "dev-user": "member",
    }
    # 2 org-member pages + 1 org-teams page + 1 overflow team-members page = 4 calls total
    assert len(stub.calls) == 4

    catalog = curate_org_catalog(discovered)
    assert catalog.unassigned_org_members == ["orphan-user"]
    assert catalog.external_team_members == []

    catalog_dir = tmp_path / "catalog" / "gsa-tts"
    written = write_curated_catalog(catalog, catalog_dir)
    assert written["org"].is_file()
    assert written["teams"].is_file()

    reloaded = load_curated_catalog(catalog_dir)
    assert reloaded == catalog

    tofu_dir = tmp_path / "infra" / "github-org"
    artifacts = render_opentofu_artifacts(reloaded, tofu_dir)
    tfvars = json.loads(artifacts["tfvars"].read_text(encoding="utf-8"))
    imports = json.loads(artifacts["imports"].read_text(encoding="utf-8"))

    assert tfvars["github_com"]["enabled"] is True
    assert tfvars["github_com"]["organization"] == "GSA-TTS"
    assert tfvars["github_com"]["memberships"]["admin-user"] == "admin"
    assert tfvars["github_com"]["teams"]["cloud-gov"]["parent_team_id"] == "1001"

    import_targets = {entry["to"]: entry["id"] for entry in imports["import"]}
    assert (
        import_targets[
            'module.github_access.github_membership.github_com["admin-user"]'
        ]
        == "GSA-TTS:admin-user"
    )
    assert (
        import_targets['module.github_access.github_team.github_com["cloud-gov"]']
        == "1002"
    )
    assert (
        import_targets[
            'module.github_access.github_team_membership.github_com["cloud-gov:dev-user"]'
        ]
        == "1002:dev-user"
    )


def test_reconcile_f2_org_chart_migrates_q2_and_adds_new_f2_units(
    tmp_path: Path,
) -> None:
    # Synthetic, self-contained F2 chart (shape matches the admins-github catalog).
    f2_chart = tmp_path / "f2-org-chart.json"
    f2_chart.write_text(
        json.dumps(
            {
                "root_org_symbol": "F2",
                "units": [
                    {
                        "org_symbol": "F2",
                        "team_name": "Technology-Transformation-Services",
                        "team_slug": "technology-transformation-services",
                        "description": "Office of Technology Transformation Services (F2)",
                        "parent_symbol": None,
                        "legacy_q2_slug": "technology-transformation-services",
                        "existing_database_id": 12822252,
                    },
                    {
                        "org_symbol": "F20A",
                        "team_name": "Cloud-Division",
                        "team_slug": "cloud-division",
                        "description": "Cloud Division (F20A)",
                        "parent_symbol": "F2",
                        "legacy_q2_slug": "cloud-gov-division",
                        "existing_database_id": 12822320,
                    },
                    {
                        "org_symbol": "F20AC",
                        "team_name": "Cloud-Services-Branch",
                        "team_slug": "cloud-services-branch",
                        "description": "Cloud Services Branch (F20AC)",
                        "parent_symbol": "F20A",
                        "legacy_q2_slug": None,
                        "existing_database_id": None,
                    },
                ],
                "deprecated_q2_slugs": ["tts-delivery"],
            }
        ),
        encoding="utf-8",
    )

    initial = CuratedCatalog(
        organization="GSA-TTS",
        manage_org_memberships=False,
        read_delay_ms=100,
        write_delay_ms=500,
        memberships={},
        teams={
            "technology-transformation-services": DiscoveredTeam(
                slug="technology-transformation-services",
                database_id=12822252,
                name="Technology-Transformation-Services",
                description="Office of the Deputy Commissioner/Director, Technology Transformation Services (Q2)",
                privacy="closed",
                parent_slug=None,
                parent_database_id=None,
                members={},
            ),
            "cloud-gov-division": DiscoveredTeam(
                slug="cloud-gov-division",
                database_id=12822320,
                name="Cloud-gov-Division",
                description="Cloud.gov Division (Q2AAA)",
                privacy="closed",
                parent_slug="office-of-solutions",
                parent_database_id=12822294,
                members={"alice": "maintainer"},
            ),
            "tts-delivery": DiscoveredTeam(
                slug="tts-delivery",
                database_id=12822272,
                name="TTS-Delivery",
                description="Office of TTS Delivery - TTS Deputy Director (Q2A)",
                privacy="closed",
                parent_slug="technology-transformation-services",
                parent_database_id=12822252,
                members={},
            ),
        },
        unassigned_org_members=[],
        external_team_members=[],
    )

    reconciled = reconcile_f2_org_chart(initial, f2_chart)

    # Deprecated empty Q2 team is pruned
    assert "tts-delivery" not in reconciled.teams
    # Legacy Q2AAA (cloud-gov-division) migrated in-place to F20A (cloud-division) keeping database_id and members
    assert "cloud-gov-division" not in reconciled.teams
    assert "cloud-division" in reconciled.teams
    f20a = reconciled.teams["cloud-division"]
    assert f20a.database_id == 12822320
    assert f20a.description == "Cloud Division (F20A)"
    assert f20a.parent_slug == "technology-transformation-services"
    assert f20a.parent_database_id == 12822252
    assert f20a.members == {"alice": "maintainer"}

    # Net-new F20AC (cloud-services-branch) is present with database_id=None
    f20ac = reconciled.teams["cloud-services-branch"]
    assert f20ac.database_id is None
    assert f20ac.parent_slug == "cloud-division"
    assert f20ac.parent_database_id == 12822320

    # Render artifacts: existing database_id teams get import blocks; net-new teams do not
    artifacts = render_opentofu_artifacts(reconciled, tmp_path / "tofu")
    imports = json.loads(artifacts["imports"].read_text(encoding="utf-8"))
    import_targets = {entry["to"]: entry["id"] for entry in imports["import"]}
    assert (
        import_targets['module.github_access.github_team.github_com["cloud-division"]']
        == "12822320"
    )
    assert (
        'module.github_access.github_team.github_com["cloud-services-branch"]'
        not in import_targets
    )


def test_discover_queries_only_immediate_team_members() -> None:
    # Inherited (child-team) members must not be imported as direct memberships.
    stub = _StubGraphQLClient()
    discover_github_org(stub, "GSA-TTS")
    member_queries = [q for q, _ in stub.calls if "OrgTeams" in q or "TeamMembers" in q]
    assert member_queries
    for query in member_queries:
        assert "membership: IMMEDIATE" in query


def test_render_preserves_explicit_empty_description(tmp_path: Path) -> None:
    def team(slug: str, description: str | None) -> DiscoveredTeam:
        return DiscoveredTeam(
            slug=slug,
            database_id=None,
            name=slug,
            description=description,
            privacy="closed",
            parent_slug=None,
            parent_database_id=None,
            members={},
        )

    catalog = CuratedCatalog(
        organization="GSA-TTS",
        manage_org_memberships=False,
        read_delay_ms=100,
        write_delay_ms=500,
        memberships={},
        teams={
            "empty": team("empty", ""),
            "described": team("described", "Real description"),
            "absent": team("absent", None),
        },
        unassigned_org_members=[],
        external_team_members=[],
    )
    catalog_dir = tmp_path / "catalog"
    write_curated_catalog(catalog, catalog_dir)
    teams_toml = (catalog_dir / "teams.toml").read_text(encoding="utf-8")
    assert 'description = ""' in teams_toml

    reloaded = load_curated_catalog(catalog_dir)
    assert reloaded == catalog

    artifacts = render_opentofu_artifacts(reloaded, tmp_path / "tofu")
    tfvars = json.loads(artifacts["tfvars"].read_text(encoding="utf-8"))
    rendered = tfvars["github_com"]["teams"]
    assert rendered["empty"]["description"] == ""
    assert rendered["described"]["description"] == "Real description"
    assert rendered["absent"]["description"] == "Managed by OpenTofu"
