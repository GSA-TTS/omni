import json

import pytest
from typer.testing import CliRunner

from harness import cli
from harness.adapters.base import AdapterError
from harness.adapters.jira_rest import (
    IssueHierarchy,
    IssueTypeInfo,
    JiraRestHierarchyAdapter,
)
from harness.engine.restructure import apply_plan, plan_epic_to_story, verify_plan

TYPES = [
    IssueTypeInfo("10013", "Sub-task", -1, True),
    IssueTypeInfo("10004", "Story", 0, False),
    IssueTypeInfo("10000", "Epic", 1, False),
]


def _h(key, type_id, name, level, *, parent=None, subtasks=(), subtask=False):
    return IssueHierarchy(
        key=key,
        project_key="TEST",
        type_id=type_id,
        type_name=name,
        hierarchy_level=level,
        is_subtask=subtask,
        parent_key=parent,
        subtask_keys=tuple(subtasks),
    )


class FakeJira:
    project_key = "TEST"

    def __init__(self, issues, children, task_status="COMPLETE"):
        self.issues = dict(issues)
        self._children = children
        self.task_status = task_status
        self.moves = []

    def issue_types(self):
        return TYPES

    def describe(self, key):
        if key not in self.issues:
            raise AdapterError("missing")
        return self.issues[key]

    def children(self, parent_key):
        return self._children

    def bulk_move(self, keys, *, type_id, parent_key):
        self.moves.append((list(keys), type_id, parent_key))
        return f"task-{len(self.moves)}"

    def wait_for_task(self, task_id):
        if self.task_status == "COMPLETE":
            for keys, type_id, parent in self.moves[-1:]:
                tname = next(t.name for t in TYPES if t.id == type_id)
                for key in keys:
                    old = self.issues[key]
                    self.issues[key] = IssueHierarchy(
                        **{
                            **old.__dict__,
                            "type_id": type_id,
                            "type_name": tname,
                            "parent_key": parent,
                        }
                    )
        return self.task_status


def _fixture(**kw):
    epic = _h("TEST-2", "10000", "Epic", 1)
    parent = _h("TEST-1", "10000", "Epic", 1)
    kids = [_h("TEST-3", "10004", "Story", 0, parent="TEST-2")]
    return FakeJira({"TEST-2": epic, "TEST-1": parent, "TEST-3": kids[0]}, kids, **kw)


def test_plan_orders_epic_before_children():
    plan = plan_epic_to_story(_fixture(), "TEST-2", "TEST-1")
    assert plan.ok
    assert [s.issue_keys for s in plan.steps] == [["TEST-2"], ["TEST-3"]]
    assert [s.type_name for s in plan.steps] == ["Story", "Sub-task"]
    assert [s.parent_key for s in plan.steps] == ["TEST-1", "TEST-2"]


def test_plan_blocks_non_epic_input():
    jira = _fixture()
    jira.issues["TEST-2"] = _h("TEST-2", "10004", "Story", 0)
    plan = plan_epic_to_story(jira, "TEST-2", "TEST-1")
    assert not plan.ok
    assert any("not an Epic" in p for p in plan.problems)


def test_plan_blocks_child_with_existing_subtasks():
    jira = _fixture()
    jira._children = [_h("TEST-3", "10004", "Story", 0, subtasks=["TEST-9"])]
    plan = plan_epic_to_story(jira, "TEST-2", "TEST-1")
    assert any("cannot nest" in p for p in plan.problems)


def test_plan_blocks_missing_parent_and_non_epic_parent():
    jira = _fixture()
    del jira.issues["TEST-1"]
    assert not plan_epic_to_story(jira, "TEST-2", "TEST-1").ok
    jira.issues["TEST-1"] = _h("TEST-1", "10004", "Story", 0)
    plan = plan_epic_to_story(jira, "TEST-2", "TEST-1")
    assert any("needs an Epic parent" in p for p in plan.problems)


def test_plan_blocks_cross_project_key():
    jira = _fixture()
    jira.issues["TEST-1"] = IssueHierarchy(
        **{**jira.issues["TEST-1"].__dict__, "project_key": "OTHER"}
    )
    plan = plan_epic_to_story(jira, "TEST-2", "TEST-1")
    assert any("outside project" in p for p in plan.problems)


def test_apply_runs_steps_and_verifies():
    jira = _fixture()
    result = apply_plan(jira, plan_epic_to_story(jira, "TEST-2", "TEST-1"))
    assert result.applied and result.verified
    assert [m[2] for m in jira.moves] == ["TEST-1", "TEST-2"]


def test_apply_stops_after_failed_task():
    jira = _fixture(task_status="FAILED")
    result = apply_plan(jira, plan_epic_to_story(jira, "TEST-2", "TEST-1"))
    assert not result.applied
    assert len(jira.moves) == 1


def test_apply_refuses_blocked_plan():
    jira = _fixture()
    plan = plan_epic_to_story(jira, "TEST-2", "TEST-2")
    with pytest.raises(AdapterError):
        apply_plan(jira, plan)
    assert jira.moves == []


def test_verify_reports_drift():
    jira = _fixture()
    plan = plan_epic_to_story(jira, "TEST-2", "TEST-1")
    ok, problems = verify_plan(jira, plan)
    assert not ok and problems


class _Resp:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_bulk_move_payload_and_task_id(mocker):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["body"] = json.loads(request.data)
        return _Resp({"taskId": "77"})

    mocker.patch("urllib.request.urlopen", side_effect=fake_urlopen)
    adapter = JiraRestHierarchyAdapter("https://jira.example", "u", "t", "TEST")
    task = adapter.bulk_move(["TEST-3"], type_id="10013", parent_key="TEST-2")
    assert task == "77"
    assert seen["url"].endswith("/rest/api/3/bulk/issues/move")
    mapping = seen["body"]["targetToSourcesMapping"]["TEST,10013,TEST-2"]
    assert mapping["issueIdsOrKeys"] == ["TEST-3"]
    assert seen["body"]["sendBulkNotification"] is False
    assert "description" not in json.dumps(seen["body"])


def test_wait_for_task_polls_until_terminal(mocker):
    states = iter(
        [{"status": "ENQUEUED"}, {"status": "RUNNING"}, {"status": "COMPLETE"}]
    )
    mocker.patch(
        "urllib.request.urlopen", side_effect=lambda r, timeout: _Resp(next(states))
    )
    adapter = JiraRestHierarchyAdapter("https://jira.example", "u", "t", "TEST")
    sleeps = []
    assert adapter.wait_for_task("1", sleep=sleeps.append) == "COMPLETE"
    assert len(sleeps) == 2


def test_wait_for_task_times_out(mocker):
    mocker.patch(
        "urllib.request.urlopen",
        side_effect=lambda r, timeout: _Resp({"status": "RUNNING"}),
    )
    adapter = JiraRestHierarchyAdapter("https://jira.example", "u", "t", "TEST")
    with pytest.raises(AdapterError):
        adapter.wait_for_task("1", timeout=2, interval=1, sleep=lambda s: None)


def test_children_follows_pagination(mocker):
    pages = iter(
        [
            {"issues": [{"key": "TEST-3", "fields": {}}], "nextPageToken": "abc"},
            {"issues": [{"key": "TEST-4", "fields": {}}]},
        ]
    )
    mocker.patch(
        "urllib.request.urlopen", side_effect=lambda r, timeout: _Resp(next(pages))
    )
    adapter = JiraRestHierarchyAdapter("https://jira.example", "u", "t", "TEST")
    assert [c.key for c in adapter.children("TEST-2")] == ["TEST-3", "TEST-4"]


def _cli_env(mocker, monkeypatch, tmp_path, jira):
    monkeypatch.setenv("JIRA_INSTANCE_URL", "https://jira.example")
    monkeypatch.setenv("JIRA_EMAIL", "u@example")
    monkeypatch.setenv("JIRA_API_TOKEN", "token")
    mocker.patch.object(
        cli, "_runtime_config", return_value=tmp_path / "omni-project.toml"
    )
    mocker.patch.object(cli, "_load_dotenv")
    mocker.patch.object(
        cli, "load_config", return_value={"jira": {"project_key": "TEST"}}
    )
    mocker.patch.object(cli, "JiraRestHierarchyAdapter", return_value=jira)


def test_cli_dry_run_writes_nothing(mocker, monkeypatch, tmp_path):
    jira = _fixture()
    _cli_env(mocker, monkeypatch, tmp_path, jira)
    result = CliRunner().invoke(
        cli.app, ["jira", "epic-to-story", "TEST-2", "--parent", "TEST-1"]
    )
    assert result.exit_code == 0, result.output
    assert "dry run" in result.output
    assert jira.moves == []


def test_cli_apply_converts_and_verifies(mocker, monkeypatch, tmp_path):
    jira = _fixture()
    _cli_env(mocker, monkeypatch, tmp_path, jira)
    result = CliRunner().invoke(
        cli.app, ["jira", "epic-to-story", "TEST-2", "--parent", "TEST-1", "--apply"]
    )
    assert result.exit_code == 0, result.output
    assert "Converted and verified" in result.output
    assert len(jira.moves) == 2


def test_cli_blocked_plan_exits_nonzero_without_writes(mocker, monkeypatch, tmp_path):
    jira = _fixture()
    jira.issues["TEST-2"] = _h("TEST-2", "10004", "Story", 0)
    _cli_env(mocker, monkeypatch, tmp_path, jira)
    result = CliRunner().invoke(
        cli.app, ["jira", "epic-to-story", "TEST-2", "--parent", "TEST-1", "--apply"]
    )
    assert result.exit_code == 1
    assert jira.moves == []
