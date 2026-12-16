import pytest
import typer

from harness import cli
from harness.adapters.acli_jira import AcliJiraAdapter
from harness.adapters.gitlab import GitLabAdapter


def test_resolve_gitlab_adapter_uses_project_config(mocker, monkeypatch, tmp_path):
    monkeypatch.delenv("GL_CG_REPO", raising=False)
    monkeypatch.delenv("CLOUDGOV_GLAB_HOST", raising=False)
    mocker.patch.object(cli, "_load_dotenv")
    mocker.patch.object(
        cli, "_runtime_config", return_value=tmp_path / "omni-project.toml"
    )
    mocker.patch.object(
        cli,
        "load_config",
        return_value={"gitlab": {"host": "gitlab.example", "project": "group/project"}},
    )

    adapter = cli._resolve_adapter("gl-cg")

    assert isinstance(adapter, GitLabAdapter)
    assert adapter.host == "gitlab.example"
    assert adapter.repo == "group/project"


def test_resolve_gitlab_adapter_environment_overrides_config(
    mocker, monkeypatch, tmp_path
):
    monkeypatch.setenv("GL_CG_REPO", "override/project")
    monkeypatch.setenv("CLOUDGOV_GLAB_HOST", "override.example")
    mocker.patch.object(cli, "_load_dotenv")
    mocker.patch.object(
        cli, "_runtime_config", return_value=tmp_path / "omni-project.toml"
    )
    mocker.patch.object(
        cli,
        "load_config",
        return_value={
            "gitlab": {"host": "configured.example", "project": "configured/project"}
        },
    )

    adapter = cli._resolve_adapter("gl-cg")

    assert adapter.host == "override.example"
    assert adapter.repo == "override/project"


def test_resolve_jira_adapter_uses_acli_and_configured_project(
    mocker, monkeypatch, tmp_path
):
    monkeypatch.delenv("JIRA_MOD_PROJECT", raising=False)
    mocker.patch.object(cli, "_load_dotenv")
    mocker.patch.object(
        cli, "_runtime_config", return_value=tmp_path / "omni-project.toml"
    )
    mocker.patch.object(
        cli,
        "load_config",
        return_value={"jira": {"project_key": "FPDF", "acli_bin": "custom-acli"}},
    )

    adapter = cli._resolve_adapter("jira-mod")

    assert isinstance(adapter, AcliJiraAdapter)
    assert adapter.acli_bin == "custom-acli"
    assert adapter.project_key == "FPDF"


def test_resolve_jira_adapter_honors_project_environment_override(
    mocker, monkeypatch, tmp_path
):
    monkeypatch.setenv("JIRA_MOD_PROJECT", "OVERRIDE")
    mocker.patch.object(cli, "_load_dotenv")
    mocker.patch.object(
        cli, "_runtime_config", return_value=tmp_path / "omni-project.toml"
    )
    mocker.patch.object(
        cli,
        "load_config",
        return_value={"jira": {"project_key": "FPDF"}},
    )

    adapter = cli._resolve_adapter("jira-mod")

    assert isinstance(adapter, AcliJiraAdapter)
    assert adapter.acli_bin == "acli"
    assert adapter.project_key == "OVERRIDE"


def test_resolve_github_enterprise_adapter_uses_configured_host(mocker, monkeypatch):
    monkeypatch.setenv("GITHUB_ENTERPRISE_HOST", "ghe.example.invalid")
    monkeypatch.setenv("GH_ENTERPRISE_REPO", "org/repo")
    mocker.patch.object(cli, "_load_dotenv")

    adapter = cli._resolve_adapter("gh-enterprise")

    assert adapter.host == "ghe.example.invalid"
    assert adapter.repo == "org/repo"


def test_resolve_github_enterprise_adapter_fails_closed_without_host(
    mocker, monkeypatch
):
    monkeypatch.delenv("GITHUB_ENTERPRISE_HOST", raising=False)
    monkeypatch.setenv("GH_ENTERPRISE_REPO", "org/repo")
    mocker.patch.object(cli, "_load_dotenv")

    with pytest.raises(typer.BadParameter, match="GITHUB_ENTERPRISE_HOST"):
        cli._resolve_adapter("gh-enterprise")
