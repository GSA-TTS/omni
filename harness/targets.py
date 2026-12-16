"""Resolve configured provider targets with explicit environment overrides."""

from __future__ import annotations

import os
from collections.abc import Mapping

GITHUB_ENTERPRISE_HOST_ENV = "GITHUB_ENTERPRISE_HOST"


def resolve_github_enterprise_host(environ: Mapping[str, str] | None = None) -> str:
    """Return the configured GitHub Enterprise host; there is no default."""
    env = os.environ if environ is None else environ
    host = env.get(GITHUB_ENTERPRISE_HOST_ENV, "").strip()
    if not host:
        raise ValueError(
            f"Set {GITHUB_ENTERPRISE_HOST_ENV} to use the gh-enterprise target"
        )
    return host


def resolve_gitlab_target(
    cfg: dict,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    """Return GitLab host/project; environment values override project config."""
    env = os.environ if environ is None else environ
    gitlab = cfg.get("gitlab", {})
    host = env.get("CLOUDGOV_GLAB_HOST") or gitlab.get("host") or "workshop.cloud.gov"
    project = env.get("GL_CG_REPO") or gitlab.get("project")
    return host, project
