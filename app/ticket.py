"""Ticket-context extraction for dispatched factory runs (STOL-6989).

The orchestrator dispatches runs as POST /api/runs {"idea": "STOL-123: <summary>\n<desc>"}.
This module parses the ticket key out of the idea text and fetches the FULL
ticket (summary, description, labels, priority, issuetype) read-only from
Jira, so every downstream SF-## stage adapts to the actual dispatched ticket
instead of the historical FeaturedCategoryBadge template.

Writes to Jira stay on the governed dedup-create path — this module is
strictly read-only.
"""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from . import config

log = logging.getLogger("caia.ticket")

TICKET_RE = re.compile(r"^\s*([A-Z][A-Z0-9]*-\d+)\s*[:\-—]\s*(.*)$")


def parse_idea(idea: str) -> tuple[str | None, str, str]:
    """Parse '<KEY>: <summary>\\n<description>' -> (key|None, summary, description)."""
    lines = idea.strip().splitlines()
    first = lines[0].strip() if lines else ""
    rest = "\n".join(lines[1:]).strip()
    m = TICKET_RE.match(first)
    if not m:
        return None, first, rest
    return m.group(1), m.group(2).strip(), rest


def adf_to_text(node: Any) -> str:
    """Flatten an Atlassian Document Format tree to plain text (best effort)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    if isinstance(node, dict):
        ntype = node.get("type")
        if ntype == "text":
            return node.get("text", "")
        if ntype == "hardBreak":
            return "\n"
        inner = adf_to_text(node.get("content", []))
        if ntype in ("paragraph", "heading", "listItem", "codeBlock", "blockquote"):
            return inner + "\n"
        return inner
    return ""


async def fetch_ticket(key: str) -> dict[str, Any] | None:
    """Read-only Jira issue fetch. Returns a normalized ticket dict or None."""
    if not (config.ATLASSIAN_EMAIL and config.ATLASSIAN_API_TOKEN):
        log.warning("ticket fetch skipped for %s: no Atlassian read creds in env", key)
        return None
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(
                f"{config.JIRA_API_BASE}/rest/api/3/issue/{key}",
                params={"fields": "summary,description,labels,priority,issuetype,status"},
                auth=(config.ATLASSIAN_EMAIL, config.ATLASSIAN_API_TOKEN),
            )
    except httpx.HTTPError as e:
        log.warning("ticket fetch failed for %s: %s", key, e)
        return None
    if r.status_code != 200:
        log.warning("ticket fetch %s -> HTTP %s", key, r.status_code)
        return None
    f = r.json().get("fields") or {}
    return {
        "key": key,
        "summary": (f.get("summary") or "").strip(),
        "description": adf_to_text(f.get("description")).strip()[:8000],
        "labels": f.get("labels") or [],
        "priority": ((f.get("priority") or {}).get("name")) or "Medium",
        "issuetype": ((f.get("issuetype") or {}).get("name")) or "Task",
        "status": ((f.get("status") or {}).get("name")) or "",
        "url": f"{config.JIRA_BROWSE_BASE}{key}",
    }


async def build_ticket_context(idea: str,
                               explicit: dict[str, Any] | None = None
                               ) -> dict[str, Any] | None:
    """Resolve the dispatched-ticket context for a run.

    Priority: explicit structured payload (future orchestrator contract) >
    Jira fetch by parsed key > minimal parsed fallback. Returns None for
    wizard/idea-only runs (no ticket key anywhere).
    """
    key, summary, description = parse_idea(idea)
    if explicit and explicit.get("key"):
        base = {
            "key": explicit["key"],
            "summary": explicit.get("summary") or summary or explicit["key"],
            "description": (explicit.get("description") or description or "")[:8000],
            "labels": explicit.get("labels") or [],
            "priority": explicit.get("priority") or "Medium",
            "issuetype": explicit.get("issuetype") or "Task",
            "status": explicit.get("status") or "",
            "url": f"{config.JIRA_BROWSE_BASE}{explicit['key']}",
        }
        if not base["description"]:
            fetched = await fetch_ticket(base["key"])
            if fetched and fetched.get("description"):
                base["description"] = fetched["description"]
                base["labels"] = base["labels"] or fetched["labels"]
        return base
    if not key:
        return None
    fetched = await fetch_ticket(key)
    if fetched and (fetched.get("summary") or fetched.get("description")):
        if not fetched["summary"]:
            fetched["summary"] = summary or key
        if not fetched["description"] and description:
            fetched["description"] = description
        return fetched
    # Jira unreachable — still run ticket-specific with what the dispatcher sent.
    return {
        "key": key,
        "summary": summary or key,
        "description": description[:8000],
        "labels": [],
        "priority": "Medium",
        "issuetype": "Task",
        "status": "",
        "url": f"{config.JIRA_BROWSE_BASE}{key}",
    }
