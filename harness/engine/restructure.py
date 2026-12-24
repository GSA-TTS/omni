"""Plan and apply conversion of a legacy Epic into a Story with Sub-tasks.

Jira's hierarchy cannot be changed by plain field edits, so the conversion uses
the bulk move API in two ordered steps: the Epic becomes a Story under the new
parent Epic, then its direct children become Sub-tasks of that Story. The plan
is built entirely from reads and fails closed on anything it cannot convert
without losing information (nested sub-tasks, cross-project keys, wrong levels).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from harness.adapters.base import AdapterError
from harness.adapters.jira_rest import (
    IssueHierarchy,
    IssueTypeInfo,
    JiraRestHierarchyAdapter,
)

_STORY_LEVEL = 0
_EPIC_LEVEL = 1


@dataclass
class MoveStep:
    description: str
    issue_keys: list[str]
    type_id: str
    type_name: str
    parent_key: str


@dataclass
class RestructurePlan:
    epic_key: str
    new_parent_key: str
    steps: list[MoveStep] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class RestructureResult:
    plan: RestructurePlan
    applied: bool
    verified: bool
    messages: list[str] = field(default_factory=list)


def _read(
    jira: JiraRestHierarchyAdapter, key: str, plan: RestructurePlan
) -> IssueHierarchy | None:
    try:
        return jira.describe(key)
    except AdapterError:
        plan.problems.append(f"{key} does not exist or is not visible")
        return None


def _pick_type(
    types: list[IssueTypeInfo], name: str, *, subtask: bool
) -> IssueTypeInfo | None:
    return next(
        (
            t
            for t in types
            if t.name.lower() == name.lower() and t.is_subtask == subtask
        ),
        None,
    )


def plan_epic_to_story(
    jira: JiraRestHierarchyAdapter,
    epic_key: str,
    new_parent_key: str,
    *,
    story_type: str = "Story",
    subtask_type: str = "Sub-task",
) -> RestructurePlan:
    """Build a read-only plan; `plan.problems` lists every reason it cannot run."""
    plan = RestructurePlan(epic_key=epic_key, new_parent_key=new_parent_key)
    types = jira.issue_types()
    story = _pick_type(types, story_type, subtask=False)
    sub = _pick_type(types, subtask_type, subtask=True)
    if story is None or story.hierarchy_level != _STORY_LEVEL:
        plan.problems.append(
            f"Issue type {story_type!r} is not a standard level-0 type"
        )
    if sub is None:
        plan.problems.append(f"Sub-task type {subtask_type!r} not found in project")

    epic = _read(jira, epic_key, plan)
    parent = _read(jira, new_parent_key, plan)
    if epic is None or parent is None or story is None or sub is None:
        return plan

    _check_epic(plan, epic, parent, jira.project_key)
    children = jira.children(epic_key)
    _check_children(plan, children)
    if plan.problems:
        return plan

    plan.steps.append(
        MoveStep(
            f"Convert {epic_key} from {epic.type_name} to {story.name} under {new_parent_key}",
            [epic_key],
            story.id,
            story.name,
            new_parent_key,
        )
    )
    if children:
        plan.steps.append(
            MoveStep(
                f"Convert {len(children)} child(ren) of {epic_key} to {sub.name}",
                [c.key for c in children],
                sub.id,
                sub.name,
                epic_key,
            )
        )
    return plan


def _check_epic(
    plan: RestructurePlan, epic: IssueHierarchy, parent: IssueHierarchy, project: str
) -> None:
    if epic.hierarchy_level != _EPIC_LEVEL or epic.is_subtask:
        plan.problems.append(
            f"{epic.key} is {epic.type_name}, not an Epic; nothing to convert"
        )
    if parent.hierarchy_level != _EPIC_LEVEL:
        plan.problems.append(
            f"New parent {parent.key} is {parent.type_name}; a Story needs an Epic parent"
        )
    if parent.key == epic.key:
        plan.problems.append("New parent must differ from the epic being converted")
    for item in (epic, parent):
        if item.project_key and item.project_key != project:
            plan.problems.append(f"{item.key} is outside project {project}")


def _check_children(plan: RestructurePlan, children: list[IssueHierarchy]) -> None:
    for child in children:
        if child.hierarchy_level != _STORY_LEVEL or child.is_subtask:
            plan.problems.append(
                f"Child {child.key} is {child.type_name}; only Story-level children convert"
            )
        if child.subtask_keys:
            plan.problems.append(
                f"Child {child.key} already has sub-tasks; Jira cannot nest sub-tasks"
            )


def apply_plan(
    jira: JiraRestHierarchyAdapter, plan: RestructurePlan
) -> RestructureResult:
    """Execute steps in order, stopping at the first failure, then re-read to verify."""
    result = RestructureResult(plan=plan, applied=False, verified=False)
    if not plan.ok:
        raise AdapterError("Refusing to apply a plan with unresolved problems")
    for step in plan.steps:
        task_id = jira.bulk_move(
            step.issue_keys, type_id=step.type_id, parent_key=step.parent_key
        )
        status = jira.wait_for_task(task_id)
        result.messages.append(f"{step.description}: task {task_id} {status}")
        if status != "COMPLETE":
            return result
    result.applied = True
    result.verified, problems = verify_plan(jira, plan)
    result.messages.extend(problems)
    return result


def verify_plan(
    jira: JiraRestHierarchyAdapter, plan: RestructurePlan
) -> tuple[bool, list[str]]:
    """Re-read Jira and confirm each step's keys have the intended type and parent."""
    problems: list[str] = []
    for step in plan.steps:
        for key in step.issue_keys:
            try:
                item = jira.describe(key)
            except AdapterError:
                problems.append(f"verify: {key} not readable")
                continue
            if item.type_id != step.type_id or item.parent_key != step.parent_key:
                problems.append(
                    f"verify: {key} is {item.type_name} under {item.parent_key}, "
                    f"expected {step.type_name} under {step.parent_key}"
                )
    return not problems, problems
