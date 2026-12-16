"""Read selected public team permissions and prepare direct Enterprise grants."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from harness.identity import UserRoster

NAME = re.compile(r"[A-Za-z0-9_.-]+")
ROLES = {
    "pull": "pull",
    "read": "pull",
    "triage": "triage",
    "push": "push",
    "write": "push",
    "maintain": "maintain",
}
RANK = {"pull": 0, "triage": 1, "push": 2, "maintain": 3}


def read_pages(endpoint: str) -> list[dict]:
    """Read every API page without writing to either forge."""
    response = subprocess.run(
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "--paginate",
            "--slurp",
            endpoint,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if response.returncode:
        raise ValueError(
            "GitHub.com inventory request failed; check authentication and scope"
        )
    pages = json.loads(response.stdout)
    if not isinstance(pages, list) or any(not isinstance(p, list) for p in pages):
        raise ValueError("unexpected paginated response")
    rows = [row for page in pages for row in page]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("unexpected inventory row")
    return rows


def inventory(org: str, teams: list[str]) -> dict:
    """Require explicit organization/team selection and preserve source evidence."""
    if not teams or any(not NAME.fullmatch(x) for x in [org, *teams]):
        raise ValueError("explicit valid organization and source teams required")
    return {
        "source_org": org,
        "captured_at": datetime.now(UTC).isoformat(),
        "teams": [
            {
                "slug": team,
                "members": read_pages(f"orgs/{org}/teams/{team}/members?per_page=100"),
                "repositories": read_pages(
                    f"orgs/{org}/teams/{team}/repos?per_page=100"
                ),
            }
            for team in sorted(set(teams))
        ],
    }


def export_grants(roster: UserRoster, evidence: dict, scope: dict) -> dict:
    """Translate approved identities/repositories; fail closed before output."""
    org = scope["enterprise_org"]
    endpoint = scope["api_base_url"]
    from urllib.parse import urlsplit

    url = urlsplit(endpoint)
    if (
        not NAME.fullmatch(org)
        or url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "explicit Enterprise organization and credential-free HTTPS endpoint required"
        )
    if evidence["source_org"] != scope["source_org"]:
        raise ValueError("source organization differs from approved scope")
    mapping = scope["repositories"]
    approved = set(scope["approved_emails"])
    source_identities = {}
    for email in approved:
        login = roster.username_for_target("gh-tts", email)
        if not login:
            raise ValueError("approved identity lacks a public GitHub login")
        if login.lower() in source_identities:
            raise ValueError("multiple approved identities share a public GitHub login")
        source_identities[login.lower()] = email
    teams = evidence["teams"]
    if {t["slug"] for t in teams} != set(scope["source_teams"]):
        raise ValueError("inventory teams differ from approved scope")
    grants: dict[str, dict] = {}
    seen_repositories: set[str] = set()
    for team in teams:
        for repo in team["repositories"]:
            source = repo["full_name"]
            if source not in mapping:
                continue
            if not source.startswith(scope["source_org"] + "/"):
                raise ValueError("repository outside approved source organization")
            seen_repositories.add(source)
            destination = mapping[source]
            if not NAME.fullmatch(destination):
                raise ValueError("invalid destination repository")
            role = ROLES.get(repo.get("role_name"))
            if role is None:
                raise ValueError(
                    "unsupported or administrative source permission; explicit review required"
                )
            for member in team["members"]:
                login = member["login"]
                email = source_identities.get(login.lower())
                if email is None or email not in approved:
                    raise ValueError(
                        "source member lacks explicitly approved identity mapping"
                    )
                target = roster.username_for_target("gh-enterprise", email)
                if not target or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", target):
                    raise ValueError("approved member lacks a valid Enterprise login")
                key = f"{destination}:{target.lower()}"
                existing = grants.get(key)
                if existing and existing["email"] != email:
                    raise ValueError(
                        "multiple identities resolve to one Enterprise login"
                    )
                if existing is None or RANK[role] > RANK[existing["permission"]]:
                    grants[key] = {
                        "repository": destination,
                        "username": target,
                        "permission": role,
                        "email": email,
                    }
    if seen_repositories != set(mapping):
        raise ValueError("approved repository missing from selected-team inventory")
    if not grants:
        raise ValueError("no approved grants; refusing an empty parity export")
    return {
        "github_com": {"enabled": False, "organization": "", "teams": {}},
        "github_enterprise": {
            "enabled": True,
            "organization": org,
            "api_base_url": endpoint,
            "teams": {},
            "repository_users": {
                k: {f: v for f, v in g.items() if f != "email"}
                for k, g in sorted(grants.items())
            },
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--users", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    scope = json.loads(args.scope.read_text())
    if args.output:
        if not args.users or not args.users.is_file():
            parser.error("export requires an existing --users roster")
        value = export_grants(
            UserRoster.load(args.users), json.loads(args.inventory.read_text()), scope
        )
        path = args.output
    else:
        value = inventory(scope["source_org"], scope["source_teams"])
        path = args.inventory
    import os

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(json.dumps(value, indent=2) + "\n")


if __name__ == "__main__":
    main()
