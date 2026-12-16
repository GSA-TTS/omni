---
title: "Use direct Enterprise repository grants for reviewed GitHub.com team parity"
description: "Proposed translation of source team permissions into direct destination user grants"
status: draft
tier: 2
date: 2026-12-16
last_updated: 2026-12-16
nist_controls: ["AC-2", "AC-3", "AC-6", "CM-3", "AU-12"]
related_files: ["infra/github-access/README.md", "harness/access_parity.py"]
---

# Use direct Enterprise repository grants

## Status and decision makers

Proposed for human review. The requesting repository owner approves source scope,
identity mappings, destination permissions, and each actual apply plan. AI does
not approve production changes. Impact level and ATO applicability require owner
confirmation; this record is not an authorization determination.

## Context and problem statement

Destination Enterprise teams cannot be configured. Source GitHub.com teams are
read-only evidence for repository access, not destination resources. Email is
the private identity pivot; cross-host usernames cannot be inferred.

## Decision drivers

- No destination team creation or membership management.
- Explicit identity and repository mapping; no OAuth changes.
- Least privilege, traceable source evidence, reviewed imports and remote state.
- Keep real identities out of committed files, logs, and test fixtures.

## Considered options

1. Mirror teams: rejected because destination teams are unavailable.
2. Hand-maintain grants without source evidence: rejected due to parity drift.
3. Read selected source teams and prepare individually managed destination grants.

## Proposed decision outcome

Use option 3. Read paginated member and repository lists for explicitly selected
teams on GitHub.com. Translate only explicitly approved identities and repository
mappings. Collapse overlapping source-team permissions to the highest supported
standard permission for a user/repository pair. Reject admin, custom, unknown,
unmapped, and ambiguous identities rather than invent a translation.

The parity exporter disables GitHub.com management and emits no Enterprise teams.
Destination grants use individual collaborator resources, not an authoritative
collaborator list. Existing relationships must be imported before apply. Removing
a resource from managed state/configuration can revoke access and requires a
separately approved plan; unmanaged relationships are not automatically removed.

## Consequences and risk treatment

Mitigate unintended privilege escalation through explicit scope, private evidence,
fail-closed validation, and a human-reviewed plan. Direct grants lose the source
team lifecycle and must be re-inventoried on an owner-defined cadence. Inherited
organization access, custom roles, invitations, and source direct grants are not
fully modeled; the workflow claims selected-team parity, not total effective-access
parity. No remote apply is permitted without encrypted, locked remote state and
reviewed existing-resource imports.

## Verification and rollback

Unit tests exercise pagination, missing mappings, overlapping permissions, and
unsupported roles. OpenTofu validation checks that Enterprise teams are empty.
Review the actual plan for destination-only collaborator changes. Before any
apply, retain approved state/evidence; rollback is a reviewed inverse plan, not
an automatic deletion or force push.
