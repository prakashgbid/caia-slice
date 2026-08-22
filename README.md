# caia-slice

An 11-stage autonomous software factory pipeline: feed it a one-line idea
(or a dispatched Jira ticket key), and it drives vision intake through
feasibility scoring, bounded-context modelling, component spec, code
implementation, commit & PR, CI validation, a functional browser check,
a SAST/DAST evidence scan, defect triage, and a final Definition-of-Done
gate — end to end, with no human step in the middle.

Extracted from [`stolution`](https://github.com/prakashgbid/stolution)'s
`apps/caia-slice/` (STOL-1036 / CAIA-2 Wave 3 OSS extraction), with full git
history preserved via `git subtree split`.

## Why this exists

Most "AI coding agent" demos stop at "write some code." This slice is
built around the harder, less glamorous 90%: turning a generated diff into
something a team can actually trust — a real PR, a real green CI run, a
real screenshot proving the feature works in a browser, a real static/
dynamic security scan, and a real audit trail tying every artifact back to
the original idea. Free-tier LLMs (via an OpenRouter ladder) do the
generative work; a paid model is only a last-resort fallback for code
implementation specifically, and only when every free rung has been tried.
Every stage is a plain async Python function registered in a fixed
pipeline — the model never controls control flow, it only returns
structured, schema-validated decisions consumed by code that decides what
happens next (see "LLM ladder" below).

*(Note on this section: `tools/or-delegate.sh`'s mandatory OpenRouter
delegation for boilerplate prose was attempted for this paragraph and
failed — the LiteLLM proxy at its cluster-internal and fallback ClusterIP
addresses refused every connection across the full 5-model fallback ladder
[`openrouter-nemotron-nano-free`, `openrouter-gpt-oss-free`,
`openrouter-gemma-free`, `openrouter-glm-free`,
`openrouter-nemotron-super-free`], consistent with the script's documented
"never fabricates a fake success" behavior. This paragraph is
hand-written instead; the LiteLLM proxy outage is worth a follow-up.)*

## The 11 stages

| SF-code | Name | Artifact |
|---|---|---|
| SF-00 | Vision Intake | `vision` |
| SF-06 | Feasibility Score | `feasibility` |
| SF-65 | Bounded-Context Modelling | `bounded_contexts` |
| SF-71 | Component Specification | `component_spec` |
| SF-82 | Code Implementation | `implementation` |
| SF-91 | Commit & PR | `commit_pr` |
| SF-93 | CI Validation | `ci_validation` |
| SF-98 | Functional Browser Check | `browser_check` |
| SF-99a | SAST/DAST Evidence Scan | `sast_dast_scan` |
| SF-104 | Defect Triage | `defect_triage` |
| SF-105 | DoD Gate | `dod_gate` |

Each stage has a stabilization contract doc in [`docs/`](docs/) (`SF-00.md` .. `SF-105.md`) covering its inputs, outputs, and evidence requirements.

Defined once in `app/contracts.py::FACTORIES` and executed in that order by
`app/pipeline.py::run_pipeline` (an in-service durable orchestrator with
per-step persistence, SSE fan-out, and kill-switch support). The same step
order/contracts are mirrored in `workflows/temporal_workflow.py` so the
executor can move to a Temporal worker (CAIA CP-02) with zero factory code
changes.

## LLM ladder

`app/llm.py` registers every LLM decision leaf with
[`caia-ai-decision-sdk`](https://github.com/prakashgbid/caia-ai-decision-sdk)
— schema-validated, function-style calls; the SDK audits every call to
Kafka (`caia.llm.decisions`). Two ladders:

- `FREE_LADDER` — free OpenRouter models only, used for feasibility/spec/
  triage decisions.
- `CODE_LADDER` — same free models, plus `claude-sonnet-4` as the last
  rung, used only for SF-82 code implementation, only if every free-tier
  model produces unusable output.

A `NoOpModification` guard (STOL-6989) distinguishes "the model returned
content byte-identical to what's already on disk" from a real failure —
before this guard, 3-4 no-ops in a row could exhaust the whole
`CODE_LADDER` even though a real change was still achievable. Metrics:
`slice_noop_retries_total`, `slice_ladder_exhausted_total`.

## Evidence contract

Every stage emits exactly one CloudEvents 1.0 envelope (`app/contracts.py`):

```json
{
  "specversion": "1.0",
  "id": "<uuid>",
  "source": "/caia/sf-00-vision-intake",
  "type": "com.caia.factory.sf00.vision.v1",
  "time": "<rfc3339>",
  "subject": "run/<run_id>",
  "datacontenttype": "application/json",
  "data": {
    "run_id": "...", "factory": "SF-00", "status": "succeeded|failed",
    "input_refs": ["sha256:..."],
    "artifact": { "...factory-specific..." },
    "provenance": { "parent_event": "<uuid|null>", "artifact_hash": "sha256:..." }
  }
}
```

`provenance.artifact_hash` chains every downstream artifact back to the
original vision prompt, byte-for-byte (CP-05 requirement in the
[CAIA master blueprint](https://thivaan.atlassian.net/browse/STOL-1034)).

## Ticket mode (STOL-6989)

`POST /api/runs` accepts an optional structured `ticket` payload
(`{key, summary, description, labels, priority, issuetype, status}`). When
absent, `app/ticket.py` parses a leading `"STOL-123: ..."` line out of the
idea text and fetches the full ticket read-only from Jira, so a
dispatcher-triggered run is always ticket-specific instead of falling back
to a generic template. Writes to Jira stay on a separate governed
dedup-create path (`CAIA_DEDUP_URL`) — this module is strictly read-only.

## API

| Route | Purpose |
|---|---|
| `GET /wizard` | Wizard UI |
| `POST /api/runs` | Start a run — `{"idea": "...", "ticket": {...}?}` |
| `GET /api/runs` | Recent runs |
| `GET /api/runs/{id}` | Full run state + step envelopes |
| `GET /api/runs/{id}/events` | SSE live stream (replays persisted steps) |
| `POST /api/runs/{id}/cancel` | Kill switch |
| `GET /api/runs/{id}/screenshot` | SF-98 browser evidence |
| `GET /healthz` | Liveness |
| `GET /metrics` | Prometheus |

## Quickstart

```bash
docker build -t caia-slice .
docker run -p 8099:8099 \
  -e GITHUB_TOKEN=... -e CAIA_GITHUB_REPO=you/your-repo \
  -e ATLASSIAN_EMAIL=... -e ATLASSIAN_API_TOKEN=... \
  caia-slice
# open http://localhost:8099/wizard
```

Or pull the published image: `ghcr.io/prakashgbid/caia-slice:latest`.

Full environment variable reference: `app/config.py`. All integration
endpoints are env-driven so the same image runs in any environment;
secrets are injected at deploy time and never baked into the image.

## Development

```bash
git clone https://github.com/prakashgbid/caia-slice
cd caia-slice
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pytest tests/ --ignore=tests/test_e2e.py -q
```

`tests/test_e2e.py` is a live-service proof, not part of CI's default run —
see `CONTRIBUTING.md`.

## Cross-repo CAIA dependencies

| Package | Status in this repo |
|---|---|
| [`caia-ai-decision-sdk`](https://github.com/prakashgbid/caia-ai-decision-sdk) | Actively wired — every LLM decision leaf (`app/llm.py`) |
| [`caia-jira-client`](https://github.com/prakashgbid/caia-jira-client) | Available; `app/ticket.py` currently does inline `httpx` reads |
| [`caia-vault-client`](https://github.com/prakashgbid/caia-vault-client) | Available; secrets currently resolved by `deploy.sh` before container start |
| [`caia-metrics`](https://github.com/prakashgbid/caia-metrics) | Available; `app/metrics.py` currently uses `prometheus_client` directly |
| [`caia-health`](https://github.com/prakashgbid/caia-health) | Available; `/healthz` currently hand-rolled in `app/main.py` |
| [`caia-safety`](https://github.com/prakashgbid/caia-safety) | Available; kill-switch currently local to `app/store.py` |

## License

Apache 2.0 — see `LICENSE`.

## Status

Pre-1.0 (Alpha). See the [Stable v1.0.0 milestone](https://github.com/prakashgbid/caia-slice/milestones)
for unlock criteria. Only the core team merges to `main` until then
(`CONTRIBUTING.md`).
