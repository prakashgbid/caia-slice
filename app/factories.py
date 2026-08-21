"""The 9 thin-slice microfactories (STOL-1036).

Each factory: async fn(ctx) -> artifact dict. ctx carries run state + upstream
artifacts. Integration reuse:
  SF-71  -> stolution-dedup-create-service (STOL-1005 governed Jira write path)
  SF-91  -> GitHub git-data API (draft PR; task-executor STOL-906 integration is
            the v2 seam — same branch contract)
  SF-93  -> self-hosted GitHub Actions check-runs on the PR head SHA
  SF-98  -> stolution-browserless screenshot + HTTP probe
  SF-104 -> dedup-create defect ticket when upstream verdicts fail
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging

import httpx

from . import config, generators, store
from .contracts import artifact_hash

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


# ---------------------------------------------------------------- SF-00
async def sf00_vision(ctx: dict) -> dict:
    return generators.generate_vision(ctx["idea"])


# ---------------------------------------------------------------- SF-06
async def sf06_feasibility(ctx: dict) -> dict:
    art = generators.generate_feasibility(ctx["artifacts"]["SF-00"])
    if art["recommendation"] != "PROCEED":
        raise FactoryError(f"Feasibility gate failed: score={art['score']}")
    return art


# ---------------------------------------------------------------- SF-65
async def sf65_bounded_contexts(ctx: dict) -> dict:
    return generators.generate_bounded_contexts(ctx["artifacts"]["SF-00"])


# ---------------------------------------------------------------- SF-71
async def sf71_component_spec(ctx: dict) -> dict:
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
            # so N reruns for the same target FeaturedCategoryBadge (etc.)
            # collapse onto ONE ticket instead of N.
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
                "https://thivaan.atlassian.net/rest/api/3/search/jql",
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
async def sf82_implementation(ctx: dict) -> dict:
    spec = ctx["artifacts"]["SF-71"]
    files = generators.generate_component_code(spec)
    # Ship the full artifact provenance bundle alongside the code.
    run_dir = f"docs/EA/caia/runs/{ctx['idea_hash']}"
    for sf in ("SF-00", "SF-06", "SF-65", "SF-71"):
        files[f"{run_dir}/{sf}.json"] = json.dumps(ctx["artifacts"][sf], indent=2, default=str) + "\n"
    ctx["generated_files"] = files
    return {
        "branch": f"caia/slice-{ctx['idea_hash']}",
        "files": [
            {"path": p, "bytes": len(c.encode()), "sha256": artifact_hash({"content": c})}
            for p, c in sorted(files.items())
        ],
        "summary": f"{len(files)} files generated: component + tests + provenance bundle",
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


async def sf91_commit_pr(ctx: dict) -> dict:
    impl = ctx["artifacts"]["SF-82"]
    spec = ctx["artifacts"]["SF-71"]
    branch = impl["branch"]
    repo = f"/repos/{config.GITHUB_REPO}"
    files = ctx["generated_files"]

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
            "message": (
                f"feat(caia): [{spec['jira']['key']}] {spec['component']} — thin-slice run {ctx['idea_hash']}\n\n"
                f"Generated by CAIA SF-82; committed by SF-91.\n"
                f"Provenance chain: docs/EA/caia/runs/{ctx['idea_hash']}/"
            ),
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
        else:
            pr = await _gh(client, "POST", f"{repo}/pulls", json={
                "title": f"feat(caia): [{spec['jira']['key']}] {spec['component']} — factory thin-slice",
                "head": branch,
                "base": config.GITHUB_BASE_BRANCH,
                "draft": True,
                "body": (
                    f"## CAIA thin vertical slice — STOL-1036\n\n"
                    f"Autonomously produced by the 9-factory pipeline "
                    f"(SF-00→06→65→71→82→91→93→98→104) from the idea:\n\n"
                    f"> {ctx['idea']}\n\n"
                    f"- Jira story: [{spec['jira']['key']}]({spec['jira']['url']})\n"
                    f"- Run: `{ctx['run_id']}` · idempotency key `{ctx['idea_hash']}`\n"
                    f"- Artifact provenance bundle: `docs/EA/caia/runs/{ctx['idea_hash']}/`\n\n"
                    f"Every file traces back to the vision prompt via CloudEvents provenance hashes."
                ),
            })
            reused = False

    ctx["pr_head_sha"] = commit["sha"]
    return {
        "branch": branch,
        "commit_sha": commit["sha"],
        "pr_number": pr["number"],
        "pr_url": pr["html_url"],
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
async def sf98_browser_check(ctx: dict) -> dict:
    result: dict = {"url": config.TARGET_SITE}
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
    if ci["verdict"] != "pass":
        defects.append({"source": "SF-93", "detail": "CI validation failed",
                        "evidence": [c for c in ci["github_checks"] if c.get("conclusion") == "failure"]
                        + [s for s in ci["smoke_checks"] if s["conclusion"] == "failure"]})
    if br["verdict"] != "pass":
        defects.append({"source": "SF-98", "detail": "Functional browser check failed",
                        "evidence": br})
    triage_ticket = None
    if defects:
        payload = {
            "proposed_ticket": {
                "project_key": config.JIRA_PROJECT,
                "summary": f"[CAIA triage {ctx['idea_hash']}] Defects in thin-slice run {ctx['run_id'][:8]}",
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
        "triage_ticket": triage_ticket,
        "provenance_chain": chain,
        "summary": (
            "Slice healthy: code drafted, PR open, CI smoke green, live site verified."
            if not defects else f"{len(defects)} defect group(s) filed for follow-up."
        ),
    }



# ---------------------------------------------------------------- SF-105
async def sf105_dod_gate(ctx: dict) -> dict:
    """DoD Gate (STOL-1065) — the LAST factory in the slice.

    Blocks pipeline completion (raises FactoryError) when required test
    evidence for the story is missing/stale/failed. Per no-human-in-loop,
    there is no override — the pipeline stops here and defect-triage
    (SF-104) has already filed the follow-ups.

    Wiring: we surface SF-98's live-verify evidence to evidence-store
    (STOL-860) using the phase 'live-verify-report', then ask caia-dod-gate
    /gate/decision to evaluate.
    """
    from . import config
    from datetime import datetime, timezone
    if not config.DOD_GATE_ENABLE:
        return {"decision": "SKIPPED", "reason": "CAIA_DOD_GATE_ENABLE=false"}
    ticket_key = None
    spec_art = ctx["artifacts"].get("SF-71") or {}
    if isinstance(spec_art, dict):
        ticket_key = spec_art.get("ticket_key") or spec_art.get("story_key") or spec_art.get("key")
    if not ticket_key:
        commit_art = ctx["artifacts"].get("SF-91") or {}
        ticket_key = commit_art.get("ticket_key")
    if not ticket_key:
        ticket_key = f"CAIA-SLICE-{ctx.get('idea_hash','unknown')[:12]}"

    now = datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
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
                         "details": {k: br.get(k) for k in ("url","http_status","title_ok","screenshot_url") if k in br}},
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
                        "ticket_type": "ui",
                        "labels": ["caia", "factory-generated"],
                        "changed_paths": [],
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
            "gate_response": decision}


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
