"""Regression tests for the sibling #48 stage-stabilization fix (2026-08-22).

Covers two gaps found by running a live smoke ticket (STOL-999001) through
SF-91/93/98/99a on s903:

1. SF-93 never posted any evidence to evidence-store (no `functional` type
   ever emitted, contract violation).
2. SF-98/SF-105 never posted a11y/cwv evidence, so caia-dod-gate's rules.py
   (which requires TestType.A11Y + TestType.CWV for every UI ticket) blocked
   every UI-domain run with "no evidence for required test 'a11y'; no
   evidence for required test 'cwv'" -- reproduced live on run 17c683f7.

No network, no LLM -- httpx is monkeypatched.  Run:
    python3 -m pytest tests/test_sf98_sf93_evidence.py -q
"""
from __future__ import annotations

import pytest

from app import factories


class _FakeResponse:
    def __init__(self, json_data=None, status_code=200, content=b""):
        self._json = json_data or {}
        self.status_code = status_code
        self.content = content
        self.text = ""

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeAsyncClient:
    """Swaps in for httpx.AsyncClient inside the factory under test."""

    posted: list[dict] = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, **kw):
        if url == factories.config.TARGET_SITE:
            return _FakeResponse(status_code=200)
        raise AssertionError(f"unexpected GET {url}")

    async def post(self, url, **kw):
        if url.endswith("/screenshot"):
            return _FakeResponse(content=b"x" * 20_000, status_code=200)
        if url.endswith("/evidence"):
            _FakeAsyncClient.posted.append(kw.get("json"))
            return _FakeResponse(json_data={"id": "fake-manifest-id", "signature": "sig"},
                                 status_code=201)
        raise AssertionError(f"unexpected POST {url}")


@pytest.fixture(autouse=True)
def _patch_httpx(monkeypatch, tmp_path):
    monkeypatch.setattr(factories.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(factories.store, "artifact_path",
                        lambda run_id, name: str(tmp_path / name))
    _FakeAsyncClient.posted = []
    yield


def _ctx(ci_checks):
    return {
        "run_id": "test-run",
        "generated_files": {"apps/caia-web/src/components/Banner.tsx": "export default () => null;"},
        "artifacts": {"SF-93": {"github_checks": ci_checks}, "SF-65": {"domain": "ui"}},
    }


@pytest.mark.asyncio
async def test_sf98_ui_touched_emits_a11y_and_cwv_pass_when_ci_green():
    ctx = _ctx([
        {"name": "axe-core scan", "status": "completed", "conclusion": "success"},
        {"name": "Pa11y scan", "status": "completed", "conclusion": "success"},
        {"name": "Lighthouse CI", "status": "completed", "conclusion": "success"},
    ])
    result = await factories.sf98_browser_check(ctx)
    assert result["verdict"] == "pass"
    assert result["a11y_tests"][0]["test_type"] == "a11y"
    assert result["a11y_tests"][0]["passed"] is True
    assert result["cwv_tests"][0]["test_type"] == "cwv"
    assert result["cwv_tests"][0]["passed"] is True


@pytest.mark.asyncio
async def test_sf98_a11y_fails_when_axe_core_fails():
    ctx = _ctx([
        {"name": "axe-core scan", "status": "completed", "conclusion": "failure"},
        {"name": "Lighthouse CI", "status": "completed", "conclusion": "success"},
    ])
    result = await factories.sf98_browser_check(ctx)
    assert result["a11y_tests"][0]["passed"] is False
    assert result["cwv_tests"][0]["passed"] is True


@pytest.mark.asyncio
async def test_sf98_skipped_ci_jobs_treated_as_infra_side_not_failure():
    # Draft PR / path-filtered jobs show "skipped" -- must not block the gate.
    ctx = _ctx([
        {"name": "axe-core scan", "status": "completed", "conclusion": "skipped"},
        {"name": "Lighthouse CI", "status": "completed", "conclusion": "skipped"},
    ])
    result = await factories.sf98_browser_check(ctx)
    assert result["a11y_tests"][0]["passed"] is True
    assert result["cwv_tests"][0]["passed"] is True


@pytest.mark.asyncio
async def test_sf98_non_ui_ticket_still_skips_and_emits_no_a11y_cwv():
    ctx = {
        "run_id": "test-run",
        "generated_files": {"apps/api/handlers.py": "def f(): pass"},
        "artifacts": {"SF-93": {"github_checks": []}, "SF-65": {"domain": "backend"}},
    }
    result = await factories.sf98_browser_check(ctx)
    assert result["mode"] == "skipped-non-ui"
    assert "a11y_tests" not in result
    assert "cwv_tests" not in result


@pytest.mark.asyncio
async def test_sf93_posts_functional_evidence():
    ctx = {
        "run_id": "test-run",
        "pr_head_sha": "deadbeef",
        "generated_files": {"apps/caia-web/src/components/Banner.tsx": "export default () => null;"},
        "artifacts": {"SF-71": {"jira": {"key": "STOL-999001"}}, "SF-91": {"jira_key": "STOL-999001"}},
    }

    async def fake_gh(client, method, path, **kw):
        assert path.endswith("/check-runs")
        return {"check_runs": [
            {"name": "lint-and-build", "status": "completed", "conclusion": "success"},
        ]}

    factories._gh.__wrapped__ = None  # no-op guard if ever wrapped
    import app.factories as f
    orig_gh = f._gh
    f._gh = fake_gh
    try:
        result = await f.sf93_ci_validation(ctx)
    finally:
        f._gh = orig_gh

    assert result["verdict"] == "pass"
    assert result["functional_test"]["test_type"] == "functional"
    assert result["functional_test"]["passed"] is True
    assert result["evidence_manifest_id"] == "fake-manifest-id"
    assert len(_FakeAsyncClient.posted) == 1
    assert _FakeAsyncClient.posted[0]["phase"] == "ci-report"
    assert _FakeAsyncClient.posted[0]["payload"]["tests"][0]["test_type"] == "functional"
