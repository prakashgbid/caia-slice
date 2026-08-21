"""CAIA thin vertical slice service — caia.stolution.com (STOL-1036).

Routes:
    GET  /wizard                    wizard UI
    POST /api/runs                  start a factory run {"idea": "...", "ticket": {...}?}
    GET  /api/runs                  recent runs
    GET  /api/runs/{id}             full run state + step envelopes
    GET  /api/runs/{id}/events      SSE live stream (replays persisted steps)
    POST /api/runs/{id}/cancel      kill switch
    GET  /api/runs/{id}/screenshot  SF-98 browser evidence
    GET  /healthz

STOL-6989: /api/runs accepts an optional structured `ticket` payload
({key, summary, description, labels, priority}) from the orchestrator.
When absent, a leading "STOL-123: ..." line in the idea is parsed and the
full ticket is fetched read-only from Jira, so factory-dispatched runs are
ALWAYS ticket-specific.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import config, pipeline, store
from .status import install_status_routes
from .contracts import FACTORIES, idea_hash

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="CAIA Thin Vertical Slice", version="0.5.0")
install_status_routes(app)
STATIC = os.path.join(os.path.dirname(__file__), "static")


class TicketPayload(BaseModel):
    key: str = Field(min_length=3, max_length=32, pattern=r"^[A-Z][A-Z0-9]*-\d+$")
    summary: str = ""
    description: str = ""
    labels: list[str] = Field(default_factory=list)
    priority: str = ""
    issuetype: str = ""
    status: str = ""


class RunRequest(BaseModel):
    idea: str = Field(min_length=10, max_length=4000)
    ticket: TicketPayload | None = None


@app.on_event("startup")
async def startup() -> None:
    store.init()


@app.get("/healthz")
async def healthz() -> dict:  # noqa: D401
    return {"status": "ok", "service": "caia-slice", "factories": len(FACTORIES)}


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    # STOL-6989 no-op guard: slice_noop_retries_total, slice_ladder_exhausted_total.
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/")
async def root() -> RedirectResponse:
    return RedirectResponse("/wizard")


@app.get("/wizard")
async def wizard() -> FileResponse:
    return FileResponse(os.path.join(STATIC, "wizard.html"), media_type="text/html")


@app.post("/api/runs")
async def create_run(req: RunRequest) -> dict:
    run_id = str(uuid.uuid4())
    store.create_run(run_id, req.idea, idea_hash(req.idea))
    ticket_payload = req.ticket.model_dump() if req.ticket else None
    asyncio.get_event_loop().create_task(
        pipeline.run_pipeline(run_id, req.idea, ticket_payload)
    )
    return {"run_id": run_id}


@app.get("/api/runs")
async def list_runs() -> list[dict]:
    return store.list_runs()


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str) -> dict:
    if not store.get_run(run_id):
        raise HTTPException(404, "run not found")
    store.request_cancel(run_id)
    return {"run_id": run_id, "cancel": "requested"}


@app.get("/api/runs/{run_id}/screenshot")
async def screenshot(run_id: str) -> FileResponse:
    path = store.artifact_path(run_id, "screenshot.png")
    if not os.path.exists(path):
        raise HTTPException(404, "no screenshot for this run")
    return FileResponse(path, media_type="image/png")


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str) -> StreamingResponse:
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")

    async def stream():
        # Replay persisted steps first so late subscribers see full history.
        for s in run["steps"]:
            yield "data: " + json.dumps({
                "factory": s["factory"], "name": s["name"], "status": s["status"],
                "event": s["event"], "error": s["error"],
            }, default=str) + "\n\n"
        if run["status"] != "running":
            yield "data: " + json.dumps({"done": True, "status": run["status"]}) + "\n\n"
            return
        q = pipeline.subscribe(run_id)
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=25)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield "data: " + json.dumps(msg, default=str) + "\n\n"
                if msg.get("done"):
                    return
        finally:
            pipeline.unsubscribe(run_id, q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})
