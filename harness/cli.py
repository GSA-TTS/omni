"""Unified CLI entry point: create, sync, and diff issues across GitHub.com,
GitHub Enterprise Server, GitLab, and Jira without needing provider-specific
tooling knowledge.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Literal, cast

import typer

from harness.adapters.acli_jira import AcliJiraAdapter
from harness.adapters.base import AdapterError, BaseIssueAdapter
from harness.adapters.github import GitHubAdapter
from harness.adapters.github_rest import GitHubRestAdapter
from harness.adapters.gitlab import GitLabAdapter
from harness.adapters.jira_rest import JiraRestHierarchyAdapter
from harness.config import load_config
from harness.config_writer import (
    build_project_toml,
    build_users_toml,
    map_assignment,
    toml_assignment,
)
from harness.engine.board import collect_boards, render_boards
from harness.engine.gh_jira_sync import (
    build_jira_index,
    plan_backfill_github_from_jira,
    sync_jira_from_github,
)
from harness.engine.mirror import GitMirror
from harness.engine.preflight import check_github, check_gitlab, check_jira
from harness.engine.reconciler import reconcile
from harness.engine.restructure import apply_plan, plan_epic_to_story
from harness.identity import UserRoster
from harness.models import CanonicalIssue, IssueQuery
from harness.resources import resource_text
from harness.targets import resolve_github_enterprise_host, resolve_gitlab_target
from harness.workspace import (
    LOCAL_ONLY,
    config_path,
    find_workspace,
    missing_local_files,
    template_name,
)

app = typer.Typer(
    help="Unified issue CLI across GitHub, GitHub Enterprise, GitLab, and Jira."
)


def _warn_missing_local(workspace: Path | None = None) -> None:
    """Warn once if local-only config files are absent, pointing at `init`."""
    missing = missing_local_files(workspace)
    if missing:
        ws = workspace or find_workspace()
        typer.echo(
            f"warning: missing in {ws}: {', '.join(missing)} — run `omni-sync init` to create from templates",
            err=True,
        )


def _runtime_config(config: Path | None = None) -> Path:
    """Resolve a config at command execution, never at module import time."""
    return config.resolve() if config is not None else config_path("omni-project.toml")


def _resolve_assignees(
    target: str, values: list[str], workspace: Path | None = None
) -> list[str]:
    """Translate assignee emails to the target host's usernames via users.toml.

    A value that is already a username passes through. An email with a mapping
    becomes that host's username; an email with no mapping is dropped with a
    warning so a create/PR doesn't fail on an unknown person.
    """
    if not values:
        return []
    roster = UserRoster.load(config_path("users.toml", workspace))
    resolved: list[str] = []
    for value in values:
        username = roster.resolve_assignee(target, value)
        if username is None:
            typer.echo(
                f"  (skipping assignee '{value}': no mapping for {target} in users.toml)",
                err=True,
            )
            continue
        resolved.append(username)
    return resolved


def _email_to_login_map(cfg: dict, workspace: Path | None = None) -> dict[str, str]:
    """Jira email -> GitHub login, derived from the users.toml roster.

    Prefers github.com logins, falling back to GitHub Enterprise. Used by the
    Jira -> GitHub assignee backfill.
    """
    roster = UserRoster.load(config_path("users.toml", workspace))
    out: dict[str, str] = {}
    for login, email in roster.github_login_to_jira_email().items():
        out.setdefault(email.lower(), login)
    return out


def _load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE lines from .env into os.environ without overriding existing values.

    Lets `glab`/`acli` pick up GITLAB_TOKEN/JIRA_API_TOKEN from the gitignored
    .env the same way the shell would, without a third-party dependency.
    """
    env_path = path or config_path(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


# Target registry: lazily constructed so missing env vars only error if the
# target is actually used.
_TARGET_FACTORIES: dict[str, type] = {}


def _github_com(repo: str) -> GitHubAdapter:
    return GitHubAdapter(os.environ.get("GITHUB_PUBLIC_HOST", "github.com"), repo)


def _github_enterprise(repo: str) -> GitHubAdapter:
    try:
        host = resolve_github_enterprise_host()
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    return GitHubAdapter(host, repo)


def _gitlab_cloudgov(repo: str) -> GitLabAdapter:
    return GitLabAdapter(
        os.environ.get("CLOUDGOV_GLAB_HOST", "workshop.cloud.gov"), repo
    )


_ADAPTER_BUILDERS = {
    "gh-tts": _github_com,
    "gh-enterprise": _github_enterprise,
    "gl-cg": _gitlab_cloudgov,
}

# target -> repo/project identifier. In real usage these come from a config
# file; kept as env-driven overrides here to stay dependency-free.
_TARGET_RESOURCE_ENV = {
    "gh-tts": "GH_TTS_REPO",
    "gh-enterprise": "GH_ENTERPRISE_REPO",
    "gl-cg": "GL_CG_REPO",
    "jira-mod": "JIRA_MOD_PROJECT",
}


def _resolve_adapter(target: str) -> BaseIssueAdapter:
    _load_dotenv()
    if target not in _TARGET_RESOURCE_ENV:
        raise typer.BadParameter(
            f"Unknown target '{target}'. Valid: {', '.join(_TARGET_RESOURCE_ENV)}"
        )
    if target == "gl-cg":
        cfg = load_config(_runtime_config())
        host, resource = resolve_gitlab_target(cfg)
        if not resource:
            raise typer.BadParameter(
                "Set [gitlab].project or GL_CG_REPO for target 'gl-cg'"
            )
        return GitLabAdapter(host, resource)
    if target == "jira-mod":
        cfg = load_config(_runtime_config())
        project = os.environ.get("JIRA_MOD_PROJECT") or cfg["jira"]["project_key"]
        return AcliJiraAdapter(cfg["jira"].get("acli_bin", "acli"), project)
    resource_env = _TARGET_RESOURCE_ENV[target]
    resource = os.environ.get(resource_env)
    if not resource:
        raise typer.BadParameter(
            f"Set {resource_env} to the repo/project for target '{target}'"
        )
    return _ADAPTER_BUILDERS[target](resource)


@app.command()
def create(
    title: str,
    body: str,
    to: list[str] = typer.Option(
        ..., "--to", help="Target systems: gh-tts, gh-enterprise, gl-cg, jira-mod"
    ),
    assignee: list[str] = typer.Option(
        None,
        "--assignee",
        help="Email (mapped per host via users.toml) or username; repeatable",
    ),
    jira_type: str | None = typer.Option(
        None,
        "--jira-type",
        help="Jira work-item type; valid only when --to jira-mod is selected",
    ),
    parent: str | None = typer.Option(
        None,
        "--parent",
        help="Jira parent work-item key; valid only when --to jira-mod is selected",
    ),
) -> None:
    """Create the same issue across one or more target systems."""
    # Direct Python callers from before Jira-specific creation options were
    # added leave Typer's OptionInfo defaults in place.
    if not isinstance(jira_type, str):
        jira_type = None
    if not isinstance(parent, str):
        parent = None
    if (jira_type or parent) and "jira-mod" not in to:
        raise typer.BadParameter("--jira-type and --parent require --to jira-mod")
    if jira_type is not None and not jira_type.strip():
        raise typer.BadParameter("--jira-type cannot be empty")
    if parent is not None and not parent.strip():
        raise typer.BadParameter("--parent cannot be empty")

    results: dict[str, str] = {}
    any_fail = False

    for target in to:
        adapter = _resolve_adapter(target)
        canonical = CanonicalIssue.create_new(title=title, body_markdown=body)
        if target == "jira-mod":
            canonical.jira_issue_type = jira_type
            canonical.jira_parent = parent
        canonical.assignees = _resolve_assignees(target, assignee or [])
        try:
            remote_id = adapter.create_issue(canonical)
        except AdapterError as exc:
            typer.echo(f"FAILED on {target}: {exc}", err=True)
            any_fail = True
            continue
        results[target] = remote_id
        typer.echo(f"Created on {target}: {remote_id}")

    if any_fail or not results:
        raise typer.Exit(code=1)


@app.command()
def comment(
    key: str,
    body: str,
    to: str = typer.Option("jira-mod", "--to", help="Only jira-mod is supported"),
) -> None:
    """Append a standalone review or operational comment to a Jira work item."""
    if not isinstance(to, str):
        to = "jira-mod"
    if to != "jira-mod":
        raise typer.BadParameter("comment supports only --to jira-mod")
    if not key.strip():
        raise typer.BadParameter("work-item key cannot be empty")
    if not body.strip():
        raise typer.BadParameter("comment body cannot be empty")
    adapter = _resolve_adapter(to)
    if not isinstance(adapter, AcliJiraAdapter):
        raise AdapterError("jira-mod must resolve to the GovCloud Acli Jira adapter")
    adapter.append_comment(key, body)
    typer.echo(f"Comment appended on {to}: {key}")


@app.command(name="jira-hierarchy")
def jira_hierarchy(
    key: str,
    expected_type: str = typer.Option(..., "--expected-type"),
    expected_parent: str = typer.Option("<none>", "--expected-parent"),
    parent: str = typer.Option(..., "--parent"),
    issue_type: str | None = typer.Option(None, "--issue-type"),
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
) -> None:
    """Verify and update one Jira work item's parent and optional type."""
    if not key.strip() or not expected_type.strip() or not parent.strip():
        raise typer.BadParameter("key, expected type, and parent cannot be empty")
    if issue_type is not None and not issue_type.strip():
        raise typer.BadParameter("--issue-type cannot be empty")
    config = _runtime_config()
    _load_dotenv(config.parent / ".env")
    cfg = load_config(config)
    base_url = cfg.get("jira", {}).get("base_url") or os.environ.get(
        "JIRA_INSTANCE_URL"
    )
    email = os.environ.get("JIRA_EMAIL")
    token = os.environ.get("JIRA_API_TOKEN")
    if not base_url or not email or not token:
        raise AdapterError("Jira hierarchy update requires URL, email, and API token")
    project = os.environ.get("JIRA_MOD_PROJECT") or cfg["jira"]["project_key"]
    rest = JiraRestHierarchyAdapter(base_url, email, token, project)
    observed_type, observed_parent = rest.get_hierarchy(key)
    normalized_expected_parent = (
        None if expected_parent == "<none>" else expected_parent
    )
    if (observed_type, observed_parent) != (expected_type, normalized_expected_parent):
        raise AdapterError(
            "Jira hierarchy changed since review; expected "
            f"type={expected_type!r}, parent={normalized_expected_parent!r}; observed "
            f"type={observed_type!r}, parent={observed_parent!r}"
        )
    target_type = issue_type or observed_type
    if dry_run:
        typer.echo(
            f"dry-run: {key} type {observed_type!r}->{target_type!r}, "
            f"parent {observed_parent!r}->{parent!r}"
        )
        return
    if target_type != observed_type:
        acli = AcliJiraAdapter(cfg["jira"].get("acli_bin", "acli"), project)
        acli.change_type(key, target_type)
        current_type, current_parent = rest.get_hierarchy(key)
        if current_type != target_type:
            raise AdapterError(
                "Jira type update did not persist; parent was not changed"
            )
    rest.set_parent(key, parent)
    final_type, final_parent = rest.get_hierarchy(key)
    if (final_type, final_parent) != (target_type, parent):
        raise AdapterError(
            "Jira parent update did not persist; inspect current hierarchy before retrying"
        )
    typer.echo(
        f"Updated Jira hierarchy: {key} type={final_type}, parent={final_parent}"
    )


@app.command()
def board(
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
    output: Path = typer.Option(
        Path("open-issues.md"), "--output", help="Consolidated Markdown report path"
    ),
    relationship: list[str] = typer.Option(
        None, "--relationship", help="authored or assigned; repeatable (default: both)"
    ),
    user: list[str] = typer.Option(
        None, "--user", help="@me, roster email, or provider username; repeatable"
    ),
    state: str = typer.Option("open", "--state", help="open, closed, or all"),
    label: list[str] = typer.Option(
        None, "--label", help="Require label; repeatable (AND semantics)"
    ),
    search: str | None = typer.Option(
        None, "--search", help="Search issue title and body"
    ),
    target: list[str] = typer.Option(
        None, "--target", help="Provider target; repeatable (default: all four)"
    ),
    limit: int = typer.Option(
        100, "--limit", help="Maximum issues per authored/assigned query"
    ),
    body_limit: int = typer.Option(
        180, "--body-limit", help="Maximum body characters per card"
    ),
    sprint: str | None = typer.Option(
        None,
        "--sprint",
        help="Jira sprint: active, future, or an exact sprint name",
    ),
) -> None:
    """Write one agent- and human-readable Markdown issue report."""
    if limit < 1:
        raise typer.BadParameter("limit must be at least 1")
    if limit > 100:
        raise typer.BadParameter("limit cannot exceed 100")
    if body_limit < 1:
        raise typer.BadParameter("body-limit must be at least 1")
    # Direct Python callers from before --sprint was added omit this trailing
    # parameter, leaving Typer's OptionInfo default in place.
    if not isinstance(sprint, str):
        sprint = None
    if sprint is not None and not sprint.strip():
        raise typer.BadParameter("sprint cannot be empty")
    relationships = tuple(relationship or ("authored", "assigned"))
    users = tuple(user or ("@me",))
    labels = tuple(label or ())
    selected_targets = tuple(target or ("gh-tts", "gh-enterprise", "gl-cg", "jira-mod"))
    invalid_relationships = sorted(set(relationships) - {"authored", "assigned"})
    invalid_targets = sorted(set(selected_targets) - set(_TARGET_RESOURCE_ENV))
    if invalid_relationships:
        raise typer.BadParameter(
            f"invalid relationship: {', '.join(invalid_relationships)}"
        )
    if state not in {"open", "closed", "all"}:
        raise typer.BadParameter("state must be open, closed, or all")
    if invalid_targets:
        raise typer.BadParameter(f"invalid target: {', '.join(invalid_targets)}")

    config = _runtime_config(config)
    _load_dotenv(config.parent / ".env")
    cfg = load_config(config)
    roster = (
        UserRoster.load(config.parent / "users.toml")
        if any("@" in value and value != "@me" for value in users)
        else UserRoster({})
    )
    query = IssueQuery(relationships, users, state, labels, search, limit, sprint)
    boards, errors = collect_boards(cfg, roster, query, selected_targets)
    for error in errors:
        typer.echo(error, err=True)

    filters = {
        "Relationships": ", ".join(relationships),
        "Users": ", ".join(users),
        "State": state,
        "Labels": ", ".join(labels) or "any",
        "Search": search or "none",
        "Sprint": sprint or "any",
        "Targets": ", ".join(selected_targets),
    }
    markdown = render_boards(boards, body_limit, filters)
    try:
        output.write_text(markdown, encoding="utf-8")
    except OSError as exc:
        typer.echo(f"FAILED writing {output}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {output}")
    if errors:
        raise typer.Exit(code=1)


@app.command()
def diff(
    source: str,
    source_id: str,
    target: str,
    target_id: str,
) -> None:
    """Diff an issue between two systems and print a unified table."""
    left_adapter = _resolve_adapter(source)
    right_adapter = _resolve_adapter(target)
    try:
        left = left_adapter.get_issue(source_id)
        right = right_adapter.get_issue(target_id)
    except AdapterError as exc:
        typer.echo(f"FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(left.diff(right).render_table())


@app.command()
def sync(
    source: str,
    source_id: str,
    target: str,
    target_id: str,
    direction: str = typer.Option(
        "left-to-right", "--direction", help="left-to-right or right-to-left"
    ),
    body_mode: str = typer.Option(
        "replace",
        "--body-mode",
        help="How to write the body: replace, append, or comment",
    ),
    dry_run: bool = typer.Option(
        True, "--dry-run/--apply", help="Preview only (default) or apply changes"
    ),
) -> None:
    """Reconcile drift between two issues, applying changes in one direction."""
    if direction not in ("left-to-right", "right-to-left"):
        raise typer.BadParameter("direction must be left-to-right or right-to-left")
    if body_mode not in ("replace", "append", "comment"):
        raise typer.BadParameter("body-mode must be replace, append, or comment")

    left_adapter = _resolve_adapter(source)
    right_adapter = _resolve_adapter(target)
    try:
        result = reconcile(
            left_adapter,
            source_id,
            right_adapter,
            target_id,
            direction=cast(Literal["left-to-right", "right-to-left"], direction),
            dry_run=dry_run,
            body_mode=cast(Literal["replace", "append", "comment"], body_mode),
        )
    except AdapterError as exc:
        typer.echo(f"FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(result.diff.render_table())
    if dry_run:
        typer.echo(f"\n(dry run - body-mode={body_mode}; use --apply to write changes)")
    elif result.applied:
        typer.echo(f"\nApplied changes direction={direction} body-mode={body_mode}")
    else:
        typer.echo("\nNo changes to apply.")


gh_jira = typer.Typer(
    help="Config-driven GitHub<->Jira sync (GSA FedRAMP acli workflow)."
)
app.add_typer(gh_jira, name="gh-jira")


@gh_jira.command("sync-jira-from-github")
def sync_jira_from_github_cmd(
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
    jira_key: str = typer.Option(
        None, "--jira-key", help="Only sync this key, e.g. FPDF-395"
    ),
    repo: list[str] = typer.Option(
        None, "--repo", help="Limit to repo(s); defaults to config"
    ),
    limit: int = typer.Option(0, "--limit", help="Cap processed tickets"),
    dry_run: bool = typer.Option(
        True, "--dry-run/--apply", help="Preview (default) or write"
    ),
) -> None:
    """Jira <- GitHub: labels, assignee, milestone-as-label, and sync comment.

    Never writes the Jira description field. GitHub is authoritative for
    engineering execution state.
    """
    config = _runtime_config(config)
    _load_dotenv(config.parent / ".env")
    cfg = load_config(config)
    gh = GitHubRestAdapter(cfg["github"]["org"], cfg["jira"].get("project_key", "FPDF"))
    jira = AcliJiraAdapter(
        cfg["jira"].get("acli_bin", "acli"),
        cfg["jira"]["project_key"],
        expected_comment_author=os.environ.get("JIRA_COMMENT_AUTHOR"),
    )
    repos = repo or cfg["github"]["repos"]

    grouped: dict[str, list[dict]] = {}
    for r in repos:
        try:
            items = gh.paginate_issues(r)
        except AdapterError as exc:
            typer.echo(f"FAILED on {r}: {exc}", err=True)
            raise typer.Exit(code=1) from None
        for key, bucket in gh.group_by_key(items).items():
            grouped.setdefault(key, []).extend(bucket)

    keys = sorted(grouped)
    if jira_key:
        keys = [k for k in keys if k.upper() == jira_key.upper()]
    if limit:
        keys = keys[:limit]

    any_fail = False
    for key in keys:
        try:
            result = sync_jira_from_github(
                grouped[key], jira, key, cfg, dry_run=dry_run
            )
        except AdapterError as exc:
            typer.echo(f"{key}: ERROR: {exc}", err=True)
            any_fail = True
            continue
        actions = "; ".join(result["actions"]) or "-"
        typer.echo(
            f"{key} (#{result['gh_number']}, {result['linked_count']} linked): {actions}"
        )
        for err in result["errors"]:
            typer.echo(f"  ERROR: {err}", err=True)
            any_fail = True

    if dry_run:
        typer.echo("\n(dry run - no changes written; use --apply to sync)")
    if any_fail:
        raise typer.Exit(code=1)


@gh_jira.command("backfill-github-from-jira")
def backfill_github_from_jira_cmd(
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
    jira_key: str = typer.Option(
        None, "--jira-key", help="Only process this key, e.g. FPDF-463"
    ),
    repo: list[str] = typer.Option(
        None, "--repo", help="Limit to repo(s); defaults to config"
    ),
    limit: int = typer.Option(0, "--limit", help="Cap processed items"),
    dry_run: bool = typer.Option(
        True, "--dry-run/--apply", help="Preview (default) or write"
    ),
) -> None:
    """GitHub <- Jira: backfill GitHub assignee from Jira (assignee only, fail-closed).

    Only acts when GitHub has no assignee, the Jira ticket is non-Done and
    assigned, and the Jira assignee maps to a known GitHub login.
    """
    config = _runtime_config(config)
    _load_dotenv(config.parent / ".env")
    cfg = load_config(config)
    gh = GitHubRestAdapter(cfg["github"]["org"], cfg["jira"].get("project_key", "FPDF"))
    jira = AcliJiraAdapter(
        cfg["jira"].get("acli_bin", "acli"), cfg["jira"]["project_key"]
    )
    repos = repo or cfg["github"]["repos"]

    try:
        jira_issues = jira._run_cli(
            [
                jira.acli_bin,
                "jira",
                "workitem",
                "search",
                "--jql",
                f"project = {cfg['jira']['project_key']}",
                "--limit",
                "600",
                "--json",
            ]
        )
    except AdapterError as exc:
        typer.echo(f"FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from None
    jira_index = build_jira_index(jira_issues if isinstance(jira_issues, list) else [])
    email_to_login = _email_to_login_map(cfg, config.parent)

    plans: list[dict] = []
    for r in repos:
        try:
            items = gh.paginate_issues(r, state="open")
        except AdapterError as exc:
            typer.echo(f"FAILED on {r}: {exc}", err=True)
            raise typer.Exit(code=1) from None
        for item in items:
            key = gh.key_in_title(item.get("title", ""))
            if not key or (jira_key and key.upper() != jira_key.upper()):
                continue
            plan = plan_backfill_github_from_jira(item, key, jira_index, email_to_login)
            plan["repo"] = r
            plans.append(plan)

    if limit:
        plans = plans[:limit]

    any_fail = False
    for plan in plans:
        if plan["action"] == "backfill":
            ok, msg = gh.add_assignee(
                plan["repo"], plan["gh_number"], plan["login"], dry_run=dry_run
            )
            status = msg if ok else f"ERROR: {msg}"
            any_fail = any_fail or not ok
        else:
            status = f"skip ({plan['reason']})"
        typer.echo(f"{plan['key']} #{plan['gh_number']}: {status}")

    if dry_run:
        typer.echo("\n(dry run - no changes written; use --apply to backfill)")
    if any_fail:
        raise typer.Exit(code=1)


jira_cmds = typer.Typer(help="Jira hierarchy restructuring that acli cannot perform.")
app.add_typer(jira_cmds, name="jira")


@jira_cmds.command("epic-to-story")
def epic_to_story_cmd(
    epic: str = typer.Argument(..., help="Epic key to convert, e.g. FPDF-625"),
    parent: str = typer.Option(
        ..., "--parent", help="Epic that becomes the new Story's parent, e.g. FPDF-261"
    ),
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
    dry_run: bool = typer.Option(
        True, "--dry-run/--apply", help="Preview (default) or write"
    ),
) -> None:
    """Convert an Epic to a Story under PARENT and its children to Sub-tasks.

    Uses the Jira bulk move API (acli cannot change hierarchy level). Fails
    closed on nested sub-tasks, non-Epic inputs, or cross-project keys, and
    re-reads Jira after --apply to verify. Never touches descriptions.
    """
    config = _runtime_config(config)
    _load_dotenv(config.parent / ".env")
    cfg = load_config(config)
    base_url = cfg.get("jira", {}).get("base_url") or os.environ.get(
        "JIRA_INSTANCE_URL"
    )
    email = os.environ.get("JIRA_EMAIL")
    token = os.environ.get("JIRA_API_TOKEN")
    if not base_url or not email or not token:
        raise AdapterError("Jira restructure requires URL, email, and API token")
    if not base_url.lower().startswith("https://"):
        raise AdapterError("Jira restructure requires an https base URL")
    project = os.environ.get("JIRA_MOD_PROJECT") or cfg["jira"]["project_key"]
    try:
        jira = JiraRestHierarchyAdapter(base_url, email, token, project)
        plan = plan_epic_to_story(jira, epic.upper(), parent.upper())
        for step in plan.steps:
            typer.echo(f"plan: {step.description}: {', '.join(step.issue_keys)}")
        for problem in plan.problems:
            typer.echo(f"BLOCKED: {problem}", err=True)
        if not plan.ok:
            raise typer.Exit(code=1)
        if dry_run:
            typer.echo("\n(dry run - no changes written; use --apply to convert)")
            return
        result = apply_plan(jira, plan)
    except AdapterError as exc:
        typer.echo(f"FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from None
    for message in result.messages:
        typer.echo(message)
    if not (result.applied and result.verified):
        typer.echo("Conversion incomplete or unverified; reread Jira.", err=True)
        raise typer.Exit(code=1)
    typer.echo("Converted and verified.")


@app.command()
def doctor(
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
) -> None:
    """Verify provider CLI auth and config without mutating anything.

    Checks that gh/glab/acli are installed and authenticated for the hosts
    this project targets, that omni-project.toml parses, and that the Jira
    API token is present. Read-only.
    """
    import shutil
    import subprocess

    ok = True

    config = _runtime_config(config)
    _load_dotenv(config.parent / ".env")

    def check(label: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        mark = "OK  " if passed else "FAIL"
        ok = ok and passed
        typer.echo(f"[{mark}] {label}" + (f" — {detail}" if detail else ""))

    def cli_present(name: str) -> bool:
        return shutil.which(name) is not None

    def run_quiet(argv: list[str]) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
            return r.returncode, (r.stdout + r.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    def run_quiet_env(argv: list[str], extra_env: dict[str, str]) -> tuple[int, str]:
        try:
            r = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=30,
                env={**os.environ, **extra_env},
            )
            return r.returncode, (r.stdout + r.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    typer.echo("omni-sync doctor\n")

    # --- CLIs installed ---
    gh_ok = cli_present("gh")
    glab_ok = cli_present("glab")
    acli_ok = cli_present("acli")
    check("gh installed", gh_ok)
    check("glab installed", glab_ok)
    check("acli installed", acli_ok)

    # --- gh auth (github.com + GitHub Enterprise) ---
    if gh_ok:
        public_host = os.environ.get("GITHUB_PUBLIC_HOST", "github.com")
        rc, _ = run_quiet(["gh", "auth", "status", "--hostname", public_host])
        check(f"gh authenticated ({public_host})", rc == 0)
        enterprise_host = os.environ.get("GITHUB_ENTERPRISE_HOST", "").strip()
        if enterprise_host:
            rc, _ = run_quiet(["gh", "auth", "status", "--hostname", enterprise_host])
            check(
                f"gh authenticated ({enterprise_host})",
                rc == 0,
                "" if rc == 0 else "run: gh auth login --hostname " + enterprise_host,
            )
        else:
            typer.echo(
                "[SKIP] gh authenticated (GitHub Enterprise) — "
                "set GITHUB_ENTERPRISE_HOST to check"
            )

    # --- glab auth ---
    if glab_ok:
        glab_host = os.environ.get("CLOUDGOV_GLAB_HOST", "workshop.cloud.gov")
        rc, _ = run_quiet(["glab", "auth", "status", "--hostname", glab_host])
        if rc != 0 and os.environ.get("GITLAB_TOKEN"):
            # glab auth status ignores GITLAB_TOKEN; confirm the env token works via an API call.
            rc, _ = run_quiet_env(["glab", "api", "user"], {"GITLAB_HOST": glab_host})
            detail = (
                "via GITLAB_TOKEN"
                if rc == 0
                else "GITLAB_TOKEN set but API call failed"
            )
            check(f"glab authenticated ({glab_host})", rc == 0, detail)
        else:
            check(
                f"glab authenticated ({glab_host})",
                rc == 0,
                "" if rc == 0 else "run: glab auth login --hostname " + glab_host,
            )

    # --- acli auth ---
    if acli_ok:
        rc, out = run_quiet(["acli", "jira", "auth", "status"])
        check("acli authenticated", rc == 0 and "Authenticated" in out)

    # --- betterleaks (secret scanning) ---
    bl_ok = cli_present("betterleaks")
    check(
        "betterleaks installed",
        bl_ok,
        "" if bl_ok else "secret scanning unavailable; see mise.toml",
    )

    # --- workspace + config ---
    ws = config.parent
    check(
        f"workspace found ({ws})",
        config.exists(),
        "" if config.exists() else "no omni-project.toml above CWD",
    )
    for name in missing_local_files(ws):
        check(f"local file present ({name})", False, "run: omni-sync init")

    try:
        cfg = load_config(config)
        check(f"config parses + validates ({config.name})", True)
        repos = cfg.get("github", {}).get("repos", [])
        check("config: github.repos non-empty", bool(repos), f"{len(repos)} repo(s)")
        check(
            "config: jira.project_key set", bool(cfg.get("jira", {}).get("project_key"))
        )
    except SystemExit as exc:
        check(f"config parses + validates ({config.name})", False, str(exc))

    # --- Jira token present (never printed) ---
    check(
        "JIRA_API_TOKEN in env",
        bool(os.environ.get("JIRA_API_TOKEN")),
        "set in .env (gitignored)"
        if os.environ.get("JIRA_API_TOKEN")
        else "copy .env.example to .env",
    )

    typer.echo("")
    if ok:
        typer.echo("All checks passed.")
    else:
        typer.echo("Some checks failed — see above.")
        raise typer.Exit(code=1)


@app.command("pr")
def pr(
    title: str,
    base: str = typer.Option(..., "--base", help="Base/target branch to merge into"),
    head: str = typer.Option(
        ..., "--head", help="Source branch containing the changes"
    ),
    body: str = typer.Option("", "--body", help="PR/MR description"),
    to: list[str] = typer.Option(
        ..., "--to", help="Targets: gh-tts, gh-enterprise, gl-cg"
    ),
    draft: bool = typer.Option(False, "--draft", help="Open as a draft"),
    assignee: list[str] = typer.Option(
        None,
        "--assignee",
        help="Email (mapped per host via users.toml) or username; repeatable",
    ),
) -> None:
    """Open the same pull/merge request across one or more GitHub/GitLab targets."""
    results: dict[str, str] = {}
    any_fail = False
    for target in to:
        adapter = _resolve_adapter(target)
        assignees = _resolve_assignees(target, assignee or [])
        try:
            url = adapter.create_pull_request(
                title, body, base=base, head=head, draft=draft, assignees=assignees
            )
        except AdapterError as exc:
            typer.echo(f"FAILED on {target}: {exc}", err=True)
            any_fail = True
            continue
        results[target] = url
        typer.echo(f"Opened on {target}: {url}")
    if any_fail or not results:
        raise typer.Exit(code=1)


@app.command()
def preflight(
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
) -> None:
    """Check that each configured target exists and is writable (read-only).

    Verifies repo/project visibility, issues enabled, and write access per
    target so a create/sync fails fast with a clear message instead of a raw
    CLI error mid-run. Targets resolve from env vars (as `omni-sync create`).
    """
    config = _runtime_config(config)
    _load_dotenv(config.parent / ".env")
    cfg = load_config(config)
    results = []

    enterprise_repo = os.environ.get("GH_ENTERPRISE_REPO")
    if enterprise_repo:
        try:
            enterprise_host = resolve_github_enterprise_host()
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        results.append(check_github(enterprise_host, enterprise_repo))
    tts = os.environ.get("GH_TTS_REPO")
    if tts:
        results.append(
            check_github(os.environ.get("GITHUB_PUBLIC_HOST", "github.com"), tts)
        )
    gitlab_host, glcg = resolve_gitlab_target(cfg)
    if glcg:
        results.append(check_gitlab(gitlab_host, glcg))
    jira_project = os.environ.get("JIRA_MOD_PROJECT") or cfg.get("jira", {}).get(
        "project_key"
    )
    if jira_project:
        results.append(
            check_jira(cfg.get("jira", {}).get("acli_bin", "acli"), jira_project)
        )

    if not results:
        typer.echo(
            "No targets configured in omni-project.toml or environment overrides",
            err=True,
        )
        raise typer.Exit(code=1)

    any_fail = False
    for r in results:
        mark = "OK  " if r.ok else "FAIL"
        any_fail = any_fail or not r.ok
        typer.echo(f"[{mark}] {r.target} {r.resource}: {r.detail}")

    if any_fail:
        raise typer.Exit(code=1)


@app.command()
def mirror(
    source_ref: str = typer.Option(
        "HEAD",
        "--source-ref",
        "--ref",
        help="Source Git ref; defaults to checked-out HEAD",
    ),
    destination: str = typer.Option(
        "main", "--destination", help="Destination branch name"
    ),
    to: list[str] = typer.Option(
        None, "--to", help="Mirror target names; defaults to every resolved remote"
    ),
    remote: list[str] = typer.Option(
        None, "--remote", help="NAME=URL mirror; repeatable and overrides config"
    ),
    repository: Path = typer.Option(
        Path("."), "--repository", help="Source Git repository directory"
    ),
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
    dry_run: bool = typer.Option(
        True, "--dry-run/--apply", help="Preview (default) or push"
    ),
    batch: bool = typer.Option(
        False,
        "--batch",
        help="Non-interactive: fail fast instead of prompting for SSH passphrase",
    ),
    allow_non_head: bool = typer.Option(
        False,
        "--allow-non-head",
        help="Allow a source ref different from checked-out HEAD",
    ),
    allow_existing: bool = typer.Option(
        False,
        "--allow-existing",
        help="Allow pushing to an existing destination after history review",
    ),
) -> None:
    """Push one exact commit to one or more mirror destinations.

    Auth works the same whether a remote is HTTPS (gh web session / credential
    helper) or SSH (agent/keychain) -- the command does not depend on either.
    Remotes come from --remote NAME=URL or the project mirror table. Existing
    destination branches and non-HEAD source refs fail closed by default.
    """
    repository = repository.resolve()
    if not (repository / ".git").exists():
        raise typer.BadParameter(f"not a Git repository: {repository}")
    remotes: dict[str, str] = {}
    if config is not None or not remote:
        config = _runtime_config(config)
        remotes.update(load_config(config).get("mirror", {}))
    for assignment in remote or []:
        name, separator, url = assignment.partition("=")
        if not separator or not name or not url:
            raise typer.BadParameter("remote must be NAME=URL")
        remotes[name] = url
    if not remotes:
        typer.echo("No [mirror] remotes configured in omni-project.toml", err=True)
        raise typer.Exit(code=1)

    targets = to or sorted(remotes)
    results = GitMirror(remotes, cwd=str(repository), batch=batch).push(
        source_ref,
        destination,
        targets,
        dry_run=dry_run,
        allow_non_head=allow_non_head,
        allow_existing=allow_existing,
    )

    any_fail = False
    for r in results:
        mark = "OK  " if r.ok else "FAIL"
        any_fail = any_fail or not r.ok
        typer.echo(f"[{mark}] {r.remote} ({r.url or '—'}): {r.message}")

    if dry_run:
        typer.echo("\n(dry run - nothing pushed; use --apply to push)")
    if any_fail:
        raise typer.Exit(code=1)


@app.command()
def bench(
    target: str = typer.Option("jira-mod", "--target", help="Target to benchmark"),
    issue_id: str = typer.Option(
        ..., "--id", help="An existing issue/ticket id to read"
    ),
    runs: int = typer.Option(3, "--runs", help="Repetitions for latency sampling"),
) -> None:
    """Measure CLI invocation count and latency for a read of one issue.

    Attaches a CliMetrics collector to the adapter and performs the full
    `get_issue` path, which for the acli Jira adapter must stay at exactly ONE
    `workitem view` call per key (regression guard — it used to be 4).
    """
    from harness.adapters.base import CliMetrics
    from harness.testing.bench import OpMetric, render_matrix

    config = _runtime_config()
    _load_dotenv(config.parent / ".env")

    def build_adapter():
        # Jira benchmarking uses the same GovCloud acli adapter as create and
        # the gh-jira flow.
        if target == "jira-mod":
            cfg = load_config(config)
            return AcliJiraAdapter(
                cfg["jira"].get("acli_bin", "acli"), cfg["jira"]["project_key"]
            )
        return _resolve_adapter(target)

    metrics = CliMetrics()
    # Fresh adapter per run so the per-key view cache does not mask repeat
    # work -- we want to measure a cold get_issue each time.
    for _ in range(max(1, runs)):
        adapter = build_adapter()
        adapter.metrics = metrics
        try:
            adapter.get_issue(issue_id)
        except AdapterError as exc:
            typer.echo(f"FAILED: {exc}", err=True)
            raise typer.Exit(code=1) from None

    calls_per_run = metrics.count // max(1, runs)
    op = OpMetric(
        provider=target,
        operation="get_issue",
        calls=calls_per_run,
        latencies=[s for _, s in metrics.calls],
    )
    typer.echo(render_matrix([op]))
    typer.echo(
        f"\nTotal CLI calls: {metrics.count} over {runs} run(s) = {calls_per_run}/run"
    )


@app.command()
def init(
    force: bool = typer.Option(False, "--force", help="Overwrite existing files"),
    directory: Path | None = typer.Option(
        None,
        "--directory",
        help="Write into this directory instead of discovering a workspace",
    ),
    project: list[str] = typer.Option(
        None, "--project", help="Project PATH=TOML_VALUE; repeatable"
    ),
    user: list[str] = typer.Option(
        None, "--user", help="Roster EMAIL.FIELD=TOML_VALUE; repeatable"
    ),
    group: list[str] = typer.Option(
        None, "--group", help="Roster SLUG.FIELD=TOML_VALUE; repeatable"
    ),
    team: list[str] = typer.Option(
        None,
        "--team",
        help="Role-aware team SLUG.FIELD=TOML_VALUE; repeatable",
    ),
    github_org: str | None = typer.Option(None, "--github-org"),
    github_repo: list[str] = typer.Option(None, "--github-repo", help="Repeatable"),
    github_project_number: int | None = typer.Option(None, "--github-project-number"),
    jira_project_key: str | None = typer.Option(None, "--jira-project-key"),
    jira_base_url: str | None = typer.Option(None, "--jira-base-url"),
    gitlab_host: str | None = typer.Option(None, "--gitlab-host"),
    gitlab_project: str | None = typer.Option(None, "--gitlab-project"),
    sync_labels: bool | None = typer.Option(None, "--sync-labels/--no-sync-labels"),
    sync_assignee: bool | None = typer.Option(
        None, "--sync-assignee/--no-sync-assignee"
    ),
    sync_milestone: bool | None = typer.Option(
        None, "--sync-milestone/--no-sync-milestone"
    ),
    append_updates: bool | None = typer.Option(
        None, "--append-updates/--no-append-updates"
    ),
    label: list[str] = typer.Option(
        None, "--label", help="GitHub-label=Jira-label; repeatable"
    ),
    always_apply_jira_label: list[str] = typer.Option(
        None, "--always-apply-jira-label", help="Repeatable"
    ),
) -> None:
    """Create project and local config files from flags or templates.

    PATH values use dotted TOML paths. Values use TOML syntax, for example:
    --project 'github.repos=["repo"]'. Secret values are never accepted.
    """
    ws = directory.resolve() if directory else find_workspace()
    if not ws.is_dir():
        raise typer.BadParameter(f"directory does not exist: {ws}")
    created, skipped = [], []
    project = list(project or [])
    user = list(user or [])
    group = list(group or [])
    team = list(team or [])
    label = list(label or [])
    convenience = {
        "github.org": github_org,
        "github.repos": github_repo or None,
        "github.project_number": github_project_number,
        "jira.project_key": jira_project_key,
        "jira.base_url": jira_base_url,
        "gitlab.host": gitlab_host,
        "gitlab.project": gitlab_project,
        "sync.sync_labels": sync_labels,
        "sync.sync_assignee": sync_assignee,
        "sync.sync_milestone": sync_milestone,
        "sync.append_updates": append_updates,
        "always_apply.jira_labels": always_apply_jira_label or None,
    }
    project.extend(
        toml_assignment(path, value)
        for path, value in convenience.items()
        if value is not None
    )
    for mapping in label:
        source, separator, destination = mapping.partition("=")
        if not separator or not source or not destination:
            raise typer.BadParameter("label must be GitHub-label=Jira-label")
        project.append(map_assignment("labels", source, destination))

    files = list(LOCAL_ONLY)
    if project:
        files.insert(0, "omni-project.toml")
    generated = {
        "omni-project.toml": lambda: build_project_toml(project),
        "users.toml": lambda: (
            build_users_toml(user, group, team)
            if user or group or team
            else resource_text(template_name("users.toml"))
        ),
        ".env": lambda: resource_text(template_name(".env")),
    }
    try:
        contents = {name: generated[name]() for name in files}
    except (ValueError, SystemExit) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    writes: list[tuple[Path, str]] = []
    for name in files:
        dest = ws / name
        if dest.exists() and not force:
            skipped.append(name)
            continue
        writes.append((dest, contents[name]))

    staged: list[tuple[Path, Path]] = []
    try:
        for dest, content in writes:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=ws, delete=False
            ) as handle:
                handle.write(content)
                staged.append((Path(handle.name), dest))
        for temporary, dest in staged:
            temporary.replace(dest)
            created.append(dest.name)
    except OSError as exc:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
        typer.echo(f"failed to write configuration: {exc}", err=True)
        raise typer.Exit(code=1) from None

    for name in created:
        typer.echo(f"created {ws / name}")
    for name in skipped:
        typer.echo(f"skipped {name} (exists; use --force to overwrite)")
    if created:
        typer.echo(
            "\nConfiguration created and validated. Populate .env secrets securely; "
            "users.toml and .env remain local-only."
        )


@app.command()
def validate(
    config: Path | None = typer.Option(
        None, "--config", help="Path to omni-project.toml"
    ),
    users: Path | None = typer.Option(None, "--users", help="Path to users.toml"),
) -> None:
    """Validate project and roster TOML without contacting providers."""
    config = _runtime_config(config)
    load_config(config)
    UserRoster.load(users.resolve() if users else config.parent / "users.toml")
    typer.echo(f"valid: {config}")
    typer.echo(f"valid: {users.resolve() if users else config.parent / 'users.toml'}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
