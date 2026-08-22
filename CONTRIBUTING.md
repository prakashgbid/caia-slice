# Contributing to caia-slice

This project is pre-1.0 (Alpha) and currently maintained by the core team
only. External PRs are welcome as issues/discussion for now; we'll open up
direct external contributions once the "Stable v1.0.0" milestone ships
(tracked in the repo milestones) and the public API (the `/api/runs`
contract, the CloudEvents envelope shape in `app/contracts.py`, and the
11-stage factory list) is frozen.

## Development setup

```bash
git clone https://github.com/prakashgbid/caia-slice
cd caia-slice
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pytest tests/ --ignore=tests/test_e2e.py -q
```

## Running locally

The service expects several already-deployed infra pieces (Jira dedup-create
gate, GitHub token, browserless instance, DoD gate, evidence store — see
`app/config.py` for the full env var reference). `tests/test_ticket_mode.py`
and `tests/test_noop_guard.py` mock all external calls and run standalone;
`tests/test_e2e.py` is a live-service proof and needs a running deployment
(`CAIA_BASE=http://127.0.0.1:8099 python3 tests/test_e2e.py`), not part of
the default `pytest` collection expectation for CI.

## Adding or changing a factory stage

Stages live in `app/factories.py` (the `PIPELINE` list, mirrored by
`workflows/temporal_workflow.py` for the future Temporal-backed executor)
and are registered by (`SF-code`, name, artifact kind, async fn) tuple. Any
new or changed stage must:
1. Emit exactly one `envelope()` from `app/contracts.py` (CloudEvents 1.0 +
   provenance hash chained to the previous stage's artifact hash).
2. Register any LLM decision it needs in `app/llm.py` via
   `caia_ai_decision.registry.register_decision` — no ad hoc LLM calls
   elsewhere (see README "Why" section and
   [[code-first-ai-only-for-decisions]]).
3. Add a corresponding test.

## Code style

`ruff` (line-length 100, target py312). Run `ruff check .` before opening a
PR.

## Commit / PR conventions

Conventional-commit-style subject lines preferred (`fix:`, `feat:`,
`docs:`, `test:`). Reference the relevant Jira/issue key. Keep PRs scoped —
one stage, one bugfix, or one infra change per PR.

## Reporting bugs / requesting features

Use the issue templates. For security issues, see `SECURITY.md` instead of
opening a public issue.
