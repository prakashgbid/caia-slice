"""Unit tests for the SF-82 no-op guard (STOL-6989 follow-up).

Root cause: `make_impl_validator` used to raise a plain ValueError for a
no-op modification, indistinguishable (inside `decide_ladder`) from a real
failure -- so 3-4 no-ops in a row on the free-tier CODE_LADDER burned every
rung and raised LadderExhausted even though a real change was still
achievable ("false rung-exhaust").

Fix: `make_impl_validator` raises `NoOpModification` (a ValueError
subclass, so old callers that catch ValueError still work) only when ALL
touched files are whitespace-normalized identical to what's on disk.
`decide_ladder` catches `NoOpModification` specifically and retries the
SAME model once with an enhanced hint before advancing to the next rung.

No network, no LLM, no Jira -- pure logic + monkeypatched decide().
Run: python3 -m pytest tests/test_noop_guard.py -q
"""
from __future__ import annotations

import asyncio

import pytest

from app import llm as llm_mod
from app.llm import (
    CodeFile,
    CodeImplementation,
    LadderExhausted,
    NoOpModification,
    decide_ladder,
    make_impl_validator,
)


# ------------------------------------------------------------ validator
def test_full_noop_raises_noop_modification():
    v = make_impl_validator(
        ["apps/svc/app/x.py"], {"apps/svc/app/x.py": "OLD = 1\n"}
    )
    with pytest.raises(NoOpModification):
        v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="OLD = 1\n")]))


def test_noop_is_still_a_value_error_for_backward_compat():
    # Existing callers that do `except ValueError` must keep working.
    v = make_impl_validator(
        ["apps/svc/app/x.py"], {"apps/svc/app/x.py": "OLD = 1\n"}
    )
    with pytest.raises(ValueError):
        v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="OLD = 1\n")]))


def test_whitespace_only_diff_counts_as_noop():
    v = make_impl_validator(
        ["apps/svc/app/x.py"], {"apps/svc/app/x.py": "OLD = 1\n"}
    )
    # Same statement, only inter-token spacing / trailing blank lines differ
    # (kept at column 0 so it stays valid top-level Python -- leading
    # indentation would be a different, unrelated SyntaxError).
    with pytest.raises(NoOpModification):
        v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="OLD   =   1\n\n\n")]))


def test_partial_change_is_not_a_noop():
    # Two files in spec; only one is a real change, the other is untouched
    # on purpose. This must NOT be flagged as a no-op.
    v = make_impl_validator(
        ["apps/svc/app/a.py", "apps/svc/app/b.py"],
        {"apps/svc/app/a.py": "A = 1\n", "apps/svc/app/b.py": "B = 1\n"},
    )
    v(CodeImplementation(files=[
        CodeFile(path="apps/svc/app/a.py", content="A = 2\n"),  # real change
        CodeFile(path="apps/svc/app/b.py", content="B = 1\n"),  # untouched
    ]))


def test_real_change_accepted():
    v = make_impl_validator(
        ["apps/svc/app/x.py"], {"apps/svc/app/x.py": "OLD = 1\n"}
    )
    v(CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content="NEW = 2\n")]))


# ------------------------------------------------------------ decide_ladder
def _impl(content: str) -> CodeImplementation:
    return CodeImplementation(files=[CodeFile(path="apps/svc/app/x.py", content=content)], notes="")


def test_noop_retries_same_model_before_advancing_rung(monkeypatch):
    """First call from model A no-ops; retry (same model, with hint) succeeds.
    Model B must never be called -- the rung was not consumed."""
    calls: list[tuple[str, bool]] = []

    def fake_decide(decision_type, context, *a, **kw):
        # `decide` is a SYNC function in production -- decide_ladder calls it
        # via asyncio.to_thread. The mock must match that shape.
        base_model = decision_type.split("::", 1)[1]
        has_hint = "hint" in context
        calls.append((base_model, has_hint))
        if base_model == "model-a" and not has_hint:
            return _impl("OLD = 1\n")  # no-op
        if base_model == "model-a" and has_hint:
            return _impl("NEW = 2\n")  # fixed after hint
        raise AssertionError(f"model B should never be called: {base_model}")

    monkeypatch.setattr(llm_mod, "decide", fake_decide)

    existing = {"apps/svc/app/x.py": "OLD = 1\n"}
    validate = make_impl_validator(["apps/svc/app/x.py"], existing)

    instance, model = asyncio.run(
        decide_ladder(
            "slice_code_implementation",
            {"existing_files": existing},
            models=["model-a", "model-b"],
            validate=validate,
        )
    )
    assert model == "model-a"
    assert instance.files[0].content == "NEW = 2\n"
    assert calls == [("model-a", False), ("model-a", True)]


def test_persistent_noop_advances_to_next_rung(monkeypatch):
    """Model A no-ops twice in a row (initial + 1 retry) -> advance to model B,
    which succeeds. Ladder is NOT exhausted."""
    calls: list[str] = []

    def fake_decide(decision_type, context, *a, **kw):
        base_model = decision_type.split("::", 1)[1]
        calls.append(base_model)
        if base_model == "model-a":
            return _impl("OLD = 1\n")  # always a no-op, even after hint
        return _impl("NEW = 2\n")  # model-b gets it right

    monkeypatch.setattr(llm_mod, "decide", fake_decide)

    existing = {"apps/svc/app/x.py": "OLD = 1\n"}
    validate = make_impl_validator(["apps/svc/app/x.py"], existing)

    instance, model = asyncio.run(
        decide_ladder(
            "slice_code_implementation",
            {"existing_files": existing},
            models=["model-a", "model-b"],
            validate=validate,
        )
    )
    assert model == "model-b"
    assert calls == ["model-a", "model-a", "model-b"]  # 2 attempts on A, then B


def test_all_models_persistently_noop_raises_ladder_exhausted(monkeypatch):
    def fake_decide(decision_type, context, *a, **kw):
        return _impl("OLD = 1\n")  # every model, every attempt, no-ops

    monkeypatch.setattr(llm_mod, "decide", fake_decide)

    existing = {"apps/svc/app/x.py": "OLD = 1\n"}
    validate = make_impl_validator(["apps/svc/app/x.py"], existing)

    with pytest.raises(LadderExhausted):
        asyncio.run(
            decide_ladder(
                "slice_code_implementation",
                {"existing_files": existing},
                models=["model-a", "model-b"],
                validate=validate,
            )
        )
