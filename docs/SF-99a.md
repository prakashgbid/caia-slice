# SF-99a — SAST/DAST Evidence Scan

**Function:** `sf99a_sast_dast_scan` in `apps/caia-slice/app/factories.py` (shipped STOL-9901, commit `cdc6430`, 2026-08-21)
**Reuse:** Semgrep (offline ruleset, `security-rules/semgrep-rules.yml`) + Bandit (Python) + Trivy (`fs --scanners vuln,secret`). Runs unconditionally (not gated on UI/domain) between SF-98 and SF-104.

## Contract
```json
{
  "runner": "sf99a-semgrep-trivy-bandit", "test_type": "sast_dast",
  "ticket_type": "ui|cross_cutting", "domain": "string", "ticket_key": "string",
  "verdict": "pass|fail", "critical_or_high_count": 0, "findings": [...max 50],
  "tool_summary": {"semgrep": {"exit_code":0,"count":0,"critical_or_high":0}, "bandit": {...}, "trivy": {...}},
  "evidence_manifest_id": "string|null",
  "sast_dast_tests": [
    {"test_type": "sast", "passed": true, "ran_at": "ISO8601", "runner": "sf99a-semgrep-trivy-bandit", "details": {"scan_type": "sast_dast", "semgrep_findings": 0, "semgrep_critical_or_high": 0, "bandit_findings": 0, "bandit_critical_or_high": 0}},
    {"test_type": "dast", "passed": true, "ran_at": "ISO8601", "runner": "sf99a-semgrep-trivy-bandit", "details": {"scan_type": "sast_dast", "trivy_findings": 0, "trivy_critical_or_high": 0}}
  ]
}
```
Deliberately posts `test_type: sast` and `test_type: dast` (not a combined `"sast_dast"` value) because `caia-dod-gate`'s `TestType` enum has no such value and would silently drop it. `scan_type: sast_dast` in `details` carries the combined-scan intent. Verdict fails iff `critical_or_high_count > 0` across all three tools (semgrep ERROR, bandit HIGH, trivy CRITICAL/HIGH).

## Verified live (smoke run 17c683f7, ticket STOL-999001, 2026-08-22)
`evidence_manifest_id: af97047f-667b-49b6-a6f8-875a625339f3` — real evidence-store record, `phase: "sast-dast-report"`, zero findings (clean synthetic .tsx file), verdict `pass`. SF-105 correctly folded `sast_dast_tests` into its own manifest — SAST/DAST is NOT the blocker in this pipeline; a11y/cwv is (see SF-98.md).

## Status: STABLE — no bugs found. This is the reference pattern the SF-93/SF-98 fixes (2026-08-22) followed.
