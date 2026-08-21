"""SF-XX factory contracts — CloudEvents 1.0 envelopes with provenance chain.

Every factory consumes the upstream artifact and emits exactly one envelope:

    {
      "specversion": "1.0",
      "id": "<uuid>",
      "source": "/caia/sf-00-vision-intake",
      "type": "com.caia.factory.sf00.vision.v1",
      "time": "<rfc3339>",
      "subject": "run/<run_id>",
      "datacontenttype": "application/json",
      "data": {
        "run_id": ..., "factory": "SF-00", "status": "succeeded|failed",
        "input_refs": ["sha256:..."],          # hashes of upstream artifacts
        "artifact": {...factory-specific...},
        "provenance": {"parent_event": "<uuid|null>", "artifact_hash": "sha256:..."}
      }
    }

The provenance chain lets any downstream artifact be traced byte-for-byte back
to the original vision prompt (CP-05 requirement in the master blueprint).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone

FACTORIES = [
    ("SF-00", "Vision Intake", "vision"),
    ("SF-06", "Feasibility Score", "feasibility"),
    ("SF-65", "Bounded-Context Modelling", "bounded_contexts"),
    ("SF-71", "Component Specification", "component_spec"),
    ("SF-82", "Code Implementation", "implementation"),
    ("SF-91", "Commit & PR", "commit_pr"),
    ("SF-93", "CI Validation", "ci_validation"),
    ("SF-98", "Functional Browser Check", "browser_check"),
    ("SF-99a", "SAST/DAST Evidence Scan", "sast_dast_scan"),
    ("SF-104", "Defect Triage", "defect_triage"),
    ("SF-105", "DoD Gate", "dod_gate"),
]

SOURCE_SLUGS = {
    "SF-00": "sf-00-vision-intake",
    "SF-06": "sf-06-feasibility-score",
    "SF-65": "sf-65-bounded-context-modelling",
    "SF-71": "sf-71-component-specification",
    "SF-82": "sf-82-code-implementation",
    "SF-91": "sf-91-commit-pr",
    "SF-93": "sf-93-ci-validation",
    "SF-98": "sf-98-functional-browser-check",
    "SF-99a": "sf-99a-sast-dast-scan",
    "SF-104": "sf-104-defect-triage",
    "SF-105": "sf-105-dod-gate",
}


def artifact_hash(artifact: dict) -> str:
    canonical = json.dumps(artifact, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def envelope(
    run_id: str,
    factory: str,
    artifact_kind: str,
    artifact: dict,
    status: str = "succeeded",
    input_refs: list[str] | None = None,
    parent_event: str | None = None,
) -> dict:
    return {
        "specversion": "1.0",
        "id": str(uuid.uuid4()),
        "source": f"/caia/{SOURCE_SLUGS[factory]}",
        "type": f"com.caia.factory.{factory.replace('-', '').lower()}.{artifact_kind}.v1",
        "time": datetime.now(timezone.utc).isoformat(),
        "subject": f"run/{run_id}",
        "datacontenttype": "application/json",
        "data": {
            "run_id": run_id,
            "factory": factory,
            "status": status,
            "input_refs": input_refs or [],
            "artifact": artifact,
            "provenance": {
                "parent_event": parent_event,
                "artifact_hash": artifact_hash(artifact),
            },
        },
    }


def idea_hash(idea: str) -> str:
    """Stable key for idempotent reruns (same idea -> same branch/PR)."""
    return hashlib.sha256(idea.strip().lower().encode()).hexdigest()[:8]
