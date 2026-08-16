"""CAIA thin-slice configuration (STOL-1036).

All integration endpoints are env-driven so the same image runs in any env.
Secrets are injected at deploy time on the box — never baked into the image.
"""
import os

DATA_DIR = os.environ.get("CAIA_DATA_DIR", "/data")

# SF-71 / SF-104 — governed Jira write path (STOL-1005 dedup-create serializer)
DEDUP_URL = os.environ.get("CAIA_DEDUP_URL", "http://127.0.0.1:8091")
JIRA_BROWSE_BASE = os.environ.get("CAIA_JIRA_BROWSE_BASE", "https://thivaan.atlassian.net/browse/")
PARENT_EPIC = os.environ.get("CAIA_PARENT_EPIC", "STOL-1036")
JIRA_PROJECT = os.environ.get("CAIA_JIRA_PROJECT", "STOL")

# SF-71 idempotent reuse — direct Jira read (writes stay on the governed path)
ATLASSIAN_EMAIL = os.environ.get("ATLASSIAN_EMAIL", "")
ATLASSIAN_API_TOKEN = os.environ.get("ATLASSIAN_API_TOKEN", "")

# SF-91 / SF-93 — GitHub (draft PR via git data API; CI via check-runs)
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_REPO = os.environ.get("CAIA_GITHUB_REPO", "prakashgbid/stolution")
GITHUB_BASE_BRANCH = os.environ.get("CAIA_BASE_BRANCH", "main")  # trunk-based (ADR-104)
GITHUB_API = "https://api.github.com"

# SF-98 — functional browser check (reuses stolution-browserless)
BROWSERLESS_URL = os.environ.get("CAIA_BROWSERLESS_URL", "http://127.0.0.1:13000")
BROWSERLESS_TOKEN = os.environ.get("CAIA_BROWSERLESS_TOKEN", "")
TARGET_SITE = os.environ.get("CAIA_TARGET_SITE", "https://stolution.com")

# SF-93 tuning
CI_POLL_SECONDS = int(os.environ.get("CAIA_CI_POLL_SECONDS", "10"))
CI_POLL_TIMEOUT = int(os.environ.get("CAIA_CI_POLL_TIMEOUT", "90"))

# SF-105 — DoD Gate (STOL-1065)
DOD_GATE_URL = os.environ.get("CAIA_DOD_GATE_URL", "http://caia-dod-gate:9108")
DOD_GATE_ENABLE = os.environ.get("CAIA_DOD_GATE_ENABLE", "true").lower() == "true"
EVIDENCE_STORE_URL = os.environ.get("CAIA_EVIDENCE_STORE_URL", "http://stolution-evidence-store:8085")
