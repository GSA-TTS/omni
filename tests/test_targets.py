import pytest

from harness.targets import resolve_github_enterprise_host, resolve_gitlab_target


def test_github_enterprise_host_uses_environment():
    env = {"GITHUB_ENTERPRISE_HOST": "ghe.example.invalid"}
    assert resolve_github_enterprise_host(env) == "ghe.example.invalid"


@pytest.mark.parametrize("env", [{}, {"GITHUB_ENTERPRISE_HOST": "  "}])
def test_github_enterprise_host_fails_closed_without_default(env):
    with pytest.raises(ValueError, match="GITHUB_ENTERPRISE_HOST"):
        resolve_github_enterprise_host(env)


def test_gitlab_target_uses_project_config():
    cfg = {"gitlab": {"host": "gitlab.example", "project": "group/project"}}
    assert resolve_gitlab_target(cfg, {}) == ("gitlab.example", "group/project")


def test_gitlab_target_environment_overrides_project_config():
    cfg = {"gitlab": {"host": "configured.example", "project": "configured/project"}}
    env = {"CLOUDGOV_GLAB_HOST": "override.example", "GL_CG_REPO": "override/project"}
    assert resolve_gitlab_target(cfg, env) == ("override.example", "override/project")


def test_gitlab_target_has_safe_host_default():
    assert resolve_gitlab_target({}, {}) == ("workshop.cloud.gov", None)
