"""Unit tests for the STOL-6989 ticket-mode overhaul.

No network, no LLM, no Jira — pure logic tests runnable in the build
container:  python3 -m pytest tests/test_ticket_mode.py -q
"""
from __future__ import annotations

import asyncio

import pytest

from app import ticket as ticket_mod
from app.contracts import FACTORIES, SOURCE_SLUGS, envelope
from app.factories import PIPELINE, _heuristic_domain, _pr_texts, _repo_hints, _ui_touched
from app.llm import (
    CodeFile,
    CodeImplementation,
    ComponentSpecOut,
    FileToTouch,
    make_impl_validator,
    validate_paths,
    validate_spec,
)


# ------------------------------------------------------------ idea parsing
def test_parse_idea_with_key():
    key, summary, desc = ticket_mod.parse_idea(
        "STOL-4242: Fix retry backoff in bridge\nThe poll loop retries too fast."
    )
    assert key == "STOL-4242"
    assert summary == "Fix retry backoff in bridge"
    assert "poll loop" in desc


def test_parse_idea_without_key():
    key, summary, desc = ticket_mod.parse_idea("Build a neighborhood platform for locals")
    assert key is None
    assert summary.startswith("Build a neighborhood")


def test_adf_to_text():
    adf = {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "hello"},
                                          {"type": "hardBreak"},
                                          {"type": "text", "text": "world"}]}]}
    assert ticket_mod.adf_to_text(adf).strip() == "hello\nworld"


# ------------------------------------------------------------ contracts
def test_sf105_has_envelope_slug():
    # Regression: SF-105 was missing from SOURCE_SLUGS -> KeyError on PASS.
    pipeline_ids = [f[0] for f in PIPELINE]
    assert "SF-105" in pipeline_ids
    for fid in pipeline_ids:
        assert fid in SOURCE_SLUGS, f"{fid} missing envelope slug"
    assert len(FACTORIES) == len(PIPELINE)
    env = envelope("r1", "SF-105", "dod_gate", {"decision": "PASS"})
    assert env["source"].endswith("sf-105-dod-gate")


# ------------------------------------------------------------ validators
def test_validate_paths_rejects_escape_and_secrets():
    for bad in ["../etc/passwd", "/abs/path.py", ".github/workflows/x.yml",
                "apps/web/.env", "a b/c.py"]:
        with pytest.raises(ValueError):
            validate_paths([bad])
    validate_paths(["apps/web/src/components/Badge.tsx", "docs/EA/x.md"])


def test_validate_spec_rejects_template_echo():
    spec = ComponentSpecOut(
        component_name="FeaturedCategoryBadge", purpose="p",
        files_to_touch=[FileToTouch(path="apps/web/src/A.tsx", action="create")],
    )
    with pytest.raises(ValueError):
        validate_spec(spec)


def test_impl_validator_scope_and_syntax():
    v = make_impl_validator(["apps/svc/app/x.py"], {"apps/svc/app/x.py": "OLD = 1\n"})
    # out-of-spec path rejected
    with pytest.raises(ValueError):
        v(CodeImplementation(files=[CodeFile(path="other.py", content="x = 1\n")]))
    # syntax error rejected
    with pytest.raises(SyntaxError):
        v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="def broken(:\n")]))
    # no-op modification rejected
    with pytest.raises(ValueError):
        v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="OLD = 1\n")]))
    # good change accepted
    v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="NEW = 2\n")]))


# ------------------------------------------------------------ heuristics
def test_heuristic_domain():
    assert _heuristic_domain({"summary": "Update README for deploy", "description": ""}) == "docs"
    assert _heuristic_domain({"summary": "Fix React component styling", "description": ""}) == "ui"
    assert _heuristic_domain({"summary": "Refactor payload builder", "description": ""}) == "backend"


def test_repo_hints_extracts_paths():
    hints = _repo_hints({"summary": "Fix apps/caia-slice/app/config.py default",
                         "description": "see packages/ui and bridge.py"})
    assert "apps/caia-slice/app/config.py" in hints
    assert any("bridge.py" in h for h in hints)


def test_ui_touched():
    assert _ui_touched({"apps/web/src/components/A.tsx": "x"})
    assert _ui_touched({"packages/ui/src/B.tsx": "x"})
    assert not _ui_touched({"apps/caia-slice/app/config.py": "x", "docs/EA/a.md": "y"})


# ------------------------------------------------------------ SF-91 texts
def _ticket_ctx_fixture():
    return {
        "run_id": "run-1",
        "idea": "STOL-9001: Tighten bridge rate limit\nLower default to 10/min.",
        "idea_hash": "abcd1234",
        "run_dir": "docs/EA/caia/runs/STOL-9001-abcd1234",
        "ticket": {"key": "STOL-9001", "summary": "Tighten bridge rate limit",
                   "description": "Lower default to 10/min.", "labels": ["AI-ready"],
                   "priority": "High", "url": "https://thivaan.atlassian.net/browse/STOL-9001"},
        "artifacts": {
            "SF-65": {"domain": "backend", "context_name": "FactoryOps"},
            "SF-71": {"component": "rate_limiter", "purpose": "p", "domain": "backend",
                      "files_to_touch": [{"path": "apps/caia-jira-bridge/app/bridge.py",
                                          "action": "modify", "reason": "r"}],
                      "acceptance_criteria": ["default is 10"],
                      "jira": {"key": "STOL-9001",
                               "url": "https://thivaan.atlassian.net/browse/STOL-9001"}},
            "SF-82": {"model": "openrouter-glm-free", "branch": "caia/stol-9001-abcd1234"},
        },
    }


def test_pr_texts_are_ticket_specific():
    commit, title, body = _pr_texts(_ticket_ctx_fixture())
    assert title == "[STOL-9001] Tighten bridge rate limit"
    assert commit.startswith("feat(backend): Tighten bridge rate limit (STOL-9001)")
    assert "STOL-1058" not in title + body + commit
    assert "FeaturedCategoryBadge" not in title + body + commit
    assert "Lower default to 10/min." in body


def test_pr_texts_differ_across_tickets():
    ctx_a = _ticket_ctx_fixture()
    ctx_b = _ticket_ctx_fixture()
    ctx_b["ticket"] = {**ctx_b["ticket"], "key": "STOL-9002",
                       "summary": "Update deploy docs"}
    ctx_b["artifacts"]["SF-71"]["jira"]["key"] = "STOL-9002"
    ctx_b["artifacts"]["SF-65"]["domain"] = "docs"
    a = _pr_texts(ctx_a)
    b = _pr_texts(ctx_b)
    assert a[1] != b[1] and a[0] != b[0] and a[2] != b[2]


# ------------------------------------------------------------ ticket context
def test_build_ticket_context_wizard_mode():
    result = asyncio.run(
        ticket_mod.build_ticket_context("Build a neighborhood platform", None)
    )
    assert result is None


def test_build_ticket_context_explicit_payload():
    result = asyncio.run(
        ticket_mod.build_ticket_context(
            "STOL-7: x", {"key": "STOL-7", "summary": "S", "description": "D"})
    )
    assert result["key"] == "STOL-7" and result["description"] == "D"
