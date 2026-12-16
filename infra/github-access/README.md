# GitHub.com and GitHub Enterprise access management

This root module manages GitHub teams and team memberships on two separate
GitHub API hosts: GitHub.com and GitHub Enterprise Server. It deliberately does not manage
organization membership, repository permissions, branch protections, outside
collaborators, secrets, or state backends in its initial phase.

## Safety model

- The committed `*.tfvars` files are disabled and empty by design.
- Real assignment data is generated from the gitignored `users.toml` roster
  into the ignored `access.auto.tfvars.json`; do not commit it.
- Use `github_team_membership`, not `github_team_members`, so each declared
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
