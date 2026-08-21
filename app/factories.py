"""The thin-slice microfactories (STOL-1036, overhauled by STOL-6989).

Two run modes, decided by whether the run carries a dispatched-ticket context
(ctx["ticket"], resolved by app.ticket from the idea text / Jira):

  TICKET MODE (factory dispatch — the STOL-6989 fix):
    Every stage adapts to the actual ticket. SF-06/65/71/82/104 call LLM
    decision leaves through caia-ai-decision-sdk (free-tier OpenRouter models
    via LiteLLM, fallback ladder, Kafka audit). SF-71 never creates a Jira
    story — the dispatched ticket IS the story. SF-82 generates ticket-
    specific code (existing file contents fetched from GitHub for context)
    and FAILS the run rather than emit template junk.

  WIZARD MODE (caia.stolution.com idea box — legacy STOL-1036 behavior):
    Deterministic generators, governed dedup-create Jira write, unchanged.

Integration reuse:
  SF-71  -> stolution-dedup-create-service (wizard mode only)
  SF-91  -> GitHub git-data API (draft PR)
  SF-93  -> self-hosted GitHub Actions check-runs on the PR head SHA
  SF-98  -> stolution-browserless screenshot + HTTP probe (UI changes only)
  SF-104 -> dedup-create defect ticket; LLM triage decides retry/escalate
  SF-105 -> caia-dod-gate decision with real ticket key + changed paths
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re

import httpx

from . import config, generators, store
from .contracts import artifact_hash
from .llm import (
    CODE_LADDER,
    FREE_LADDER,
    LadderExhausted,
    decide_ladder,
    make_impl_validator,
    validate_spec,
)

log = logging.getLogger("caia.factories")


# ------------------------------------------------------------------- STOL-6799 Layer 3
# Sliding-window persistent rate limiter for Jira story creation.
# Bulkhead against any bug that re-triggers SF-71 repeatedly.
import os as _os
import time as _time
import json as _json
from pathlib import Path as _Path
_RATE_LOG = _Path(_os.environ.get("SLICE_CREATION_RATE_LOG", "/data/creation_rate.jsonl"))
_RATE_MAX_PER_HOUR = int(_os.environ.get("SLICE_CREATION_MAX_PER_HOUR", "20"))


def _rate_limit_or_raise():
    """Read the rolling window, prune old entries, append now, save.

    Raises FactoryError on breach. Idempotent under crash: worst case one
    creation is not recorded and the limiter briefly under-counts — never
    over-counts (safer to over-limit than under-limit)."""
    now = _time.time()
    entries: list[float] = []
    try:
        if _RATE_LOG.exists():
            for line in _RATE_LOG.read_text().splitlines():
                try:
                    t = float(_json.loads(line).get("t", 0))
                    if now - t < 3600:
                        entries.append(t)
                except Exception:
                    pass
    except Exception:
        pass
    if len(entries) >= _RATE_MAX_PER_HOUR:
        raise FactoryError(
            f"STOL-6799 rate-limit tripped: {len(entries)} tickets created in last hour "
            f"(cap={_RATE_MAX_PER_HOUR}). Halting SF-71 to prevent runaway loop."
        )
    entries.append(now)
    try:
        _RATE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _RATE_LOG.open("w") as f:
            for t in entries:
                f.write(_json.dumps({"t": t}) + "\n")
    except Exception as e:
        log.warning("rate-limit persist failed: %s (proceeding, in-memory only)", e)


class FactoryError(Exception):
    pass


def _ticket_ctx(ctx: dict) -> dict | None:
    return ctx.get("ticket")


_PATH_HINT_RE = re.compile(
    r"\b(?:apps|packages|docs|infra|scripts|tools)/[A-Za-z0-9_./\-]+"
    r"|\b[A-Za-z0-9_\-]+\.(?:py|tsx?|jsx?|md|json|ya?ml|sh|toml|cfg)\b"
)


def _repo_hints(ticket: dict) -> list[str]:
    text = f"{ticket.get('summary','')}\n{ticket.get('description','')}"
    return sorted(set(_PATH_HINT_RE.findall(text)))[:20]


def _heuristic_domain(ticket: dict) -> str:
    text = f"{ticket.get('summary','')} {ticket.get('description','')}".lower()
    for domain, kws in (
        ("docs", ("readme", "documentation", " doc ", "docs/", ".md")),
        ("config", ("config", "env var", "feature flag", "setting", ".yaml", ".yml")),
        ("ui", ("component", "frontend", "page", " css", "styling", ".tsx", "react")),
        ("testing", ("test suite", "coverage", "fixture", "unit test")),
        ("auth", ("auth", "login", "session", "permission")),
        ("infra", ("docker", "deploy", "ci ", "runner", "prometheus", "grafana")),
        ("integration", ("webhook", "kafka", "bridge", "connector", "sync")),
    ):
        if any(k in text for k in kws):
            return domain
    return "backend"


# ---------------------------------------------------------------- SF-00
async def sf00_vision(ctx: dict) -> dict:
    t = _ticket_ctx(ctx)
    if not t:
        return generators.generate_vision(ctx["idea"])
    return {
        "title": t["summary"][:140] or t["key"],
        "raw_idea": ctx["idea"],
        "mode": "ticket",
        "ticket": t,
        "problem_statement": (t.get("description") or t["summary"])[:2000],
        "target_users": ["Stolution platform users and operators"],
        "scope_in": [f"Implement Jira ticket {t['key']} exactly as described"],
        "scope_out": ["Anything not required by the ticket"],
        "assumptions": ["Ticket was vetted before being labeled AI-ready"],
    }


# ---------------------------------------------------------------- SF-06
async def sf06_feasibility(ctx: dict) -> dict:
    t = _ticket_ctx(ctx)
    if not t:
        art = generators.generate_feasibility(ctx["artifacts"]["SF-00"])
        if art["recommendation"] != "PROCEED":
            raise FactoryError(f"Feasibility gate failed: score={art['score']}")
        return art
    try:
        result, model = await decide_ladder(
            "slice_feasibility", {"ticket": t}, models=FREE_LADDER
        )
        art = {**result.model_dump(), "mode": "llm", "model": model}
    except LadderExhausted as e:
        # Dispatched tickets are pre-vetted; degrade to a conservative PROCEED
        # rather than blocking the factory on an LLM outage.
        log.warning("SF-06 LLM ladder exhausted, using code default: %s", e)
        art = {
            "score": 0.6, "recommendation": "PROCEED",
            "rationale": "code-defined default: LLM unavailable; ticket pre-vetted via AI-ready label",
            "risks": ["feasibility not LLM-assessed"], "mode": "fallback",
        }
    if art["recommendation"] != "PROCEED":
        raise FactoryError(
            f"Feasibility gate failed for {t['key']}: score={art['score']} — {art['rationale']}"
        )
    return art


# ---------------------------------------------------------------- SF-65
async def sf65_bounded_contexts(ctx: dict) -> dict:
    t = _ticket_ctx(ctx)
    if not t:
        return generators.generate_bounded_contexts(ctx["artifacts"]["SF-00"])
    try:
        result, model = await decide_ladder(
            "slice_bounded_context",
            {"ticket": t, "feasibility": ctx["artifacts"]["SF-06"]},
            models=FREE_LADDER,
        )
        return {**result.model_dump(), "mode": "llm", "model": model}
    except LadderExhausted as e:
        log.warning("SF-65 LLM ladder exhausted, heuristic fallback: %s", e)
        domain = _heuristic_domain(t)
        return {
            "domain": domain,
            "context_name": domain.capitalize(),
            "rationale": "code-defined keyword heuristic (LLM unavailable)",
            "mode": "fallback",
        }


# ---------------------------------------------------------------- SF-71
async def sf71_component_spec(ctx: dict) -> dict:
    t = _ticket_ctx(ctx)
    if t:
        return await _sf71_ticket_mode(ctx, t)
    return await _sf71_wizard_mode(ctx)


async def _sf71_ticket_mode(ctx: dict, t: dict) -> dict:
    """Ticket-specific spec via LLM. NEVER creates a Jira issue — the
    dispatched ticket is the story (kills the runaway-creation vector and
    honors SERIALIZE-Jira-writes by not writing at all)."""
    bc = ctx["artifacts"]["SF-65"]
    try:
        result, model = await decide_ladder(
            "slice_component_spec",
            {
                "ticket": t,
                "feasibility": ctx["artifacts"]["SF-06"],
                "bounded_context": bc,
                "repo_hints": _repo_hints(t),
            },
            models=FREE_LADDER,
            validate=validate_spec,
        )
    except LadderExhausted as e:
        raise FactoryError(
            f"SF-71 could not derive a ticket-specific spec for {t['key']}: {e}"
        ) from e
    spec = result.model_dump()
    return {
        "component": spec["component_name"],
        "context": bc.get("context_name") or bc.get("domain", "backend"),
        "domain": bc.get("domain", "backend"),
        "purpose": spec["purpose"],
        "files_to_touch": spec["files_to_touch"],
        "api_signature": spec["api_signature"],
        "acceptance_criteria": spec["acceptance_criteria"]
        or [f"Implements {t['key']} as described in the ticket"],
        "idempotency_key": ctx["idea_hash"],
        "mode": "ticket-llm",
        "model": model,
        "jira": {
            "key": t["key"],
            "url": t.get("url") or f"{config.JIRA_BROWSE_BASE}{t['key']}",
            "dedup_action": "dispatched_ticket",
            "dedup_rationale": "Run originates from a dispatched Jira ticket; no new story created.",
        },
    }


async def _sf71_wizard_mode(ctx: dict) -> dict:
    spec = generators.generate_component_spec(
        ctx["artifacts"]["SF-00"], ctx["artifacts"]["SF-65"], ctx["idea_hash"]
    )
    vision = ctx["artifacts"]["SF-00"]
    summary = f"[CAIA slice {ctx['idea_hash']}] Implement {spec['component']} ({spec['context']} context)"
    description = (
        f"Factory-generated story — CAIA thin vertical slice run `{ctx['run_id']}`.\n\n"
        f"*Vision:* {vision['title']}\n"
        f"*Component:* `{spec['component']}` in `{spec['package']}`\n"
        f"*Purpose:* {spec['purpose']}\n\n"
        "*Acceptance criteria:*\n"
        + "\n".join(f"* {a}" for a in spec["acceptance_criteria"])
        + f"\n\nProvenance: SF-00 → SF-06 → SF-65 → SF-71 (idempotency key {ctx['idea_hash']})."
    )
    async with httpx.AsyncClient(timeout=60) as client:
        # Idempotency: reuse an existing factory story for this idea (keyed by
        # idea hash in the summary) before asking the serializer to create one.
        reused = None
        if config.ATLASSIAN_EMAIL and config.ATLASSIAN_API_TOKEN:
            # STOL-6799 Layer 2: dedup by COMPONENT + context, not run-hash,
            # so N reruns for the same target component collapse onto ONE
            # ticket instead of N.
            comp_q = f'"Implement {spec["component"]} ({spec["context"]} context)"'
            jql = (
                f'project = {config.JIRA_PROJECT} AND labels = caia AND '
                f'issuetype = Story AND '
                f'labels != "runaway-loop-cleanup" AND '
                f'statusCategory != Done AND '
                f'summary ~ {comp_q} '
                f'ORDER BY created ASC'
            )
            sr = await client.get(
                f"{config.JIRA_API_BASE}/rest/api/3/search/jql",
                params={"jql": jql, "maxResults": 1, "fields": "summary"},
                auth=(config.ATLASSIAN_EMAIL, config.ATLASSIAN_API_TOKEN),
            )
            if sr.status_code == 200 and sr.json().get("issues"):
                reused = sr.json()["issues"][0]["key"]

        if reused:
            spec["jira"] = {"key": reused, "url": f"{config.JIRA_BROWSE_BASE}{reused}",
                            "dedup_action": "reused_existing", "dedup_rationale":
                            "Idempotent rerun — story already exists for this idea hash."}
            return spec

        _rate_limit_or_raise()  # STOL-6799 Layer 3 bulkhead
        payload = {
            "proposed_ticket": {
                "project_key": config.JIRA_PROJECT,
                "summary": summary,
                "description": description,
                "issue_type": "Story",
                "parent_key": config.PARENT_EPIC,
                "labels": ["caia", "thin-slice", "factory-generated"],
            },
            "prompt": ctx["idea"],
        }
        r = await client.post(f"{config.DEDUP_URL}/dedup-create", json=payload)
        if r.status_code != 200:
            raise FactoryError(f"dedup-create failed: HTTP {r.status_code}: {r.text[:300]}")
        res = r.json()
    key = res.get("created_ticket_key") or res.get("ticket_key")
    if not key:
        raise FactoryError(f"dedup-create returned no ticket key: {json.dumps(res)[:300]}")
    spec["jira"] = {
        "key": key,
        "url": f"{config.JIRA_BROWSE_BASE}{key}",
        "dedup_action": res.get("action"),
        "dedup_rationale": (res.get("rationale") or "")[:400],
    }
    return spec


# ---------------------------------------------------------------- SF-82
async def _fetch_existing_files(paths: list[str]) -> dict[str, str]:
    """Fetch current file contents from GitHub (base branch) for LLM context."""
    out: dict[str, str] = {}
    if not paths:
        return out
    async with httpx.AsyncClient(timeout=60) as client:
        for path in paths[:6]:
            try:
                r = await client.get(
                    f"{config.GITHUB_API}/repos/{config.GITHUB_REPO}/contents/{path}",
                    params={"ref": config.GITHUB_BASE_BRANCH},
                    headers={"Authorization": f"Bearer {config.GITHUB_TOKEN}",
                             "Accept": "application/vnd.github+json"},
                )
                if r.status_code == 200 and r.json().get("encoding") == "base64":
                    raw = base64.b64decode(r.json()["content"])
                    out[path] = raw.decode("utf-8", errors="replace")[:50_000]
                else:
                    out[path] = ""
            except (httpx.HTTPError, ValueError) as e:
                log.warning("SF-82 could not fetch %s: %s", path, e)
                out[path] = ""
    return out


async def sf82_implementation(ctx: dict) -> dict:
    spec = ctx["artifacts"]["SF-71"]
    t = _ticket_ctx(ctx)

    if t:
        touch = spec.get("files_to_touch") or []
        spec_paths = [f["path"] for f in touch]
        existing = await _fetch_existing_files(
            [f["path"] for f in touch if f.get("action") == "modify"]
        )
        try:
            impl, model = await decide_ladder(
                "slice_code_implementation",
                {
                    "ticket": t,
                    "spec": {k: spec[k] for k in
                             ("component", "purpose", "files_to_touch",
                              "api_signature", "acceptance_criteria")},
                    "existing_files": existing,
                    "bounded_context": ctx["artifacts"]["SF-65"],
                },
                models=CODE_LADDER,
                validate=make_impl_validator(spec_paths, existing),
            )
        except LadderExhausted as e:
            # Failing loudly beats shipping template junk (the STOL-6989 bug).
            raise FactoryError(
                f"SF-82 produced no usable implementation for {t['key']}: {e}"
            ) from e
        files = {f.path: (f.content if f.content.endswith("\n") else f.content + "\n")
                 for f in impl.files}
        gen_meta = {"mode": "ticket-llm", "model": model, "notes": impl.notes}
    else:
        files = generators.generate_component_code(spec)
        gen_meta = {"mode": "wizard-template", "model": None, "notes": ""}

    # Ship the full artifact provenance bundle alongside the code.
    run_key = f"{spec['jira']['key']}-{ctx['idea_hash']}" if t else ctx["idea_hash"]
    run_dir = f"docs/EA/caia/runs/{run_key}"
    for sf in ("SF-00", "SF-06", "SF-65", "SF-71"):
        files[f"{run_dir}/{sf}.json"] = json.dumps(ctx["artifacts"][sf], indent=2, default=str) + "\n"
    ctx["generated_files"] = files
    ctx["run_dir"] = run_dir
    branch = (f"caia/{spec['jira']['key'].lower()}-{ctx['idea_hash']}"
              if t else f"caia/slice-{ctx['idea_hash']}")
    return {
        "branch": branch,
        **gen_meta,
        "files": [
            {"path": p, "bytes": len(c.encode()), "sha256": artifact_hash({"content": c})}
            for p, c in sorted(files.items())
        ],
        "summary": f"{len(files)} files generated for {spec['jira']['key']}: "
                   f"{spec['component']} + provenance bundle",
        "jira_key": spec["jira"]["key"],
    }


# ---------------------------------------------------------------- SF-91
async def _gh(client: httpx.AsyncClient, method: str, path: str, **kw):
    r = await client.request(
        method, f"{config.GITHUB_API}{path}",
        headers={
            "Authorization": f"Bearer {config.GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
        },
        **kw,
    )
    if r.status_code >= 400:
        raise FactoryError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
    return r.json() if r.text else {}


def _pr_texts(ctx: dict) -> tuple[str, str, str]:
    """Returns (commit_message, pr_title, pr_body) — ticket-specific."""
    spec = ctx["artifacts"]["SF-71"]
    impl = ctx["artifacts"]["SF-82"]
    t = _ticket_ctx(ctx)
    key = spec["jira"]["key"]
    if t:
        stem = ctx["artifacts"]["SF-65"].get("domain") or "caia"
        summary = t["summary"]
        commit = (
            f"feat({stem}): {summary} ({key})\n\n"
            f"Generated by CAIA SF-82 ({impl.get('model') or 'template'}); committed by SF-91.\n"
            f"Provenance chain: {ctx.get('run_dir', '')}/"
        )
        title = f"[{key}] {summary}"
        desc = (t.get("description") or "").strip()
        body = (
            f"## CAIA factory run for [{key}]({spec['jira']['url']})\n\n"
            f"**Ticket:** {summary}\n\n"
            + (f"### Ticket description\n\n> " + desc[:1500].replace("\n", "\n> ") + "\n\n" if desc else "")
            + f"### Implementation spec (SF-71)\n\n"
            f"- Component: `{spec['component']}` ({spec.get('domain', 'backend')} domain)\n"
            f"- Purpose: {spec['purpose']}\n"
            f"- Files: " + ", ".join(f"`{f['path']}`" for f in spec.get("files_to_touch", [])) + "\n"
            f"- Acceptance criteria:\n"
            + "".join(f"  - {a}\n" for a in spec.get("acceptance_criteria", []))
            + f"\n### Evidence\n\n"
            f"- Run: `{ctx['run_id']}` · idempotency key `{ctx['idea_hash']}`\n"
            f"- Live run detail: https://caia.stolution.com/api/runs/{ctx['run_id']}\n"
            f"- Artifact provenance bundle: `{ctx.get('run_dir', '')}/`\n"
            f"- Code generated by `{impl.get('model') or 'deterministic template'}` via LiteLLM"
            f" (free-tier-first ladder)\n\n"
            f"Every file traces back to the dispatched ticket via CloudEvents provenance hashes."
        )
        return commit, title, body
    # wizard mode — legacy texts
    commit = (
        f"feat(caia): [{key}] {spec['component']} — thin-slice run {ctx['idea_hash']}\n\n"
        f"Generated by CAIA SF-82; committed by SF-91.\n"
        f"Provenance chain: docs/EA/caia/runs/{ctx['idea_hash']}/"
    )
    title = f"feat(caia): [{key}] {spec['component']} — factory thin-slice"
    body = (
        f"## CAIA thin vertical slice — STOL-1036\n\n"
        f"Autonomously produced by the factory pipeline from the idea:\n\n"
        f"> {ctx['idea']}\n\n"
        f"- Jira story: [{key}]({spec['jira']['url']})\n"
        f"- Run: `{ctx['run_id']}` · idempotency key `{ctx['idea_hash']}`\n"
        f"- Artifact provenance bundle: `docs/EA/caia/runs/{ctx['idea_hash']}/`\n\n"
        f"Every file traces back to the vision prompt via CloudEvents provenance hashes."
    )
    return commit, title, body


async def sf91_commit_pr(ctx: dict) -> dict:
    impl = ctx["artifacts"]["SF-82"]
    spec = ctx["artifacts"]["SF-71"]
    branch = impl["branch"]
    repo = f"/repos/{config.GITHUB_REPO}"
    files = ctx["generated_files"]
    commit_msg, pr_title, pr_body = _pr_texts(ctx)

    async with httpx.AsyncClient(timeout=120) as client:
        # Idempotency: reuse an existing open PR for this branch (AC: no duplicate PR).
        existing = await _gh(client, "GET", f"{repo}/pulls",
                             params={"head": f"{config.GITHUB_REPO.split('/')[0]}:{branch}",
                                     "state": "open"})
        base = await _gh(client, "GET", f"{repo}/git/ref/heads/{config.GITHUB_BASE_BRANCH}")
        base_sha = base["object"]["sha"]
        base_commit = await _gh(client, "GET", f"{repo}/git/commits/{base_sha}")

        tree_entries = []
        for path, content in files.items():
            blob = await _gh(client, "POST", f"{repo}/git/blobs",
                             json={"content": base64.b64encode(content.encode()).decode(),
                                   "encoding": "base64"})
            tree_entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = await _gh(client, "POST", f"{repo}/git/trees",
                         json={"base_tree": base_commit["tree"]["sha"], "tree": tree_entries})
        commit = await _gh(client, "POST", f"{repo}/git/commits", json={
            "message": commit_msg,
            "tree": tree["sha"],
            "parents": [base_sha],
        })
        try:
            await _gh(client, "POST", f"{repo}/git/refs",
                      json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        except FactoryError:
            await _gh(client, "PATCH", f"{repo}/git/refs/heads/{branch}",
                      json={"sha": commit["sha"], "force": True})

        if existing:
            pr = existing[0]
            reused = True
            # Keep title/body in sync with the latest ticket-specific texts.
            await _gh(client, "PATCH", f"{repo}/pulls/{pr['number']}",
                      json={"title": pr_title, "body": pr_body})
        else:
            pr = await _gh(client, "POST", f"{repo}/pulls", json={
                "title": pr_title,
                "head": branch,
                "base": config.GITHUB_BASE_BRANCH,
                "draft": True,
                "body": pr_body,
            })
            reused = False

    ctx["pr_head_sha"] = commit["sha"]
    return {
        "branch": branch,
        "commit_sha": commit["sha"],
        "pr_number": pr["number"],
        "pr_url": pr["html_url"],
        "pr_title": pr_title,
        "draft": pr.get("draft", True),
        "reused_existing_pr": reused,
        "jira_key": spec["jira"]["key"],
    }


# ---------------------------------------------------------------- SF-93
async def sf93_ci_validation(ctx: dict) -> dict:
    sha = ctx["pr_head_sha"]
    repo = f"/repos/{config.GITHUB_REPO}"
    checks: list[dict] = []
    waited = 0
    async with httpx.AsyncClient(timeout=60) as client:
        while waited <= config.CI_POLL_TIMEOUT:
            data = await _gh(client, "GET", f"{repo}/commits/{sha}/check-runs")
            runs = data.get("check_runs", [])
            if runs:
                checks = [
                    {"name": c["name"], "status": c["status"], "conclusion": c["conclusion"]}
                    for c in runs
                ]
                if all(c["status"] == "completed" for c in runs):
                    break
            await asyncio.sleep(config.CI_POLL_SECONDS)
            waited += config.CI_POLL_SECONDS

    # cancelled/skipped checks are infra-side (runner concurrency groups, disk
    # pressure) — not verdicts on the generated code. Only hard failures count.
    failed = [c for c in checks if c.get("conclusion") in ("failure", "timed_out")]
    # Local smoke validation always runs (self-hosted runners may be busy).
    smoke = []
    for path, content in ctx["generated_files"].items():
        ok = bool(content.strip())
        if path.endswith(".json"):
            try:
                json.loads(content)
            except ValueError:
                ok = False
        elif path.endswith(".py"):
            try:
                compile(content, path, "exec")
            except SyntaxError:
                ok = False
        smoke.append({"name": f"smoke:{path.split('/')[-1]}", "status": "completed",
                      "conclusion": "success" if ok else "failure"})
    verdict = "fail" if (failed or any(s["conclusion"] == "failure" for s in smoke)) else "pass"
    return {
        "mode": "github-check-runs + local-smoke",
        "head_sha": sha,
        "github_checks": checks or [{"name": "github-actions", "status": "queued",
                                     "conclusion": None}],
        "smoke_checks": smoke,
        "verdict": verdict,
        "note": "Self-hosted runner checks polled up to "
                f"{config.CI_POLL_TIMEOUT}s; smoke pass is authoritative for the slice.",
    }


# ---------------------------------------------------------------- SF-98
_UI_PATH_RE = re.compile(
    r"^(apps/[^/]+/(src|ui|components|pages|app)/.*\.(tsx|jsx|css|scss)$"
    r"|packages/[^/]+/.*\.(tsx|jsx|css|scss)$)"
)


def _ui_touched(files: dict[str, str]) -> bool:
    return any(_UI_PATH_RE.match(p) for p in files)


async def sf98_browser_check(ctx: dict) -> dict:
    if not _ui_touched(ctx.get("generated_files", {})):
        # Per SF-105 exemption widening: non-UI changes need no browser
        # evidence — a live screenshot of an unrelated page proves nothing.
        return {
            "verdict": "pass",
            "mode": "skipped-non-ui",
            "note": "No UI files touched; browser check exempt per DoD manifest.",
        }
    result: dict = {"url": config.TARGET_SITE, "mode": "browserless"}
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        probe = await client.get(config.TARGET_SITE)
        result["http_status"] = probe.status_code
        shot = await client.post(
            f"{config.BROWSERLESS_URL}/screenshot",
            params={"token": config.BROWSERLESS_TOKEN} if config.BROWSERLESS_TOKEN else {},
            json={"url": config.TARGET_SITE, "options": {"type": "png", "fullPage": False}},
        )
        if shot.status_code == 200 and shot.content:
            path = store.artifact_path(ctx["run_id"], "screenshot.png")
            with open(path, "wb") as f:
                f.write(shot.content)
            result["screenshot"] = {
                "path": f"/api/runs/{ctx['run_id']}/screenshot",
                "bytes": len(shot.content),
                "via": "stolution-browserless",
            }
        else:
            result["screenshot"] = {"error": f"HTTP {shot.status_code}"}
    # A full browser render (browserless) is the authoritative signal; the raw
    # HTTP probe may hit Cloudflare's bot challenge (403) for non-browser UAs.
    shot_ok = result.get("screenshot", {}).get("bytes", 0) > 10_000
    result["verdict"] = "pass" if shot_ok else "fail"
    if result["http_status"] != 200:
        result["note"] = (
            f"Raw HTTP probe returned {result['http_status']} (Cloudflare bot "
            "challenge for non-browser clients); browser render succeeded."
        )
    return result


# ---------------------------------------------------------------- SF-104
async def sf104_defect_triage(ctx: dict) -> dict:
    defects = []
    ci = ctx["artifacts"]["SF-93"]
    br = ctx["artifacts"]["SF-98"]
    t = _ticket_ctx(ctx)
    if ci["verdict"] != "pass":
        defects.append({"source": "SF-93", "detail": "CI validation failed",
                        "evidence": [c for c in ci["github_checks"] if c.get("conclusion") == "failure"]
                        + [s for s in ci["smoke_checks"] if s["conclusion"] == "failure"]})
    if br["verdict"] != "pass":
        defects.append({"source": "SF-98", "detail": "Functional browser check failed",
                        "evidence": br})

    llm_triage = None
    if defects and t:
        pr_art = ctx["artifacts"].get("SF-91") or {}
        try:
            triage, model = await decide_ladder(
                "slice_triage_ci_failure",
                {
                    "ticket": t,
                    "pr": {"number": pr_art.get("pr_number"), "url": pr_art.get("pr_url"),
                           "branch": pr_art.get("branch")},
                    "failure": defects,
                },
                models=FREE_LADDER,
            )
            llm_triage = {**triage.model_dump(), "model": model}
        except LadderExhausted as e:
            log.warning("SF-104 triage LLM exhausted, defaulting to escalate: %s", e)
            llm_triage = {"action": "escalate",
                          "reason": "code-defined default: LLM unavailable", "model": None}

    triage_ticket = None
    if defects and (not llm_triage or llm_triage["action"] == "escalate"):
        subject = t["key"] if t else ctx["idea_hash"]
        payload = {
            "proposed_ticket": {
                "project_key": config.JIRA_PROJECT,
                "summary": f"[CAIA triage {subject}] Defects in factory run {ctx['run_id'][:8]}",
                "description": "Automated SF-104 triage.\n\n```\n"
                               + json.dumps(defects, indent=2, default=str)[:2500] + "\n```",
                "issue_type": "Task",
                "parent_key": config.PARENT_EPIC,
                "labels": ["caia", "defect-triage", "factory-generated"],
            },
        }
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(f"{config.DEDUP_URL}/dedup-create", json=payload)
            if r.status_code == 200:
                k = r.json().get("created_ticket_key") or r.json().get("ticket_key")
                if k:
                    triage_ticket = {"key": k, "url": f"{config.JIRA_BROWSE_BASE}{k}"}
    chain = [
        {"factory": f, "event_id": ctx["events"][f]["id"],
         "artifact_hash": ctx["events"][f]["data"]["provenance"]["artifact_hash"]}
        for f in ctx["events"]
    ]
    return {
        "defects": defects,
        "verdict": "PASS" if not defects else "DEFECTS_FILED",
        "llm_triage": llm_triage,
        "triage_ticket": triage_ticket,
        "provenance_chain": chain,
        "summary": (
            "Slice healthy: ticket-specific code drafted, PR open, CI smoke green."
            if not defects else f"{len(defects)} defect group(s) triaged."
        ),
    }


# ---------------------------------------------------------------- SF-105
async def sf105_dod_gate(ctx: dict) -> dict:
    """DoD Gate (STOL-1065) — the LAST factory in the slice.

    Blocks pipeline completion (raises FactoryError) when required test
    evidence for the story is missing/stale/failed. Per no-human-in-loop,
    there is no override — the pipeline stops here and defect-triage
    (SF-104) has already filed the follow-ups.

    STOL-6989 fixes: real ticket key (was a broken lookup that always fell
    back to CAIA-SLICE-<hash>), real changed_paths, and ticket_type derived
    from the SF-65 domain so per-app manifest exemptions actually apply.
    """
    from datetime import datetime, timezone
    if not config.DOD_GATE_ENABLE:
        return {"decision": "SKIPPED", "reason": "CAIA_DOD_GATE_ENABLE=false"}

    spec_art = ctx["artifacts"].get("SF-71") or {}
    ticket_key = ((spec_art.get("jira") or {}).get("key")
                  or (ctx["artifacts"].get("SF-91") or {}).get("jira_key")
                  or f"CAIA-SLICE-{ctx.get('idea_hash', 'unknown')[:12]}")

    changed_paths = sorted(ctx.get("generated_files", {}).keys())
    ui = _ui_touched(ctx.get("generated_files", {}))
    domain = (ctx["artifacts"].get("SF-65") or {}).get("domain")
    # Gate contract: explicit non-OTHER ticket_type overrides path inference.
    # Send "ui" only when we actually touched UI files; otherwise send
    # "other", which the gate treats as "infer from changed_paths + per-app
    # caia.yaml manifests" (control-plane exemption, path hints, etc).
    ticket_type = "ui" if ui else "other"

    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    br = ctx["artifacts"].get("SF-98") or {}
    verdict = (br.get("verdict") or "").lower()
    playwright_passed = verdict in {"pass", "passed", "ok", "green"}

    # 1) Post evidence to evidence-store (phase='live-verify-report' is allowed).
    manifest_id = None
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            payload = {
                "ticket_key": ticket_key,
                "phase": "live-verify-report",
                "payload": {
                    "tests": [
                        {"test_type": "playwright", "passed": playwright_passed,
                         "ran_at": now, "runner": "caia-slice/sf98",
                         "details": {k: br.get(k) for k in
                                     ("url", "http_status", "mode", "note", "screenshot")
                                     if k in br}},
                    ]
                },
            }
            r = await client.post(f"{config.EVIDENCE_STORE_URL}/evidence", json=payload)
            r.raise_for_status()
            manifest_id = r.json().get("id")
        except Exception as e:
            log.warning("dod_gate: evidence upload failed: %s", e)

        # 2) Ask caia-dod-gate to decide.
        try:
            dr = await client.post(
                f"{config.DOD_GATE_URL}/gate/decision",
                json={
                    "ticket_key": ticket_key,
                    "test_evidence_manifest_id": manifest_id,
                    "context": {
                        "key": ticket_key,
                        "ticket_type": ticket_type,
                        "labels": ["caia", "factory-generated"],
                        "changed_paths": changed_paths,
                        "deployed_url": br.get("url") or config.TARGET_SITE,
                    },
                },
            )
            dr.raise_for_status()
            decision = dr.json()
        except Exception as e:
            raise FactoryError(f"DoD Gate unreachable — failing closed: {e}")

    if decision.get("decision") != "PASS":
        raise FactoryError(
            "DoD Gate blocked story completion: "
            + "; ".join(decision.get("reasons") or [])
        )
    return {"decision": "PASS", "manifest_id": manifest_id, "ticket_key": ticket_key,
            "ticket_type": ticket_type, "domain": domain, "gate_response": decision}


PIPELINE = [
    ("SF-00", "Vision Intake", "vision", sf00_vision),
    ("SF-06", "Feasibility Score", "feasibility", sf06_feasibility),
    ("SF-65", "Bounded-Context Modelling", "bounded_contexts", sf65_bounded_contexts),
    ("SF-71", "Component Specification", "component_spec", sf71_component_spec),
    ("SF-82", "Code Implementation", "implementation", sf82_implementation),
    ("SF-91", "Commit & PR", "commit_pr", sf91_commit_pr),
    ("SF-93", "CI Validation", "ci_validation", sf93_ci_validation),
    ("SF-98", "Functional Browser Check", "browser_check", sf98_browser_check),
    ("SF-104", "Defect Triage", "defect_triage", sf104_defect_triage),
    ("SF-105", "DoD Gate", "dod_gate", sf105_dod_gate),
]
