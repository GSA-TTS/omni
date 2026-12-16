"""Export the local email-keyed roster to ignored OpenTofu access variables."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from harness.identity import UserRoster


def export_access_vars(
    roster: UserRoster,
    github_com_org: str,
    ghe_org: str,
    ghe_api_base_url: str | None,
) -> dict:
    """Render host-specific team maps from the role-aware roster."""
    teams = roster.teams()
    github_com_teams: dict[str, dict] = {}
    ghe_teams: dict[str, dict] = {}
    for slug, team in teams.items():
        if team.get("github_team"):
            github_com_teams[slug] = {
                "name": team["github_team"],
                "members": roster.team_members_for_target(slug, "gh-tts"),
            }
        if team.get("ghe_team"):
            ghe_teams[slug] = {
                "name": team["ghe_team"],
                "members": roster.team_members_for_target(slug, "gh-enterprise"),
            }
    if ghe_teams and (
        not ghe_api_base_url or not ghe_api_base_url.startswith("https://")
    ):
        raise ValueError(
            "GITHUB_ENTERPRISE_API_BASE_URL must be an HTTPS URL when exporting GitHub Enterprise teams"
        )
    return {
        "github_com": {
            "enabled": bool(github_com_teams),
            "organization": github_com_org,
            "teams": github_com_teams,
        },
        "github_enterprise": {
            "enabled": bool(ghe_teams),
            "organization": ghe_org,
            "api_base_url": ghe_api_base_url or "",
            "teams": ghe_teams,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--users", type=Path, required=True)
    parser.add_argument("--github-com-org", required=True)
    parser.add_argument("--github-enterprise-org", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rendered = export_access_vars(
        UserRoster.load(args.users),
        args.github_com_org,
        args.github_enterprise_org,
        os.environ.get("GITHUB_ENTERPRISE_API_BASE_URL"),
    )
    args.output.write_text(json.dumps(rendered, indent=2) + "\n")


if __name__ == "__main__":
    main()
