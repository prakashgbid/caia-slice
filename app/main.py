"""CAIA thin vertical slice service — caia.stolution.com (STOL-1036).

Routes:
    GET  /wizard                    wizard UI
    POST /api/runs                  start a factory run {"idea": "..."}
    GET  /api/runs                  recent runs
    GET  /api/runs/{id}             full run state + step envelopes
    GET  /api/runs/{id}/events      SSE live stream (replays persisted steps)
    POST /api/runs/{id}/cancel      kill switch
    GET  /api/runs/{id}/screenshot  SF-98 browser evidence
    GET  /healthz
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import config, pipeline, store
from .status import install_status_routes
from .contracts import FACTORIES, idea_hash

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="CAIA Thin Vertical Slice", version="1.0.0")
install_status_routes(app)
STATIC = os.path.join(os.path.dirname(__file__), "static")


class RunRequest(BaseModel):
    idea: str = Field(min_length=10, max_length=4000)


@app.on_event("startup")
async def startup() -> None:
    store.init()


@app.get("/healthz")
async def healthz() -> dict:  # noqa: D401
    return {"status": "ok", "service": "caia-slice", "factories": len(FACTORIES)}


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
    asyncio.get_event_loop().create_task(pipeline.run_pipeline(run_id, req.idea))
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
