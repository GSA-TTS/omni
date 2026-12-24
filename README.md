# omni-sync

Unified CLI and synchronization harness across multi-tenant, FedRAMP-accredited
Git and issue-tracking environments: GitHub.com, GitHub Enterprise Server,
GitLab on cloud.gov, and Jira FedRAMP Moderate.

Provider CLIs (`gh`, `glab`, `acli`) are treated as interchangeable
transport adapters driven by a canonical issue model, avoiding an M x N
conversion matrix between provider formats.

## Primary Use Case: Give Agents Current Issue Context

The primary workflow is generating one reviewable Markdown artifact that gives
an agent or human current work context across GitHub.com, GitHub Enterprise, GitLab,
and Jira:

```sh
mise exec -- uv run omni-sync board --output open-issues.md --body-limit 240
```

Then provide `open-issues.md` to the agent as task context. The file contains:

- The generation timestamp and exact filters used.
- Total issue and provider counts.
- One directly linked Mermaid Kanban board per selected provider.
- A review table with issue title, body excerpt, labels, identifier, and URL.
- Embedded provider failures, so partial context is visible rather than silent.

The report is written even when one provider fails. Exit code `0` means every
selected provider succeeded; exit code `1` means the file contains partial
results and explicit provider errors that must be reviewed.

Common agent-context views:

```sh
# Everything authored by or assigned to the authenticated user (default)
mise exec -- uv run omni-sync board

# Current assignments only
mise exec -- uv run omni-sync board --relationship assigned

# Current assignments in the active Jira sprint
mise exec -- uv run omni-sync board --target jira-mod \
  --relationship assigned --sprint active

# Work for a roster user across providers
mise exec -- uv run omni-sync board --user person@agency.gov

# Focused security context from selected systems
mise exec -- uv run omni-sync board \
  --target gh-tts --target jira-mod \
  --label security --search "token rotation"
```

`open-issues.md` is gitignored because it can contain provider data. Do not
commit it, paste it into public systems, or treat a partial report as complete.
Configure missing provider resources or narrow the report with repeatable
`--target` flags.

Status synchronization is intentionally unsupported: setting
`[sync].sync_status = true` fails configuration validation because Jira status
transitions require workflow-specific mappings.

## Prerequisites

Managed via [mise](https://mise.jdx.dev/):

```sh
mise install
```

This provisions `gh`, `glab`, `acli`, and the Python/`uv`
toolchain, and sets default public host env vars (`CLOUDGOV_GLAB_HOST`,
`JIRA_INSTANCE_URL`, `GITHUB_PUBLIC_HOST`). The GitHub Enterprise host has no
default: set `GITHUB_ENTERPRISE_HOST` in your gitignored `.env` to use the
`gh-enterprise` target. Commands that need it fail closed when it is unset.

Install the harness and dev dependencies:

```sh
uv sync
```

Python 3.13 is the development and release runtime. Run all local quality gates
with one command:

```sh
make check
```

This runs Ruff lint/format checks, mypy, the test suite with a 75% coverage
floor, pip-audit against the locked environment, and zizmor against all GitHub
Actions workflows.

## Authentication

Copy the example env file and fill in the Jira API token (the only secret this
project reads from `.env`); `gh` and `glab` manage their own credentials:

```sh
cp .env.example .env
```

`.env` is gitignored — never commit real tokens.

### Jira (GSA FedRAMP GovCloud) — API token

The Atlassian GovCloud instance uses API-token auth. Create a token, then put
it in `.env`:

1. Open the GovCloud token manager:
   <https://id.atlassian-us-gov-mod.com/manage-profile/security/api-tokens>
2. Click **Create API token**, name it (e.g. `omni-sync`), and copy the value.
3. Set it in `.env`:
   ```sh
   JIRA_BASE_URL=https://gsa-standard.atlassian-us-gov-mod.net
JIRA_EMAIL=your.name@gsa.gov
JIRA_API_TOKEN=<paste token>
JIRA_COMMENT_AUTHOR="Your Display Name"
   ```

For the `acli`-based GitHub↔Jira flow, enable GovCloud mode once and log in
with the same token:

```sh
acli config gov-cloud --enable
echo "$JIRA_API_TOKEN" | acli jira auth login \
  --site "gsa-standard.atlassian-us-gov-mod.net" \
  --email "$JIRA_EMAIL" --token
acli jira auth status
```

`JIRA_COMMENT_AUTHOR` must exactly match the `author` string returned by
`acli jira workitem comment list --json` for comments created by your Jira
identity. Omni refuses to update a marked sync comment when this value is
missing or does not match; creating the first managed comment remains allowed.

### GitHub (`gh`) — SSH or `gh auth login`

Authenticate `gh` once per host. Either use the interactive login (selecting
SSH as the Git protocol when prompted):

```sh
# github.com
gh auth login

# GitHub Enterprise Server
gh auth login --hostname "$GITHUB_ENTERPRISE_HOST"
```

> **GitHub Enterprise SSO login vs. username.** Some GitHub Enterprise
> instances sign you in through SSO with a suffixed form of your handle (e.g.
> `<login>_<suffix>`). That suffixed value is the SAML external UID, **not**
> your GitHub login. Your actual GitHub Enterprise login (what
> `gh api user --jq .login` returns, and what `--assignee` expects) is the
> un-suffixed form (`<login>`). The identity map therefore stores the
> **login**, not the SSO form, since assignments resolve against the login —
> use the suffixed value only at the SSO login prompt.

…or, if you already have SSH keys configured, authenticate the API with a token
while keeping SSH for Git operations:

```sh
gh auth login --git-protocol ssh --hostname github.com
gh auth status
```

> omni-sync is transport-agnostic: issue/sync commands call the authenticated
> `gh`/`glab` CLIs regardless of whether you logged in via a web session or a
> token, and `mirror` works with HTTPS (credential helper) or SSH remotes
> interchangeably. You do not need to standardize on one.

### GitLab (`glab`) — login options

`glab` on a self-managed/cloud.gov instance supports OAuth (web or device) and
personal access tokens. See the
[GitLab CLI auth docs](https://docs.gitlab.com/cli/authentication/).

```sh
# OAuth via local browser (requires an OAuth app registered on the instance)
glab config set client_id <CLIENT_ID> --host workshop.cloud.gov
glab auth login --hostname workshop.cloud.gov        # choose "Web"

# OAuth device flow for headless/SSH sessions (no local browser)
glab auth login --hostname workshop.cloud.gov --device

# Personal access token (scopes: api, write_repository) from a file
glab auth login --hostname workshop.cloud.gov --stdin < token.txt

# Verify
glab auth status
```

Token precedence: if `GITLAB_TOKEN` is set in the environment it overrides any
token stored by `glab auth login`.

## Configuration

Each target repo/project is resolved from an environment variable:

| Target          | System                                        | Env var              |
|-----------------|-----------------------------------------------|----------------------|
| `gh-tts`        | github.com                                    | `GH_TTS_REPO`        |
| `gh-enterprise` | GitHub Enterprise (`GITHUB_ENTERPRISE_HOST`)  | `GH_ENTERPRISE_REPO` |
| `gl-cg`         | workshop.cloud.gov (GitLab)                   | `GL_CG_REPO`         |
| `jira-mod`      | FedRAMP Moderate Jira project                 | `JIRA_MOD_PROJECT`   |

```sh
export GH_TTS_REPO=gsa-tts/core-repo
export GITHUB_ENTERPRISE_HOST=ghe.example.invalid
export GH_ENTERPRISE_REPO=org/repo
export GL_CG_REPO=group/project
export JIRA_MOD_PROJECT=PROJ
```

GitLab defaults come from `[gitlab].host` and `[gitlab].project` in
`omni-project.toml`. `CLOUDGOV_GLAB_HOST` and `GL_CG_REPO` are optional
environment overrides, not required parallel configuration.

Each underlying CLI (`gh`, `glab`, `acli`) must already be authenticated
against its respective host.

## Local config files (PII — gitignored)

Team identities are **not** committed (phishing/PII concern). The project is
configured by two files:

- **`omni-project.toml`** — committed, PII-free project config (Jira/GitHub/
  GitLab targets, mirror remotes, sync flags, label map). Validated against
  [schema/omni-project.schema.json](schema/omni-project.schema.json) via a
  top-level `schema_version` for forward evolution.
- **`users.toml`** — gitignored team roster (emails -> per-host usernames,
  legacy group membership, and role-aware GitHub.com/GitHub Enterprise team membership).
  The GitHub-login -> Jira-email developer map is derived from it. The roster
  is the local input for future GitHub team provisioning and CODEOWNERS
  generation; it does not itself make remote access changes.

Copy the templates and fill in real values (or run `omni-sync init`):

```sh
cp users.toml.example users.toml       # [users."<email>"] roster
cp .env.example       .env             # tokens (JIRA_API_TOKEN, GITLAB_TOKEN)
```

The CLI searches upward from the current directory for `omni-project.toml` /
`users.toml` / `.env` and warns (pointing at `omni-sync init`) if the
local-only ones are missing, so it works when invoked from any directory in or
above the checkout.

## Identity roster (cross-host assignees)

`--assignee` on `create` and `pr` accepts either a provider username or an
**email address**. Emails are the pivot field: the same person resolves to the
right username on each host via `users.toml` (gitignored; see
[users.toml.example](users.toml.example)), one table per person keyed on email:

```toml
[users."person.one@agency.gov"]
gh     = "gh-login-1"        # github.com (GSA-TTS)
ghe    = "ghe-login-1"       # GitHub Enterprise — the login, NOT an SSO-suffixed form
gitlab = "gitlab-login-1"    # workshop.cloud.gov

[groups."example-team"]
github_org = "example-org"
github_team = "example-team"
members = ["person.one@agency.gov"]

# Role-aware team model for access-management consumers. Email is the map key;
# each leaf is exactly "member" or "maintainer".
[teams."example-engineering"]
github_org = "GSA-TTS"
github_team = "example-engineering"
ghe_org = "example-owner"
ghe_team = "example-engineering"

[teams."example-engineering".members]
"person.one@agency.gov" = "maintainer"
```

So `--assignee person.one@agency.gov --to gh-enterprise` assigns `ghe-login-1`,
while the same flag `--to gl-cg` assigns `gitlab-login-1`. A plain username
passes through unchanged; an email with no mapping for that host is skipped
with a warning rather than failing the whole command.

Group members must reference email keys declared under `[users]`. Host fields
may be omitted or set to an empty string while a username is not yet known.
Role-aware `[teams]` members use the same email keys, but their role leaves are
restricted to `member` or `maintainer`. Access-management consumers must reject
a declared GitHub.com or GitHub Enterprise team member that lacks that target's username;
they must never infer a login from a display name. Existing `[groups]` entries
remain supported for backward compatibility.

Generate a local roster noninteractively with a mapping value for email-keyed
team roles. Do not put tokens or actual user data in source-controlled files:

```sh
omni-sync init --directory . \
  --user 'person.one@agency.gov.gh="gh-login-1"' \
  --user 'person.one@agency.gov.ghe="ghe-login-1"' \
  --team 'example-engineering.github_org="GSA-TTS"' \
  --team 'example-engineering.ghe_org="example-owner"' \
  --team 'example-engineering.members={"person.one@agency.gov"="maintainer"}'
```

> Note the `ghe` value is the login, not an SSO-suffixed handle — see the
> GitHub Enterprise SSO note under Authentication.

## Usage

Create the same issue across multiple targets:

```sh
uv run omni-sync create "Migrate core auth service" "Update the OIDC endpoints." --to gh-tts --to gh-enterprise --to jira-mod
```

Batch commands continue processing independent targets or tickets after an
item fails, but return exit code `1` if any item failed. An exit code of `0`
therefore means the entire requested batch succeeded.

Write one consolidated Markdown context file containing issues from GitHub.com,
GitHub Enterprise, GitLab, and Jira:

```sh
uv run omni-sync board
uv run omni-sync board --output open-issues.md --body-limit 240
uv run omni-sync board --relationship assigned --user person@agency.gov
uv run omni-sync board --target gh-tts --target jira-mod --label security --search "token rotation"
uv run omni-sync board --state closed --limit 25
```

`board` always writes a single Markdown file (`open-issues.md` by default) for
agent context and human review. It records generation time, filters, totals,
provider failures, four provider-specific Mermaid boards, and linked detail
tables. It does not print the report body to stdout.

Filters use the shared cross-provider subset: `--relationship authored|assigned`,
`--user @me|email|username`, `--state open|closed|all`, repeatable `--label`,
`--search`, repeatable `--target`, `--limit`, and `--body-limit`. Email users
resolve through the sibling `users.toml` for GitHub/GitLab and remain email
identities for Jira. Unmapped email identities fail closed for that provider.

The report contains one Mermaid Kanban board per selected provider so each can use
its own configured issue URL template. Set optional `[board]` values `gh_tts_url`,
`gh_enterprise_url`, `gl_cg_url`, and `jira_mod_url`; omitted values are derived from
the configured host and resource. Templates use `#TICKET#` for the issue ID.
Direct links are also included in the details table below each board.
Repository/project values and host overrides come from
the selected project context (`omni-project.toml` plus its sibling `.env`).
Independent provider failures are rendered in the report and produce exit code
`1` after the remaining providers have been queried.

Diff an issue between two systems:

```sh
uv run omni-sync diff gh-enterprise 4 gl-cg 88
```

Preview reconciliation (dry run, default):

```sh
uv run omni-sync sync gh-enterprise 4 gl-cg 88 --direction left-to-right
```

Apply the reconciliation:

```sh
uv run omni-sync sync gh-enterprise 4 gl-cg 88 --direction left-to-right --apply
```

Mirror a checked-out commit into an empty remote without modifying local Git
remote configuration:

```sh
omni-sync mirror --repository ../source \
  --remote enterprise=git@ghe.example.invalid:org/repo.git \
  --source-ref HEAD --destination main --to enterprise --dry-run
```

`mirror` resolves the source to an exact commit SHA, runs a local object
integrity check, and displays an explicit `SHA:refs/heads/<destination>`
refspec. It refuses a source different from checked-out `HEAD` and refuses an
existing destination branch unless the corresponding override is explicit.
For a protected or unrelated destination history, select a new review branch
instead of overriding `main`.

## Config-driven GitHub ↔ Jira sync (GSA FedRAMP `acli` workflow)

A second, battle-tested sync flow (transposed from the GSA-TTS petrified-forest
tooling) drives GitHub ↔ GSA GovCloud Jira (project `FPDF`) via the Atlassian
CLI (`acli`), configured entirely through [omni-project.toml](omni-project.toml).

Two deliberately separate one-directional flows avoid split-brain oscillation:

```sh
# Jira <- GitHub: labels, assignee, milestone-as-label, idempotent sync comment
uv run omni-sync gh-jira sync-jira-from-github --dry-run
uv run omni-sync gh-jira sync-jira-from-github --jira-key FPDF-395 --apply

# GitHub <- Jira: backfill GitHub assignee from Jira (assignee only, fail-closed)
uv run omni-sync gh-jira backfill-github-from-jira --dry-run
uv run omni-sync gh-jira backfill-github-from-jira --limit 10 --apply
```

Key safety invariants carried over from the source tooling:

- **Never writes the Jira `description` field.** A 2026-09-21 incident flattened
  rich ADF formatting on ~82 real tickets by round-tripping descriptions through
  plain text. Sync state now lives in a single dedicated **comment**, found by a
  leading `[github-sync]` marker line and updated in place.
- **`acli` has no Sprint/Fix Version flag**, so GitHub milestones are encoded as
  prefixed Jira labels (`milestone:PI-6-Iteration-6.1`). Only *managed* milestone
  labels are ever removed — human-set labels are never touched.
- **Backfill is fail-closed**: it only sets a GitHub assignee when GitHub has
  none, the Jira ticket is non-Done and assigned, and the Jira assignee maps to a
  known GitHub login (derived from `users.toml`). Every other case is reported, not guessed.
- Reads GitHub via REST (`gh api --paginate`), leaving the GraphQL project quota
  untouched.

## Restructure Jira Hierarchy (Epic to Story with Sub-tasks)

`acli jira workitem edit --type` and a plain parent update cannot cross
hierarchy levels, so `jira-hierarchy` only handles same-level changes. To
retire an Epic into the standard Story-with-Sub-tasks shape, use the Jira bulk
move API through:

```sh
omni-sync jira epic-to-story FPDF-625 --parent FPDF-261          # dry run
omni-sync jira epic-to-story FPDF-625 --parent FPDF-261 --apply  # write
```

The command converts the Epic to a Story under `--parent` (an Epic), then
converts its direct children to Sub-tasks of that Story, waiting for each bulk
task and re-reading Jira to verify. It blocks (exit `1`, no writes) when the
input is not an Epic, the new parent is not an Epic, keys are outside the
configured project, or a child already has sub-tasks (Jira cannot nest them).
It needs `JIRA_EMAIL`, `JIRA_API_TOKEN`, and the global "Make bulk changes"
permission, and never reads or writes descriptions. Run one Epic, inspect Jira,
then continue.

## Architecture

```
harness/
├── cli.py                     # Entry point: create, board, sync, diff, gh-jira, mirror, doctor, preflight, bench, init
├── config.py                  # omni-project.toml loader + schema validation + label/assignee mapping
├── workspace.py               # Discover omni-project.toml upward from CWD
├── identity.py                # users.toml roster (email-pivoted cross-host lookups)
├── models.py                  # CanonicalIssue, FieldDelta, DiffResult, sync anchor helpers
├── transformers/
│   ├── markdown_jira.py       # GFM <-> Atlassian Document Format
│   └── sanitizers.py          # Strip anchor/HTML comment helpers
├── adapters/
│   ├── base.py                # Abstract adapter + subprocess CLI runner
│   ├── github.py              # Wraps `gh` (github.com and GHES via GH_HOST)
│   ├── github_rest.py         # REST issue enumeration + key-in-title grouping
│   ├── gitlab.py              # Wraps `glab` (GITLAB_HOST)
│   ├── jira.py                # Wraps `jira-cli`
│   └── acli_jira.py           # Wraps `acli jira workitem` (GSA GovCloud; comment-based sync)
└── engine/
    ├── diff.py                # Field-level structural diff
    ├── reconciler.py          # One-directional patch application
    └── gh_jira_sync.py        # Config-driven GitHub<->Jira sync flows
```

### Sync anchors

Cross-system identity is tracked via an HTML-comment footer injected into
each issue body:

```markdown
<!-- fed-sync-anchor: urn:fed:sync:a1b2c3d4 -->
<!-- links: gh-tts:12 | gh-enterprise:4 | gl-cg:88 | jira:PROJECT-402 -->
```

The diff engine strips this footer before comparing bodies so link metadata
never produces a false-positive delta.

## Verifying setup

`doctor` is a read-only check that confirms the provider CLIs are installed
and authenticated, the config parses, and the Jira token is present. It
auto-loads `.env`, so `GITLAB_TOKEN` / `JIRA_API_TOKEN` set there are picked up:

```sh
uv run omni-sync doctor
```

## Secret scanning

A [betterleaks](https://github.com/betterleaks/betterleaks) config
([betterleaks.toml](betterleaks.toml)) scans the repo for API keys and tokens.
It keeps the full default rule set and allowlists only the gitignored local
secret files (`.env`, `.env.*`, SSH config backups); `.env.example` is still
scanned since it holds placeholders only.

```sh
betterleaks dir . --config betterleaks.toml
```

## Testing

```sh
uv run pytest
```

All adapter tests mock `subprocess.run`; no live network calls are made
against GitHub, GitLab, or Jira in the standard test suite.

## Releases

CI builds a standalone [PyInstaller](https://pyinstaller.org/) binary containing
CPython 3.13, omni-sync, its runtime dependencies, schemas, and templates for
Linux, macOS arm64, and Windows. Every platform binary must initialize and
validate a fresh repository with outbound networking disabled before release.

The Linux release runner is pinned to Ubuntu 24.04 LTS rather than following
the mutable `ubuntu-latest` image. Third-party actions are pinned to immutable
commit SHAs with version comments and scanned by zizmor.

Each release also publishes `SHA256SUMS.txt`. An agent in another repository can
download and verify the current platform artifact before generating config:

```sh
gh release download --repo GSA-TTS/omni --pattern 'omni-sync-*-aarch64-apple-darwin' --pattern SHA256SUMS.txt
artifact="$(find . -maxdepth 1 -name 'omni-sync-*-aarch64-apple-darwin' -print -quit)"
expected="$(awk -v name="${artifact#./}" '$2 == name { print $1 }' SHA256SUMS.txt)"
test -n "$expected" && test "$(shasum -a 256 "$artifact" | awk '{print $1}')" = "$expected"
chmod +x omni-sync-*-aarch64-apple-darwin

./omni-sync-*-aarch64-apple-darwin init --directory . \
  --project 'jira.project_key="TEST"' \
  --project 'github.org="GSA-TTS"' \
  --project 'github.repos=["example-repo"]' \
  --user 'person@agency.gov.gh="example-user"' \
  --group 'example-team.members=["person@agency.gov"]'

./omni-sync-*-aarch64-apple-darwin validate
```

`--project` accepts any dotted path from `omni-project.schema.json`; its value
uses TOML syntax. `--user EMAIL.FIELD=VALUE` and `--group SLUG.FIELD=VALUE`
cover `users.schema.json`. Repeat flags for multiple values or mappings. Secret
values are deliberately excluded from flags because command lines are visible
in shell history and process listings; populate the generated `.env` securely.

- **Every merge to `main`** publishes an auto patch release `1.0.<run-number>`.
- **Pushing a `v1.1.0`-style tag** cuts that exact version (minor/major bump).

Release notes and `CHANGELOG.md` are generated from Conventional Commits by
[git-cliff](https://git-cliff.org) (`cliff.toml`), run through `mise`. Use
Conventional Commit prefixes (`feat:`, `fix:`, `docs:`, `ci:`, …) so changes
are grouped correctly. Workflows: [.github/workflows/ci.yml](.github/workflows/ci.yml)
(tests + schema validation on every PR) and
[.github/workflows/release.yml](.github/workflows/release.yml).

To cut a minor/major release:

```sh
git tag v1.1.0 && git push origin v1.1.0   # release.yml builds + publishes
```
