"""Cache-aware GitHub organization (e.g. GSA-TTS) discovery, curation, and OpenTofu exporter.

Uses GraphQL bulk pagination backed by SQLiteResponseCache so discovering an entire
organization's members, teams, and team memberships requires only a handful of cached
queries rather than N+1 REST loops.
"""

from __future__ import annotations

import fnmatch
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import tomli_w

__all__ = [
    "ORG_MEMBERS_GRAPHQL_QUERY",
    "ORG_TEAMS_GRAPHQL_QUERY",
    "TEAM_MEMBERS_GRAPHQL_QUERY",
    "CuratedCatalog",
    "DiscoveredOrg",
    "DiscoveredTeam",
    "GraphQLClientProtocol",
    "curate_org_catalog",
    "discover_github_org",
    "load_curated_catalog",
    "reconcile_f2_org_chart",
    "render_opentofu_artifacts",
    "validate_curated_catalog",
    "write_curated_catalog",
]


class GraphQLClientProtocol(Protocol):
    """Minimal protocol implemented by gsa_compliance_robot.github.client.GitHubClient."""

    def graphql(
        self, query: str, variables: dict[str, Any] | None = None
    ) -> dict[str, Any]: ...


ORG_MEMBERS_GRAPHQL_QUERY = """
query OrgMembers($org: String!, $cursor: String) {
  organization(login: $org) {
    login
    membersWithRole(first: 100, after: $cursor) {
      edges {
        role
        node {
          login
          databaseId
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

ORG_TEAMS_GRAPHQL_QUERY = """
query OrgTeams($org: String!, $cursor: String) {
  organization(login: $org) {
    teams(first: 50, after: $cursor) {
      nodes {
        slug
        databaseId
        name
        description
        privacy
        parentTeam {
          slug
          databaseId
        }
        members(first: 100, membership: IMMEDIATE) {
          edges {
            role
            node {
              login
            }
          }
          pageInfo {
            hasNextPage
            endCursor
          }
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

TEAM_MEMBERS_GRAPHQL_QUERY = """
query TeamMembers($org: String!, $slug: String!, $cursor: String) {
  organization(login: $org) {
    team(slug: $slug) {
      members(first: 100, after: $cursor, membership: IMMEDIATE) {
        edges {
          role
          node {
            login
          }
        }
        pageInfo {
          hasNextPage
          endCursor
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class DiscoveredTeam:
    """Single discovered GitHub team with members and hierarchy metadata."""

    slug: str
    database_id: int | None
    name: str
    description: str | None
    privacy: str
    parent_slug: str | None
    parent_database_id: int | None
    members: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name}
        if self.description is not None:
            out["description"] = self.description
        out["privacy"] = self.privacy
        if self.database_id is not None:
            out["database_id"] = self.database_id
        if self.parent_slug:
            out["parent_slug"] = self.parent_slug
        if self.parent_database_id is not None:
            out["parent_database_id"] = self.parent_database_id
        out["members"] = dict(sorted(self.members.items()))
        return out


@dataclass(frozen=True)
class DiscoveredOrg:
    """Complete snapshot of a GitHub organization's members and teams."""

    organization: str
    members: dict[str, str]
    teams: dict[str, DiscoveredTeam]


@dataclass(frozen=True)
class CuratedCatalog:
    """Filtered, GitOps-ready organization catalog with curation diagnostics."""

    organization: str
    manage_org_memberships: bool
    read_delay_ms: int
    write_delay_ms: int
    memberships: dict[str, str]
    teams: dict[str, DiscoveredTeam]
    unassigned_org_members: list[str]
    external_team_members: list[str]


def _normalize_org_role(raw: str | None) -> str:
    if (raw or "").upper() == "ADMIN":
        return "admin"
    return "member"


def _normalize_team_role(raw: str | None) -> str:
    if (raw or "").upper() == "MAINTAINER":
        return "maintainer"
    return "member"


def _normalize_team_privacy(raw: str | None) -> str:
    if (raw or "").upper() == "SECRET":
        return "secret"
    return "closed"


def _extract_graphql_org(response: dict[str, Any], org: str) -> dict[str, Any]:
    errors = response.get("errors") or []
    if errors:
        messages = "; ".join(str(e.get("message", e)) for e in errors)
        raise RuntimeError(f"GitHub GraphQL error for {org}: {messages}")
    data = response.get("data") or {}
    org_node = data.get("organization")
    if not isinstance(org_node, dict):
        raise RuntimeError(f"GitHub GraphQL returned no organization node for {org!r}")
    return org_node


def discover_github_org(
    client: GraphQLClientProtocol,
    org: str,
) -> DiscoveredOrg:
    """Discover all organization members, teams, and team roles via cached GraphQL.

    Team members are queried with ``membership: IMMEDIATE`` so the catalog only
    holds direct memberships. The default (``ALL``) also returns members
    inherited from child teams. Importing those would adopt memberships that
    do not exist directly: the REST team-membership endpoint read by the
    OpenTofu provider resolves inherited members as role ``member``, while
    GraphQL reports organization owners as ``MAINTAINER``, so the plan shows a
    role change that would create a new direct membership on apply.
    """
    members: dict[str, str] = {}
    cursor: str | None = None
    while True:
        resp = client.graphql(
            ORG_MEMBERS_GRAPHQL_QUERY,
            {"org": org, "cursor": cursor},
        )
        org_node = _extract_graphql_org(resp, org)
        conn = org_node.get("membersWithRole") or {}
        for edge in conn.get("edges") or []:
            if not edge:
                continue
            node = edge.get("node") or {}
            login = node.get("login")
            if login:
                members[str(login)] = _normalize_org_role(edge.get("role"))
        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")

    teams: dict[str, DiscoveredTeam] = {}
    team_cursor: str | None = None
    while True:
        resp = client.graphql(
            ORG_TEAMS_GRAPHQL_QUERY,
            {"org": org, "cursor": team_cursor},
        )
        org_node = _extract_graphql_org(resp, org)
        teams_conn = org_node.get("teams") or {}
        for tnode in teams_conn.get("nodes") or []:
            if not tnode:
                continue
            slug = str(tnode["slug"])
            db_id_raw = tnode.get("databaseId")
            db_id = int(db_id_raw) if db_id_raw is not None else None
            name = str(tnode.get("name") or slug)
            description = str(tnode.get("description") or "")
            privacy = _normalize_team_privacy(tnode.get("privacy"))
            parent = tnode.get("parentTeam") or {}
            parent_slug = str(parent["slug"]) if parent.get("slug") else None
            parent_db_id = (
                int(parent["databaseId"])
                if parent.get("databaseId") is not None
                else None
            )

            t_members: dict[str, str] = {}
            m_conn = tnode.get("members") or {}
            for m_edge in m_conn.get("edges") or []:
                if not m_edge:
                    continue
                m_node = m_edge.get("node") or {}
                m_login = m_node.get("login")
                if m_login:
                    t_members[str(m_login)] = _normalize_team_role(m_edge.get("role"))

            m_page = m_conn.get("pageInfo") or {}
            m_cursor = m_page.get("endCursor") if m_page.get("hasNextPage") else None
            while m_cursor:
                extra_resp = client.graphql(
                    TEAM_MEMBERS_GRAPHQL_QUERY,
                    {"org": org, "slug": slug, "cursor": m_cursor},
                )
                extra_org = _extract_graphql_org(extra_resp, org)
                extra_team = extra_org.get("team") or {}
                extra_conn = extra_team.get("members") or {}
                for m_edge in extra_conn.get("edges") or []:
                    if not m_edge:
                        continue
                    m_node = m_edge.get("node") or {}
                    m_login = m_node.get("login")
                    if m_login:
                        t_members[str(m_login)] = _normalize_team_role(
                            m_edge.get("role")
                        )
                extra_page = extra_conn.get("pageInfo") or {}
                m_cursor = (
                    extra_page.get("endCursor")
                    if extra_page.get("hasNextPage")
                    else None
                )

            teams[slug] = DiscoveredTeam(
                slug=slug,
                database_id=db_id,
                name=name,
                description=description,
                privacy=privacy,
                parent_slug=parent_slug,
                parent_database_id=parent_db_id,
                members=dict(sorted(t_members.items())),
            )

        t_page = teams_conn.get("pageInfo") or {}
        if not t_page.get("hasNextPage"):
            break
        team_cursor = t_page.get("endCursor")

    return DiscoveredOrg(
        organization=org,
        members=dict(sorted(members.items())),
        teams=dict(sorted(teams.items())),
    )


def _matches_any(value: str, patterns: set[str] | list[str]) -> bool:
    return any(fnmatch.fnmatchcase(value, pat) for pat in patterns)


def curate_org_catalog(
    discovered: DiscoveredOrg,
    *,
    include_teams: list[str] | None = None,
    exclude_teams: list[str] | None = None,
    exclude_users: list[str] | None = None,
    manage_org_memberships: bool = True,
    read_delay_ms: int = 100,
    write_delay_ms: int = 500,
) -> CuratedCatalog:
    """Filter and normalize a discovered GitHub org into a GitOps CuratedCatalog."""
    excluded_logins = {u.lower() for u in (exclude_users or [])}

    curated_memberships = {
        login: role
        for login, role in sorted(discovered.members.items())
        if login.lower() not in excluded_logins
    }

    selected_slugs: set[str] = set()
    for slug in sorted(discovered.teams):
        if include_teams and not _matches_any(slug, include_teams):
            continue
        if exclude_teams and _matches_any(slug, exclude_teams):
            continue
        selected_slugs.add(slug)

    curated_teams: dict[str, DiscoveredTeam] = {}
    all_team_Logins: set[str] = set()
    for slug in sorted(selected_slugs):
        team = discovered.teams[slug]
        filtered_members = {
            login: role
            for login, role in sorted(team.members.items())
            if login.lower() not in excluded_logins
        }
        all_team_Logins.update(filtered_members)
        parent_slug = team.parent_slug if team.parent_slug in selected_slugs else None
        parent_db_id = (
            team.parent_database_id if team.parent_slug in selected_slugs else None
        )
        curated_teams[slug] = DiscoveredTeam(
            slug=team.slug,
            database_id=team.database_id,
            name=team.name,
            description=team.description,
            privacy=team.privacy,
            parent_slug=parent_slug,
            parent_database_id=parent_db_id,
            members=filtered_members,
        )

    org_login_set = set(curated_memberships)
    unassigned_org_members = sorted(org_login_set - all_team_Logins)
    external_team_members = sorted(all_team_Logins - org_login_set)

    return CuratedCatalog(
        organization=discovered.organization,
        manage_org_memberships=manage_org_memberships,
        read_delay_ms=read_delay_ms,
        write_delay_ms=write_delay_ms,
        memberships=curated_memberships,
        teams=curated_teams,
        unassigned_org_members=unassigned_org_members,
        external_team_members=external_team_members,
    )


def write_curated_catalog(
    catalog: CuratedCatalog, catalog_dir: Path
) -> dict[str, Path]:
    """Write ``org.toml`` and ``teams.toml`` into *catalog_dir* for GitOps curation."""
    catalog_dir.mkdir(parents=True, exist_ok=True)
    org_path = catalog_dir / "org.toml"
    teams_path = catalog_dir / "teams.toml"

    org_doc: dict[str, Any] = {
        "organization": {
            "name": catalog.organization,
            "manage_org_memberships": catalog.manage_org_memberships,
            "read_delay_ms": catalog.read_delay_ms,
            "write_delay_ms": catalog.write_delay_ms,
        },
        "diagnostics": {
            "unassigned_org_members": catalog.unassigned_org_members,
            "external_team_members": catalog.external_team_members,
        },
        "memberships": dict(sorted(catalog.memberships.items())),
    }

    teams_doc: dict[str, Any] = {
        "teams": {slug: team.as_dict() for slug, team in sorted(catalog.teams.items())}
    }

    org_path.write_text(tomli_w.dumps(org_doc), encoding="utf-8")
    teams_path.write_text(tomli_w.dumps(teams_doc), encoding="utf-8")
    return {"org": org_path, "teams": teams_path}


def load_curated_catalog(catalog_dir: Path) -> CuratedCatalog:
    """Load ``org.toml`` and ``teams.toml`` from *catalog_dir*."""
    org_path = catalog_dir / "org.toml"
    teams_path = catalog_dir / "teams.toml"
    if not org_path.is_file() or not teams_path.is_file():
        raise FileNotFoundError(
            f"Expected curated catalog files org.toml and teams.toml in {catalog_dir}"
        )
    org_data = tomllib.loads(org_path.read_text(encoding="utf-8"))
    teams_data = tomllib.loads(teams_path.read_text(encoding="utf-8"))

    org_meta = org_data.get("organization") or {}
    diag = org_data.get("diagnostics") or {}
    memberships = {
        str(k): str(v) for k, v in (org_data.get("memberships") or {}).items()
    }

    teams: dict[str, DiscoveredTeam] = {}
    for slug, t_raw in sorted((teams_data.get("teams") or {}).items()):
        db_id = t_raw.get("database_id")
        parent_db_id = t_raw.get("parent_database_id")
        raw_description = t_raw.get("description")
        teams[str(slug)] = DiscoveredTeam(
            slug=str(slug),
            database_id=int(db_id) if db_id is not None else None,
            name=str(t_raw.get("name") or slug),
            description=(str(raw_description) if raw_description is not None else None),
            privacy=str(t_raw.get("privacy") or "closed"),
            parent_slug=t_raw.get("parent_slug"),
            parent_database_id=(
                int(parent_db_id) if parent_db_id is not None else None
            ),
            members={
                str(u): str(r) for u, r in sorted((t_raw.get("members") or {}).items())
            },
        )

    return CuratedCatalog(
        organization=str(org_meta.get("name") or "GSA-TTS"),
        manage_org_memberships=bool(org_meta.get("manage_org_memberships", True)),
        read_delay_ms=int(org_meta.get("read_delay_ms", 100)),
        write_delay_ms=int(org_meta.get("write_delay_ms", 500)),
        memberships=dict(sorted(memberships.items())),
        teams=teams,
        unassigned_org_members=list(diag.get("unassigned_org_members") or []),
        external_team_members=list(diag.get("external_team_members") or []),
    )


def validate_curated_catalog(catalog: CuratedCatalog) -> list[str]:
    """Validate a CuratedCatalog for GitOps PR integrity.

    Checks:
    - Organization membership roles are ``member`` or ``admin``.
    - Team privacy values are ``closed`` or ``secret``.
    - Team membership roles are ``member`` or ``maintainer``.
    - Every team member exists in ``catalog.memberships`` when ``manage_org_memberships`` is enabled.
    - Every ``parent_slug`` references an existing team in ``catalog.teams`` with no self-cycles.
    """
    errors: list[str] = []
    if not catalog.organization.strip():
        errors.append("organization.name must not be empty")

    org_logins_lower = {u.lower() for u in catalog.memberships}
    for username, role in sorted(catalog.memberships.items()):
        if role not in {"member", "admin"}:
            errors.append(
                f"memberships[{username!r}]: invalid role {role!r} (expected 'member' or 'admin')"
            )

    for slug, team in sorted(catalog.teams.items()):
        if team.privacy not in {"closed", "secret"}:
            errors.append(
                f"teams[{slug!r}]: invalid privacy {team.privacy!r} (expected 'closed' or 'secret')"
            )
        if team.parent_slug:
            if team.parent_slug == slug:
                errors.append(f"teams[{slug!r}]: parent_slug cannot reference itself")
            elif team.parent_slug not in catalog.teams:
                errors.append(
                    f"teams[{slug!r}]: parent_slug {team.parent_slug!r} is not a defined team in teams.toml"
                )
        for username, role in sorted(team.members.items()):
            if role not in {"member", "maintainer"}:
                errors.append(
                    f"teams[{slug!r}].members[{username!r}]: invalid role {role!r} (expected 'member' or 'maintainer')"
                )
            if (
                catalog.manage_org_memberships
                and org_logins_lower
                and username.lower() not in org_logins_lower
            ):
                errors.append(
                    f"teams[{slug!r}].members[{username!r}]: user is not listed in org.toml [memberships]"
                )
    return errors


def reconcile_f2_org_chart(
    catalog: CuratedCatalog,
    f2_chart_path: Path,
) -> CuratedCatalog:
    """Reconcile a CuratedCatalog against the GSA Enterprise Architecture (F2) org chart.

    - Migrates legacy Q2 teams (by ``legacy_q2_slug``) in-place to their F2 ``team_slug``,
      ``team_name``, and ``description`` while preserving ``database_id`` and ``members``.
    - Adds net-new F2 divisions and branches with ``database_id = None`` so OpenTofu
      plans them for creation.
    - Prunes empty deprecated Q2 teams listed in ``deprecated_q2_slugs``.
    """
    raw_chart = json.loads(f2_chart_path.read_text(encoding="utf-8"))
    units: list[dict[str, Any]] = list(raw_chart.get("units") or [])
    deprecated_slugs = set(raw_chart.get("deprecated_q2_slugs") or [])

    teams: dict[str, DiscoveredTeam] = dict(catalog.teams)

    # Remove deprecated Q2 teams that have 0 members
    for dep_slug in sorted(deprecated_slugs):
        existing = teams.get(dep_slug)
        if existing is not None and not existing.members:
            teams.pop(dep_slug, None)

    symbol_to_slug: dict[str, str] = {}
    symbol_to_db_id: dict[str, int | None] = {}

    # First pass: resolve each F2 unit's database_id and members from existing/legacy teams
    staged_units: list[tuple[dict[str, Any], int | None, dict[str, str]]] = []
    for unit in units:
        symbol = str(unit["org_symbol"])
        new_slug = str(unit["team_slug"])
        legacy_slug = unit.get("legacy_q2_slug")
        fallback_db_id = unit.get("existing_database_id")

        source_team = teams.get(new_slug)
        if source_team is None and legacy_slug:
            source_team = teams.pop(str(legacy_slug), None)

        db_id: int | None = None
        if source_team is not None and source_team.database_id is not None:
            db_id = source_team.database_id
        elif fallback_db_id is not None:
            db_id = int(fallback_db_id)

        members = dict(source_team.members) if source_team is not None else {}
        symbol_to_slug[symbol] = new_slug
        symbol_to_db_id[symbol] = db_id
        staged_units.append((unit, db_id, members))

    # Second pass: build DiscoveredTeam entries with F2 parent links
    for unit, db_id, members in staged_units:
        new_slug = str(unit["team_slug"])
        parent_symbol = unit.get("parent_symbol")
        parent_slug = symbol_to_slug.get(str(parent_symbol)) if parent_symbol else None
        parent_db_id = (
            symbol_to_db_id.get(str(parent_symbol)) if parent_symbol else None
        )
        teams[new_slug] = DiscoveredTeam(
            slug=new_slug,
            database_id=db_id,
            name=str(unit["team_name"]),
            description=str(unit["description"]),
            privacy="closed",
            parent_slug=parent_slug,
            parent_database_id=parent_db_id,
            members=dict(sorted(members.items())),
        )

    return CuratedCatalog(
        organization=catalog.organization,
        manage_org_memberships=catalog.manage_org_memberships,
        read_delay_ms=catalog.read_delay_ms,
        write_delay_ms=catalog.write_delay_ms,
        memberships=catalog.memberships,
        teams=dict(sorted(teams.items())),
        unassigned_org_members=catalog.unassigned_org_members,
        external_team_members=catalog.external_team_members,
    )


def render_opentofu_artifacts(
    catalog: CuratedCatalog,
    tofu_dir: Path,
    *,
    module_prefix: str = "module.github_access.",
) -> dict[str, Path]:
    """Render ``access.auto.tfvars.json`` and OpenTofu 1.10 ``imports.tf.json``."""
    tofu_dir.mkdir(parents=True, exist_ok=True)
    tfvars_path = tofu_dir / "access.auto.tfvars.json"
    imports_path = tofu_dir / "imports.tf.json"

    rendered_teams: dict[str, dict[str, Any]] = {}
    imports_list: list[dict[str, str]] = []

    if catalog.manage_org_memberships:
        for username in sorted(catalog.memberships):
            imports_list.append(
                {
                    "to": f'{module_prefix}github_membership.github_com["{username}"]',
                    "id": f"{catalog.organization}:{username}",
                }
            )

    for slug, team in sorted(catalog.teams.items()):
        parent_id_str = (
            str(team.parent_database_id)
            if team.parent_database_id is not None
            else (team.parent_slug if team.parent_slug else None)
        )
        team_obj: dict[str, Any] = {
            "name": team.name,
            # Render an explicit catalog value as-is (including ""), so imported
            # teams with an empty live description do not plan a change. Only
            # teams without a description key fall back to the default.
            "description": (
                team.description
                if team.description is not None
                else "Managed by OpenTofu"
            ),
            "privacy": team.privacy,
            "parent_team_id": parent_id_str,
            "parent_team_key": team.parent_slug,
            "members": dict(sorted(team.members.items())),
        }
        rendered_teams[slug] = team_obj

        if team.database_id is not None:
            team_import_id = str(team.database_id)
            imports_list.append(
                {
                    "to": f'{module_prefix}github_team.github_com["{slug}"]',
                    "id": team_import_id,
                }
            )
            for username in sorted(team.members):
                imports_list.append(
                    {
                        "to": f'{module_prefix}github_team_membership.github_com["{slug}:{username}"]',
                        "id": f"{team_import_id}:{username}",
                    }
                )

    tfvars_payload: dict[str, Any] = {
        "github_com": {
            "enabled": bool(rendered_teams or catalog.memberships),
            "organization": catalog.organization,
            "read_delay_ms": catalog.read_delay_ms,
            "write_delay_ms": catalog.write_delay_ms,
            "memberships": (
                dict(sorted(catalog.memberships.items()))
                if catalog.manage_org_memberships
                else {}
            ),
            "teams": rendered_teams,
        },
        "github_enterprise": {
            "enabled": False,
            "organization": "",
            "api_base_url": "",
            "memberships": {},
            "teams": {},
        },
    }

    imports_payload: dict[str, Any] = {"import": imports_list} if imports_list else {}

    tfvars_path.write_text(
        json.dumps(tfvars_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    imports_path.write_text(
        json.dumps(imports_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"tfvars": tfvars_path, "imports": imports_path}
