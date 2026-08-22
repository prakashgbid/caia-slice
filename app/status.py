"""GET /status — aggregated health dashboard for all CAIA services (STOL-1066).

- JSON via Accept: application/json or ?format=json
- HTML (green/red per service) otherwise
- Cached 15s to avoid stampede
- Fires all probes concurrently
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

VERSION = "1.0.0"

# service_id -> {name, url, method, headers, timeout_s}
BROWSERLESS_TOKEN = os.environ.get("CAIA_BROWSERLESS_TOKEN", "")
_SELF_PORT = os.environ.get("PORT", "8099")
SERVICES = [
    {"id": "caia-slice",              "name": "CAIA Slice",              "url": f"http://127.0.0.1:{_SELF_PORT}/healthz"},
    {"id": "caia-wizard-ui",          "name": "CAIA Wizard UI",          "url": "http://127.0.0.1:8191/",         "note": "nginx placeholder"},
    {"id": "caia-dod-gate",           "name": "DoD Gate",                "url": "http://127.0.0.1:9108/healthz"},
    {"id": "caia-context-compiler",   "name": "Context Compiler",        "url": "http://127.0.0.1:8190/"},
    {"id": "caia-opa",                "name": "OPA Policy",              "url": "http://127.0.0.1:8181/health"},
    {"id": "caia-temporal-ui",        "name": "CAIA Temporal UI",        "url": "http://127.0.0.1:8189/"},
    {"id": "stolution-temporal-ui",   "name": "Stolution Temporal UI",   "url": "http://127.0.0.1:8233/"},
    {"id": "stolution-browserless",   "name": "Browserless",             "url": "http://127.0.0.1:13000/pressure",
     "headers": {"Authorization": f"Bearer {BROWSERLESS_TOKEN}"} if BROWSERLESS_TOKEN else {}},
    {"id": "matrix-view",             "name": "Matrix View",             "url": "http://127.0.0.1:8080/healthz"},
    {"id": "evidence-store",          "name": "Evidence Store",          "url": "http://127.0.0.1:8085/healthz"},
    {"id": "dedup-create-service",    "name": "Dedup Create Service",    "url": "http://127.0.0.1:8091/docs",
     "note": "no /healthz — probes /docs"},
    {"id": "jira-proxy",              "name": "Jira Proxy",              "url": "http://127.0.0.1:8094/healthz"},
    {"id": "jira-mcp-server",         "name": "Jira MCP Server",         "url": "http://127.0.0.1:8791/healthz"},
    {"id": "live-verify-runner",      "name": "Live Verify Runner",      "url": "http://127.0.0.1:8118/healthz"},
    {"id": "factory-governance",      "name": "Factory Governance",      "url": "http://127.0.0.1:9843/healthz"},
    {"id": "task-executor",           "name": "Task Executor",           "url": "http://127.0.0.1:9907/healthz"},
]

_cache: dict = {"expires": 0.0, "payload": None}
_cache_lock = asyncio.Lock()
CACHE_TTL_S = 15.0


async def _probe(client: httpx.AsyncClient, svc: dict) -> dict:
    started = time.perf_counter()
    entry = {
        "id": svc["id"],
        "name": svc["name"],
        "url": svc["url"],
        "note": svc.get("note"),
    }
    try:
        resp = await client.get(svc["url"], headers=svc.get("headers") or {}, timeout=3.0)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        healthy = 200 <= resp.status_code < 400
        body_snip = resp.text[:200] if resp.content else ""
        entry.update({
            "healthy": healthy,
            "http_status": resp.status_code,
            "latency_ms": elapsed_ms,
            "body_snippet": body_snip,
            "error": None,
        })
    except Exception as e:  # noqa: BLE001
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        entry.update({
            "healthy": False,
            "http_status": 0,
            "latency_ms": elapsed_ms,
            "body_snippet": "",
            "error": f"{type(e).__name__}: {e}",
        })
    return entry


async def _collect() -> dict:
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(*[_probe(client, s) for s in SERVICES])
    healthy_count = sum(1 for r in results if r["healthy"])
    overall = "ok" if healthy_count == len(results) else ("degraded" if healthy_count > 0 else "down")
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "version": VERSION,
        "service": "caia-slice",
        "overall": overall,
        "healthy": healthy_count,
        "total": len(results),
        "cache_ttl_s": int(CACHE_TTL_S),
        "services": results,
    }


async def _cached() -> dict:
    now = time.time()
    if _cache["payload"] is not None and now < _cache["expires"]:
        cached = dict(_cache["payload"])
        cached["cache_hit"] = True
        cached["cache_age_s"] = round(CACHE_TTL_S - (_cache["expires"] - now), 2)
        return cached
    async with _cache_lock:
        now = time.time()
        if _cache["payload"] is not None and now < _cache["expires"]:
            cached = dict(_cache["payload"])
            cached["cache_hit"] = True
            cached["cache_age_s"] = round(CACHE_TTL_S - (_cache["expires"] - now), 2)
            return cached
        payload = await _collect()
        _cache["payload"] = payload
        _cache["expires"] = now + CACHE_TTL_S
        payload = dict(payload)
        payload["cache_hit"] = False
        payload["cache_age_s"] = 0.0
        return payload


def _render_html(data: dict) -> str:
    overall = data["overall"]
    overall_color = {"ok": "#0a7c2f", "degraded": "#c8850c", "down": "#b3261e"}.get(overall, "#555")
    rows = []
    for svc in data["services"]:
        color = "#0a7c2f" if svc["healthy"] else "#b3261e"
        dot = "&#9679;"
        status_label = "UP" if svc["healthy"] else "DOWN"
        http = svc["http_status"] or "-"
        err = f"<br><span style='color:#b3261e;font-size:11px'>{svc['error']}</span>" if svc.get("error") else ""
        note = f"<br><span style='color:#888;font-size:11px'>{svc['note']}</span>" if svc.get("note") else ""
        body_snip = (svc.get("body_snippet") or "").replace("<", "&lt;").replace(">", "&gt;")[:120]
        body_html = f"<div style='font-family:monospace;color:#666;font-size:11px;margin-top:2px;max-width:520px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap'>{body_snip}</div>" if body_snip else ""
        rows.append(f"""
        <tr>
          <td style="padding:8px;border-bottom:1px solid #eee">
            <span style="color:{color};font-size:20px;line-height:1">{dot}</span>
            <strong style="margin-left:8px">{svc['name']}</strong>
            <span style="color:#888;font-family:monospace;font-size:11px;margin-left:8px">{svc['id']}</span>
            {note}
          </td>
          <td style="padding:8px;border-bottom:1px solid #eee;text-align:center">
            <span style="color:{color};font-weight:600">{status_label}</span>
          </td>
          <td style="padding:8px;border-bottom:1px solid #eee;text-align:center;font-family:monospace">{http}</td>
          <td style="padding:8px;border-bottom:1px solid #eee;text-align:right;font-family:monospace">{svc['latency_ms']}&nbsp;ms</td>
          <td style="padding:8px;border-bottom:1px solid #eee;font-family:monospace;font-size:11px;color:#666;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{svc['url']}{err}{body_html}</td>
        </tr>""")
    rows_html = "".join(rows)
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><title>CAIA Status &mdash; {overall.upper()}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
</head>
<body style="font-family:-apple-system,Segoe UI,Roboto,Ubuntu,sans-serif;background:#f6f7f9;margin:0;padding:24px;color:#222">
  <div style="max-width:1100px;margin:0 auto">
    <div style="display:flex;align-items:center;gap:16px;margin-bottom:16px">
      <h1 style="margin:0;font-size:24px">CAIA Status</h1>
      <span style="background:{overall_color};color:#fff;padding:4px 12px;border-radius:12px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;font-size:12px">{overall}</span>
      <span style="color:#666;font-size:13px">{data['healthy']} of {data['total']} services healthy</span>
    </div>
    <div style="color:#888;font-size:12px;margin-bottom:16px">
      Last check: <strong>{data['generated_at']}</strong>
      &middot; version {data['version']}
      &middot; cache TTL {data['cache_ttl_s']}s
      &middot; cache hit: {str(data.get('cache_hit', False)).lower()} (age {data.get('cache_age_s', 0.0)}s)
      &middot; <a href="/status?format=json" style="color:#3366cc">JSON</a>
    </div>
    <div style="background:#fff;border-radius:8px;box-shadow:0 1px 3px rgba(0,0,0,0.06);overflow:hidden">
      <table style="width:100%;border-collapse:collapse;font-size:13px">
        <thead style="background:#fafafa;color:#666;text-align:left;font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:0.5px">
          <tr>
            <th style="padding:10px 8px">Service</th>
            <th style="padding:10px 8px;text-align:center">Status</th>
            <th style="padding:10px 8px;text-align:center">HTTP</th>
            <th style="padding:10px 8px;text-align:right">Latency</th>
            <th style="padding:10px 8px">Endpoint</th>
          </tr>
        </thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
    <div style="color:#888;font-size:11px;margin-top:12px;text-align:center">
      caia.stolution.com/status &middot; STOL-1066 &middot; auto-refresh disabled (reload to re-check; results cached {data['cache_ttl_s']}s)
    </div>
  </div>
</body></html>"""


def install_status_routes(app):
    @app.get("/status")
    async def status_page(request: Request, format: str | None = None):
        data = await _cached()
        wants_json = (format or "").lower() == "json" or "application/json" in (request.headers.get("accept") or "")
        if wants_json:
            code = 200 if data["overall"] == "ok" else (207 if data["overall"] == "degraded" else 503)
            return JSONResponse(data, status_code=code)
        return HTMLResponse(_render_html(data))
