"""In-service durable orchestrator for the factory pipeline.

Mirrors the Temporal workflow definition in workflows/temporal_workflow.py —
same step order, same contracts. When the CAIA kernel's Temporal cluster
(CP-02) ships, the worker swaps in with zero factory changes.

Features: per-step persistence, SSE fan-out, kill switch (cancel between
steps), idempotent reruns keyed by idea hash, and (STOL-6989) dispatched-
ticket context resolution so every stage adapts to the actual ticket.
"""
from __future__ import annotations

import asyncio
import logging
import traceback

from . import store, ticket as ticket_mod
from .contracts import envelope, idea_hash
from .factories import PIPELINE, FactoryError

log = logging.getLogger("caia.pipeline")

# run_id -> list of asyncio.Queue for SSE subscribers
_subscribers: dict[str, list[asyncio.Queue]] = {}


def subscribe(run_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    _subscribers.setdefault(run_id, []).append(q)
    return q


def unsubscribe(run_id: str, q: asyncio.Queue) -> None:
    if run_id in _subscribers and q in _subscribers[run_id]:
        _subscribers[run_id].remove(q)


async def _publish(run_id: str, msg: dict) -> None:
    for q in _subscribers.get(run_id, []):
        await q.put(msg)


async def run_pipeline(run_id: str, idea: str,
                       ticket_payload: dict | None = None) -> None:
    ihash = idea_hash(idea)
    ctx: dict = {
        "run_id": run_id,
        "idea": idea,
        "idea_hash": ihash,
        "artifacts": {},
        "events": {},
    }

    # STOL-6989: resolve the dispatched-ticket context before any factory
    # runs, so SF-00..SF-105 all see the same authoritative ticket.
    try:
        ctx["ticket"] = await ticket_mod.build_ticket_context(idea, ticket_payload)
    except Exception as e:  # noqa: BLE001 — degrade to wizard mode, never crash intake
        log.warning("ticket context resolution failed for run %s: %s", run_id, e)
        ctx["ticket"] = None
    if ctx["ticket"]:
        store.set_ticket_key(run_id, ctx["ticket"]["key"])
        log.info("run %s is TICKET MODE for %s: %s",
                 run_id, ctx["ticket"]["key"], ctx["ticket"]["summary"][:80])

    parent_event: str | None = None
    final = "succeeded"

    for factory, name, kind, fn in PIPELINE:
        if store.cancel_requested(run_id):
            log.warning("run %s cancelled before %s — kill switch honoured", run_id, factory)
            final = "cancelled"
            await _publish(run_id, {"factory": factory, "name": name, "status": "cancelled"})
            break

        store.upsert_step(run_id, factory, name, "running")
        await _publish(run_id, {"factory": factory, "name": name, "status": "running"})
        try:
            artifact = await fn(ctx)
            input_refs = [
                ctx["events"][f]["data"]["provenance"]["artifact_hash"]
                for f in ctx["events"]
            ][-1:]
            env = envelope(run_id, factory, kind, artifact,
                           input_refs=input_refs, parent_event=parent_event)
            ctx["artifacts"][factory] = artifact
            ctx["events"][factory] = env
            parent_event = env["id"]
            store.upsert_step(run_id, factory, name, "succeeded", env=env)
            await _publish(run_id, {"factory": factory, "name": name,
                                    "status": "succeeded", "event": env})
        except (FactoryError, Exception) as e:  # noqa: BLE001 — report, persist, stop
            err = f"{type(e).__name__}: {e}"
            log.error("factory %s failed: %s\n%s", factory, err, traceback.format_exc())
            store.upsert_step(run_id, factory, name, "failed", error=err)
            await _publish(run_id, {"factory": factory, "name": name,
                                    "status": "failed", "error": err})
            final = "failed"
            break

    store.finish_run(run_id, final)
    await _publish(run_id, {"done": True, "status": final})
