# GitHub.com and GitHub Enterprise access management

## Reviewed repository-user parity

Enterprise teams are prohibited. Use `harness.access_parity` to read explicitly
selected GitHub.com teams and export direct Enterprise repository-user grants.
This workflow does not modify OAuth or GitHub.com access. The older team exporter
rejects Enterprise team declarations rather than silently dropping them.

Create a private scope JSON with `source_org`, `source_teams`, `enterprise_org`,
`api_base_url`, `repositories` (source `owner/repo` to destination repository name),
and `approved_emails`. All usernames must be explicitly declared in the private
roster using `gh` and `ghe`. Store scope and inventory outside tracked content.

```sh
mise run access-inventory -- --scope .vscode/access-scope.json --inventory .vscode/access-inventory.json
mise run access-export -- --scope .vscode/access-scope.json --inventory .vscode/access-inventory.json --users users.toml --output infra/github-access/access.auto.tfvars.json
mise run tofu-fmt
mise run tofu-validate
# Only after remote backend setup and reviewed imports:
mise run tofu-plan
```

Output files are owner-readable/writable only and are never overwritten. Review
and archive prior evidence privately before producing new evidence. Inventory
calls are GET-only, paginated, and fixed to github.com. Standard source roles
read/write become pull/push; triage and maintain are preserved. Overlapping teams
resolve to the highest supported standard permission. Admin/custom roles and
missing mappings fail closed. Unmapped source members are blockers, not omissions.

This is selected-team parity, not a complete effective-access audit. It does not
model organization base access, direct source grants, or invitations. Verify the
destination accounts and repositories exist before approving an apply. Existing
collaborators require import; unmanaged access is not revoked automatically.

See the proposed decision in `docs/decisions/0001-use-direct-enterprise-repository-grants.md`.

This root module retains optional GitHub.com team management for the older workflow,
but parity exports disable it. Enterprise manages direct repository collaborators
only. It does not manage organization membership, branch protections, secrets,
or state backends. No Enterprise team resources are defined.

## Safety model

- The committed `*.tfvars` files are disabled and empty by design.
- Real assignment data is generated from the gitignored `users.toml` roster
  into the ignored `access.auto.tfvars.json`; do not commit it.
- Use individual resources, not authoritative member lists, so each declared
  relationship is individually managed. This is additive at the resource level
  and does not make an undeclared list authoritative.
- Import existing teams and memberships into approved remote state before an
  apply. Never use local state for production access management.
- A separate approval is required for every plan/apply and for the future
  addition of repository permissions or organization membership resources.

## Bootstrap

```sh
mise install
uv sync --locked
uv run python -m harness.access_export --users ./users.toml \
  --github-com-org GSA-TTS --github-enterprise-org example-owner \
  --output infra/github-access/access.auto.tfvars.json

tofu -chdir=infra/github-access init -backend=false
mise run tofu-fmt
mise run tofu-validate
```

The initial `init -backend=false` is only for local syntax/provider validation.
Before any remotely authenticated plan or apply, configure an approved,
encrypted remote backend with locking and perform a reviewed import inventory.
The `tofu-plan` task plans every host enabled in the ignored generated
`access.auto.tfvars.json`; it never applies changes.

## Credentials

Provider credentials and the GitHub Enterprise API endpoint must be injected
through the approved runner secret store or local environment. Set
`GITHUB_ENTERPRISE_API_BASE_URL` in the gitignored Omni `.env` file before
exporting any declared GitHub Enterprise team; the exporter fails closed when
it is absent or not HTTPS. Never place tokens, app private keys, or a GitHub
Enterprise endpoint in committed `.tfvars` files.
