# Security Policy

## Supported Versions

This project is pre-1.0 (Alpha). Only the latest tagged release receives
security fixes until the "Stable v1.0.0" milestone ships.

| Version | Supported |
| ------- | --------- |
| latest tag | yes |
| older tags | no |

## Reporting a Vulnerability

Please report security issues privately via GitHub's
[private vulnerability reporting](https://github.com/prakashgbid/caia-slice/security/advisories/new)
rather than a public issue. Include reproduction steps and impact assessment.
We aim to acknowledge reports within 5 business days.

## Scope notes for this service

`caia-slice` runs an autonomous pipeline that opens draft pull requests,
polls CI, and can write to Jira via a governed dedup-create path
(`CAIA_DEDUP_URL`). It holds a `GITHUB_TOKEN` and `ATLASSIAN_API_TOKEN` at
runtime — both are read from environment variables injected at deploy time
and MUST come from a secrets manager (Vault or equivalent), never baked
into the image or committed to this repo. SF-99a's SAST/DAST stage runs
`semgrep`/`bandit`/`trivy` against LLM-generated code before it reaches a
human reviewer; do not weaken or bypass that stage without a documented
reason in the PR description.

Do not commit real Jira base URLs, tokens, or webhook secrets when opening
issues or PRs that touch `app/config.py` or `deploy.sh`.
