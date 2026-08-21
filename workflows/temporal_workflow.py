"""Temporal workflow definition for the CAIA thin vertical slice (STOL-1036).

This is the canonical CP-02 orchestration contract for the 9-factory chain
SF-00 → SF-06 → SF-65 → SF-71 → SF-82 → SF-91 → SF-93 → SF-98 → SF-99a → SF-104.
(SF-99a SAST/DAST evidence stage added 2026-08-21, STOL-9901.)

The in-service orchestrator (app/pipeline.py) mirrors this definition 1:1 and
serves as the executing engine until the kernel's Temporal cluster (Epic 1 /
CP-02) is deployed. When it ships, run:

    python -m workflows.worker   # registers activities + this workflow

and point POST /api/runs at Temporal instead of the in-process task — factory
code is shared, so no factory changes are required.
"""
from __future__ import annotations

from datetime import timedelta

from temporalio import activity, workflow

TASK_QUEUE = "caia-thin-slice"

RETRYABLE_STEP_TIMEOUT = timedelta(minutes=5)


# Activities wrap the exact same factory functions used by app/pipeline.py.
@activity.defn
async def run_factory(payload: dict) -> dict:
    """payload: {"factory": "SF-XX", "ctx": {...serializable run context...}}"""
    from app.factories import PIPELINE  # local import: activities run in worker

    factory = payload["factory"]
    ctx = payload["ctx"]
    fn = next(f for code, _, _, f in PIPELINE if code == factory)
    artifact = await fn(ctx)
    return {"artifact": artifact, "ctx": ctx}


@workflow.defn
class CaiaThinSliceWorkflow:
    """One vision prompt in, one merged-and-verified change out."""

    @workflow.run
    async def run(self, run_id: str, idea: str, idea_hash: str) -> dict:
        from app.contracts import envelope  # deterministic, safe in workflow sandbox

        ctx: dict = {"run_id": run_id, "idea": idea, "idea_hash": idea_hash,
                     "artifacts": {}, "events": {}}
        parent_event = None
        order = ["SF-00", "SF-06", "SF-65", "SF-71", "SF-82", "SF-91", "SF-93",
                 "SF-98", "SF-99a", "SF-104"]
        kinds = {"SF-00": "vision", "SF-06": "feasibility", "SF-65": "bounded_contexts",
                 "SF-71": "component_spec", "SF-82": "implementation",
                 "SF-91": "commit_pr", "SF-93": "ci_validation",
                 "SF-98": "browser_check", "SF-99a": "sast_dast_scan",
                 "SF-104": "defect_triage"}

        for factory in order:
            result = await workflow.execute_activity(
                run_factory,
                {"factory": factory, "ctx": ctx},
                start_to_close_timeout=RETRYABLE_STEP_TIMEOUT,
                task_queue=TASK_QUEUE,
            )
            ctx = result["ctx"]
            env = envelope(run_id, factory, kinds[factory], result["artifact"],
                           parent_event=parent_event)
            ctx["artifacts"][factory] = result["artifact"]
            ctx["events"][factory] = env
            parent_event = env["id"]

        return {"run_id": run_id, "status": "succeeded",
                "verdict": ctx["artifacts"]["SF-104"]["verdict"]}
