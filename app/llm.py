"""LLM decision leaves for the slice (STOL-6989) — caia-ai-decision-sdk wiring.

Per [[code-first-ai-only-for-decisions]]: all control flow stays in
factories.py; this module only registers named decisions (schema + prompt +
model) and provides a free-tier-first fallback ladder. Every call is audited
to Kafka `caia.llm.decisions` by the SDK.

Model ladder policy (live LiteLLM catalog, namespace stolution-ai):
  - free OpenRouter models first (verified $0 by the proxy),
  - `claude-sonnet-4` is the LAST rung for code implementation only, per the
    STOL-6989 brief ("fallback to Sonnet only if free-tier gives unusable
    output").
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from caia_ai_decision.decide import DecisionError, decide
from caia_ai_decision.registry import DecisionSpec, register_decision

from . import metrics

log = logging.getLogger("caia.slice.llm")

# Live LiteLLM aliases (see litellm-config ConfigMap, namespace stolution-ai).
# 2026-08-22 SF-82 stabilization (STOL-6989 follow-up):
#   * REMOVED  openrouter-gpt-oss-free -- OpenRouter migrated it to paid-only
#              (returns 404 "This model is unavailable for free. The paid
#              version is available now - use this slug instead:
#              openai/gpt-oss-20b"). Kept as a rung it wasted every call.
#   * ADDED    openrouter-gemma-free   -- proven $0 + <2s on smoke tests.
#   * ORDER    proven-reliable models first, transiently-429-prone last
#              among the free tier, before paid Sonnet fallback.
FREE_LADDER = [
    "openrouter-nemotron-super-free",
    "openrouter-gemma-free",
    "openrouter-glm-free",
]
CODE_LADDER = [
    "openrouter-nemotron-super-free",
    "openrouter-gemma-free",
    "openrouter-glm-free",
    "claude-sonnet-4",  # paid last resort, authorized by STOL-6989 brief
]


class LadderExhausted(Exception):
    """Every model in the ladder failed or produced invalid output."""


class NoOpModification(ValueError):
    """Raised by a ladder validator when the LLM's output is
    whitespace-normalized identical to what's already on disk.

    This is NOT a hard failure -- it's a false rung-exhaust (the bug
    that motivated this class): before this guard, a no-op consumed a
    ladder rung exactly like a real error, so 3-4 no-ops in a row could
    exhaust the whole CODE_LADDER even though a real change was still
    achievable. `decide_ladder` catches this specifically and retries
    the SAME model once with an enhanced hint before advancing rungs.
    """

    def __init__(self, message: str, instance: BaseModel | None = None) -> None:
        super().__init__(message)
        self.instance = instance


# ------------------------------------------------------------------ schemas
class Feasibility(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    recommendation: Literal["PROCEED", "REVISE"]
    rationale: str
    risks: list[str] = Field(default_factory=list)


class BoundedContext(BaseModel):
    domain: Literal[
        "ui", "backend", "auth", "infra", "integration", "docs", "config", "testing"
    ]
    context_name: str
    rationale: str


class FileToTouch(BaseModel):
    path: str
    action: Literal["create", "modify"]
    reason: str = ""


class ComponentSpecOut(BaseModel):
    component_name: str
    purpose: str
    files_to_touch: list[FileToTouch] = Field(min_length=1, max_length=8)
    api_signature: dict[str, Any] = Field(default_factory=dict)
    acceptance_criteria: list[str] = Field(default_factory=list)


class CodeFile(BaseModel):
    path: str
    content: str


class CodeImplementation(BaseModel):
    files: list[CodeFile] = Field(min_length=1, max_length=10)
    notes: str = ""


class Triage(BaseModel):
    action: Literal["retry", "escalate", "abandon"]
    reason: str


_DECISIONS: dict[str, tuple[type[BaseModel], str, int, float]] = {
    # base name -> (schema, prompt template, max_tokens, per-call timeout_s)
    # Free-tier OpenRouter models are slow on long generations — code-gen
    # needs a generous window before the ladder falls to the next rung.
    "slice_feasibility": (Feasibility, "slice_feasibility.jinja", 1200, 120.0),
    "slice_bounded_context": (BoundedContext, "slice_bounded_context.jinja", 800, 90.0),
    "slice_component_spec": (ComponentSpecOut, "slice_component_spec.jinja", 2500, 240.0),
    "slice_code_implementation": (CodeImplementation, "slice_code_implementation.jinja", 12000, 480.0),
    "slice_triage_ci_failure": (Triage, "slice_triage_ci_failure.jinja", 800, 90.0),
}

_ALL_MODELS = sorted(set(FREE_LADDER + CODE_LADDER))

for _base, (_schema, _template, _max_tok, _timeout) in _DECISIONS.items():
    for _model in _ALL_MODELS:
        register_decision(
            DecisionSpec(
                decision_type=f"{_base}::{_model}",
                schema=_schema,
                model=_model,
                prompt_template=_template,
                default_fallback=None,  # ladder handles fallback; no silent defaults
            )
        )


# ------------------------------------------------------------------ ladder
_NOOP_HINT = (
    "RETRY -- your previous attempt was rejected as a no-op modification: "
    "the file content you returned was whitespace-identical to what's "
    "already on disk. That is not an acceptable answer. Re-read "
    "spec.acceptance_criteria and spec.files_to_touch and make an actual, "
    "meaningful code change that satisfies the ticket. Do not just restate "
    "the existing file content."
)


async def decide_ladder(
    base: str,
    context: dict[str, Any],
    models: list[str] | None = None,
    validate=None,
    timeout: float | None = None,
    noop_retries: int = 1,
) -> tuple[BaseModel, str]:
    """Try each model in the ladder until one returns schema-valid output that
    also passes the caller's semantic `validate(instance)` hook.

    Returns (instance, model_used). Raises LadderExhausted when every rung
    fails — callers decide whether that fails the factory (SF-82: yes) or
    degrades to a deterministic default (SF-06/65: yes).

    No-op guard: a `validate()` hook may raise `NoOpModification` instead of
    a plain `ValueError` to signal "this output is a no-op, not a real
    failure". When that happens we do NOT advance to the next rung
    immediately -- we retry the SAME model up to `noop_retries` more times
    with an enhanced hint (and the rejected output) folded into the context,
    on the theory that a nudge is cheaper and more reliable than burning a
    whole rung of the free-tier ladder. Only after a model no-ops
    `noop_retries + 1` times in a row do we advance to the next rung.
    """
    schema, _template, max_tokens, base_timeout = _DECISIONS[base]
    errors: list[str] = []
    for model in models or FREE_LADDER:
        call_context = context
        for attempt in range(noop_retries + 1):
            try:
                instance = await asyncio.to_thread(
                    decide,
                    f"{base}::{model}",
                    call_context,
                    None,
                    None,
                    timeout or base_timeout,
                    2,  # retries per model; ladder provides breadth
                    max_tokens,
                )
                if validate is not None:
                    validate(instance)
                log.info("%s decided by %s (attempt %d)", base, model, attempt + 1)
                return instance, model
            except NoOpModification as e:
                metrics.slice_noop_retries_total.labels(base=base, model=model).inc()
                if attempt < noop_retries:
                    log.warning(
                        "%s: no-op from %s (attempt %d/%d) — retrying same "
                        "model with enhanced hint, rung NOT consumed",
                        base, model, attempt + 1, noop_retries + 1,
                    )
                    previous_output = None
                    if e.instance is not None and hasattr(e.instance, "files"):
                        previous_output = {f.path: f.content for f in e.instance.files}
                    call_context = {
                        **context,
                        "hint": _NOOP_HINT,
                        "previous_output": previous_output,
                    }
                    continue
                errors.append(
                    f"{model}: NoOpModification: no-op persisted after "
                    f"{noop_retries + 1} attempts"
                )
                log.warning(
                    "%s: %s exhausted %d no-op retries, advancing rung",
                    base, model, noop_retries,
                )
                break
            except (DecisionError, Exception) as e:  # noqa: BLE001 — collect + next rung
                errors.append(f"{model}: {type(e).__name__}: {str(e)[:200]}")
                log.warning("%s failed on %s: %s", base, model, str(e)[:300])
                break
    metrics.slice_ladder_exhausted_total.labels(base=base).inc()
    raise LadderExhausted(f"{base} exhausted ladder: " + " | ".join(errors))


# ------------------------------------------------------------------ validators
_FORBIDDEN_PATH_PARTS = (
    "..", ".env", ".github/workflows", "node_modules/", "secrets", "credentials",
)
_ALLOWED_PATH_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")


def validate_paths(paths: list[str]) -> None:
    for p in paths:
        if not p or p.startswith("/") or not _ALLOWED_PATH_RE.match(p):
            raise ValueError(f"illegal path from LLM: {p!r}")
        low = p.lower()
        for bad in _FORBIDDEN_PATH_PARTS:
            if bad in low:
                raise ValueError(f"forbidden path from LLM: {p!r} (contains {bad!r})")


def validate_spec(spec: ComponentSpecOut) -> None:
    validate_paths([f.path for f in spec.files_to_touch])
    if not spec.component_name.strip():
        raise ValueError("empty component_name")
    if spec.component_name == "FeaturedCategoryBadge":
        # The exact regression STOL-6989 exists to kill: template echo.
        raise ValueError("LLM echoed the legacy template component name")


def _balanced(text: str, open_ch: str, close_ch: str) -> bool:
    return text.count(open_ch) == text.count(close_ch)


_WS_RE = re.compile(r"\s+")


def _normalize_ws(text: str) -> str:
    """Whitespace-agnostic normalization for the no-op diff check."""
    return _WS_RE.sub(" ", text).strip()


def make_impl_validator(spec_paths: list[str], existing: dict[str, str]):
    """Content-level validation for SF-82 output, bound to the SF-71 spec."""
    import json as _json
    import py_compile  # noqa: F401 — documents intent; compile() used directly

    allowed = set(spec_paths)

    def _validate(impl: CodeImplementation) -> None:
        total = 0
        noop_flags: list[bool] = []
        for f in impl.files:
            if f.path not in allowed:
                raise ValueError(f"LLM wrote outside spec: {f.path!r} not in files_to_touch")
            body = f.content
            if not body.strip():
                raise ValueError(f"empty content for {f.path}")
            total += len(body.encode())
            if f.path.endswith(".py"):
                compile(body, f.path, "exec")
            elif f.path.endswith(".json"):
                _json.loads(body)
            elif f.path.endswith((".ts", ".tsx", ".js", ".jsx")):
                if not (_balanced(body, "{", "}") and _balanced(body, "(", ")")):
                    raise ValueError(f"unbalanced braces in {f.path}")
            existing_body = existing.get(f.path)
            noop_flags.append(
                existing_body is not None
                and _normalize_ws(existing_body) == _normalize_ws(body)
            )
        if total > 300_000:
            raise ValueError(f"implementation too large: {total} bytes")
        # No-op guard (false rung-exhaust fix): only treat this as a no-op
        # when EVERY touched file is whitespace-identical to what's already
        # on disk. A partial change (some files genuinely modified, others
        # in the spec left untouched on purpose) is a legitimate diff, not
        # a no-op, and must not trigger the retry-with-hint path.
        if noop_flags and all(noop_flags):
            raise NoOpModification(
                f"no-op modification: all {len(noop_flags)} touched file(s) "
                "are whitespace-identical to existing content",
                instance=impl,
            )

    return _validate
