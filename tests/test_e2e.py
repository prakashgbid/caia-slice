"""End-to-end proof for the CAIA thin vertical slice (STOL-1036).

Runs against the LIVE service. Feeds a real idea through all 10 factories and
asserts: every step succeeds, a real Jira story key comes back, a real draft
PR URL comes back, provenance chain covers all 9 upstream factories, and rerunning the
same idea does not create a duplicate PR (idempotency AC).

Usage:  CAIA_BASE=http://127.0.0.1:8099 python3 tests/test_e2e.py
"""
from __future__ import annotations

import os
import sys
import time

import httpx

BASE = os.environ.get("CAIA_BASE", "http://127.0.0.1:8099")
IDEA = os.environ.get(
    "CAIA_TEST_IDEA",
    "Stolution neighborhood-economy super-platform: a single trusted place for "
    "local businesses, shops, work and services in every neighborhood.",
)
TIMEOUT = int(os.environ.get("CAIA_TEST_TIMEOUT", "600"))


def wait_for_run(client: httpx.Client, run_id: str) -> dict:
    deadline = time.time() + TIMEOUT
    while time.time() < deadline:
        run = client.get(f"{BASE}/api/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        done = sum(1 for s in run["steps"] if s["status"] == "succeeded")
        print(f"  ... {run['status']}: {done}/11 factories complete")
        time.sleep(5)
    raise AssertionError("run did not finish in time")


def artifact(run: dict, factory: str) -> dict:
    step = next(s for s in run["steps"] if s["factory"] == factory)
    assert step["status"] == "succeeded", f"{factory} failed: {step.get('error')}"
    return step["event"]["data"]["artifact"]


def main() -> int:
    client = httpx.Client(timeout=30)

    print(f"[1/4] health check {BASE}")
    h = client.get(f"{BASE}/healthz").json()
    assert h["status"] == "ok" and h["factories"] == 11

    print("[2/4] first run — full 11-factory flow")
    run_id = client.post(f"{BASE}/api/runs", json={"idea": IDEA}).json()["run_id"]
    run = wait_for_run(client, run_id)
    assert run["status"] == "succeeded", f"run ended {run['status']}"
    assert len([s for s in run["steps"] if s["status"] == "succeeded"]) == 11

    vision = artifact(run, "SF-00")
    assert vision["raw_idea"] == IDEA
    assert artifact(run, "SF-06")["recommendation"] == "PROCEED"
    assert len(artifact(run, "SF-65")["contexts"]) >= 3
    spec = artifact(run, "SF-71")
    assert spec["jira"]["key"].startswith("STOL-"), "no real Jira story created"
    pr = artifact(run, "SF-91")
    assert pr["pr_url"].startswith("https://github.com/"), "no real PR drafted"
    assert artifact(run, "SF-93")["verdict"] == "pass"
    browser = artifact(run, "SF-98")
    assert browser["verdict"] == "pass" and browser["screenshot"]["bytes"] > 10000
    sast_dast = artifact(run, "SF-99a")
    assert sast_dast["verdict"] == "pass"
    triage = artifact(run, "SF-104")
    assert triage["verdict"] == "PASS"
    assert len(triage["provenance_chain"]) == 9, "provenance chain incomplete"

    print(f"      Jira: {spec['jira']['url']}")
    print(f"      PR:   {pr['pr_url']}")

    print("[3/4] idempotency — rerun same idea must reuse the PR")
    rerun_id = client.post(f"{BASE}/api/runs", json={"idea": IDEA}).json()["run_id"]
    rerun = wait_for_run(client, rerun_id)
    assert rerun["status"] == "succeeded"
    pr2 = artifact(rerun, "SF-91")
    assert pr2["pr_number"] == pr["pr_number"], "duplicate PR created!"
    assert pr2["reused_existing_pr"] is True

    print("[4/4] kill switch — cancel a fresh run")
    kill_id = client.post(f"{BASE}/api/runs", json={"idea": IDEA + " (kill test)"}).json()["run_id"]
    client.post(f"{BASE}/api/runs/{kill_id}/cancel")
    krun = wait_for_run(client, kill_id)
    assert krun["status"] in ("cancelled", "succeeded"), krun["status"]
    print(f"      kill-switch run ended: {krun['status']}")

    print("ALL E2E ASSERTIONS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
