"""Prometheus metrics for caia-slice.

Kept dependency-free (only prometheus_client), following the pattern
established in apps/task-env-provisioner/service/metrics.py.

STOL-6989 no-op guard: SF-82 code-generation calls the LLM model ladder
(CODE_LADDER). Free-tier models occasionally return content that is
byte/whitespace-identical to the file already on disk (a "no-op"). Before
this guard, a no-op silently consumed a ladder rung like any other failure,
so 3-4 no-ops in a row exhausted the whole ladder and raised LadderExhausted
even though a real code change was still achievable. These metrics let
Grafana distinguish "the model is stalling on this rung" (noop_retries)
from "we genuinely ran out of models" (ladder_exhausted).
"""
from __future__ import annotations

from prometheus_client import Counter

slice_noop_retries_total = Counter(
    "slice_noop_retries_total",
    "SF-82 LLM-ladder no-op modifications detected, retried on the SAME "
    "model with an enhanced hint prompt before advancing to the next rung.",
    ["base", "model"],
)

slice_ladder_exhausted_total = Counter(
    "slice_ladder_exhausted_total",
    "LLM ladder fully exhausted (every rung failed or produced a "
    "persistent no-op) -- raises LadderExhausted.",
    ["base"],
)
