"""Read-only Jira REST adapter used when the local `acli` is unavailable."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from urllib.parse import quote

from harness.adapters.acli_jira import build_jql, issues_from_search
from harness.adapters.base import AdapterError
from harness.models import IssueQuery, OpenIssue

_MAX_PAGE_SIZE = 100
_HIERARCHY_FIELDS = ["issuetype", "parent", "project", "subtasks", "status"]
_TERMINAL_TASK_STATES = {"COMPLETE", "FAILED", "CANCELLED", "DEAD"}


@dataclass(frozen=True)
class IssueTypeInfo:
    id: str
    name: str
    hierarchy_level: int
    is_subtask: bool


@dataclass(frozen=True)
class IssueHierarchy:
    """Hierarchy-relevant facts about one Jira issue (never its description)."""

    key: str
    project_key: str
    type_id: str
    type_name: str
    hierarchy_level: int
    is_subtask: bool
    parent_key: str | None
    subtask_keys: tuple[str, ...]


class JiraRestBoardAdapter:
    """Fetch Jira board results with environment-injected Basic credentials.

    This adapter is intentionally read-only. It is only used by the board
    context command as a fallback for an unavailable or unauthenticated `acli`.
    """

    def __init__(self, base_url: str, email: str, token: str, project_key: str):
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.token = token
        self.project_key = project_key

    def list_issues(self, query: IssueQuery) -> list[OpenIssue]:
        if "@me" in query.users:
            account_id = self._account_id()
            query = replace(
                query,
                users=tuple(
                    account_id if user == "@me" else user for user in query.users
                ),
            )
        payload = {
            "jql": build_jql(self.project_key, query),
            "fields": ["key", "summary", "description", "labels"],
        }
        issues: list[OpenIssue] = []
        next_page_token: str | None = None

        while len(issues) < query.limit:
            page_size = min(_MAX_PAGE_SIZE, query.limit - len(issues))
            page_payload = {**payload, "maxResults": page_size}
            if next_page_token is not None:
                page_payload["nextPageToken"] = next_page_token
            page = self._request("POST", "/rest/api/3/search/jql", page_payload)
            page_issues = issues_from_search(page, self.base_url)
            issues.extend(page_issues[: query.limit - len(issues)])
            next_page_token = page.get("nextPageToken")
            if (
                not page_issues
                or not isinstance(next_page_token, str)
                or not next_page_token
            ):
                break

        return issues

    def _account_id(self) -> str:
        """Resolve the authenticated user; `currentUser()` is unreliable over REST."""
        account_id = self._request("GET", "/rest/api/3/myself").get("accountId")
        if not isinstance(account_id, str) or not account_id:
            raise AdapterError("Jira REST /myself returned no accountId")
        return account_id

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        authorization = base64.b64encode(f"{self.email}:{self.token}".encode()).decode(
            "ascii"
        )
        headers = {
            "Accept": "application/json",
            "Authorization": f"Basic {authorization}",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode() if payload is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise AdapterError("Jira REST board query failed") from exc
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise AdapterError("Jira REST board query failed") from exc
        if not isinstance(data, dict):
            raise AdapterError("Unexpected Jira REST response")
        return data


class JiraRestHierarchyAdapter(JiraRestBoardAdapter):
    """Narrow Jira REST adapter for verified parent reassignment only."""

    def get_hierarchy(self, issue_id: str) -> tuple[str, str | None]:
        data = self._request(
            "GET",
            f"/rest/api/3/issue/{quote(issue_id, safe='')}?fields=issuetype,parent",
        )
        fields = data.get("fields") or {}
        issue_type = (fields.get("issuetype") or {}).get("name")
        parent = (fields.get("parent") or {}).get("key")
        if not isinstance(issue_type, str) or not issue_type:
            raise AdapterError("Jira hierarchy read returned no issue type")
        if parent is not None and not isinstance(parent, str):
            raise AdapterError("Jira hierarchy read returned an invalid parent key")
        return issue_type, parent

    def set_parent(self, issue_id: str, parent_key: str) -> None:
        if not parent_key.strip():
            raise AdapterError("Jira parent key cannot be empty")
        self._request(
            "PUT",
            f"/rest/api/3/issue/{quote(issue_id, safe='')}",
            {"fields": {"parent": {"key": parent_key}}},
        )

    def describe(self, issue_id: str) -> IssueHierarchy:
        data = self._request(
            "GET",
            f"/rest/api/3/issue/{quote(issue_id, safe='')}"
            f"?fields={','.join(_HIERARCHY_FIELDS)}",
        )
        return _to_hierarchy(data)

    def children(self, parent_key: str) -> list[IssueHierarchy]:
        """List direct children via `parent = KEY`, following pagination."""
        payload = {
            "jql": f"parent = {parent_key} ORDER BY key ASC",
            "fields": _HIERARCHY_FIELDS,
            "maxResults": _MAX_PAGE_SIZE,
        }
        results: list[IssueHierarchy] = []
        while True:
            page = self._request("POST", "/rest/api/3/search/jql", payload)
            results.extend(_to_hierarchy(item) for item in page.get("issues", []))
            token = page.get("nextPageToken")
            if not isinstance(token, str) or not token or not page.get("issues"):
                return results
            payload = {**payload, "nextPageToken": token}

    def issue_types(self) -> list[IssueTypeInfo]:
        data = self._request("GET", f"/rest/api/3/project/{quote(self.project_key)}")
        return [
            IssueTypeInfo(
                id=str(t.get("id", "")),
                name=str(t.get("name", "")),
                hierarchy_level=int(t.get("hierarchyLevel", 0)),
                is_subtask=bool(t.get("subtask")),
            )
            for t in data.get("issueTypes", [])
        ]

    def bulk_move(self, issue_keys: list[str], *, type_id: str, parent_key: str) -> str:
        """Submit one bulk move to a single type and parent; return the task id.

        The bulk move API is the only supported way to change an issue's
        hierarchy level (for example Epic to Story, or Story to Sub-task).
        """
        target = f"{self.project_key},{type_id},{parent_key}"
        data = self._request(
            "POST",
            "/rest/api/3/bulk/issues/move",
            {
                "sendBulkNotification": False,
                "targetToSourcesMapping": {
                    target: {
                        "issueIdsOrKeys": issue_keys,
                        "inferFieldDefaults": True,
                        "inferStatusDefaults": True,
                        "inferSubtaskTypeDefault": True,
                    }
                },
            },
        )
        task_id = data.get("taskId")
        if not task_id:
            raise AdapterError("Jira bulk move did not return a task id")
        return str(task_id)

    def wait_for_task(
        self,
        task_id: str,
        *,
        timeout: float = 300.0,
        interval: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> str:
        """Poll a bulk task until terminal and return its final status."""
        waited = 0.0
        while True:
            data = self._request("GET", f"/rest/api/3/bulk/queue/{quote(task_id)}")
            status = str(data.get("status", ""))
            if status in _TERMINAL_TASK_STATES:
                return status
            if waited >= timeout:
                raise AdapterError("Jira bulk move task did not finish in time")
            sleep(interval)
            waited += interval


def _to_hierarchy(item: dict) -> IssueHierarchy:
    fields = item.get("fields") or {}
    issue_type = fields.get("issuetype") or {}
    return IssueHierarchy(
        key=str(item.get("key") or ""),
        project_key=str((fields.get("project") or {}).get("key") or ""),
        type_id=str(issue_type.get("id") or ""),
        type_name=str(issue_type.get("name") or ""),
        hierarchy_level=int(issue_type.get("hierarchyLevel", 0)),
        is_subtask=bool(issue_type.get("subtask")),
        parent_key=(fields.get("parent") or {}).get("key"),
        subtask_keys=tuple(str(s.get("key")) for s in fields.get("subtasks") or []),
    )
