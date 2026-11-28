"""Shared validation primitives for the e-kernel family (audit simplification ③).

Ten kernels kept byte-identical copies of `_bounded_string`, and four kept
copies of the raw capability-gate decision. This module is the single
implementation; kernels keep their module-level names as thin aliases so every
import site, error message, and ledger event shape stays unchanged
(no behavior removal — see docs/ARCHITECTURE.md §Known pitfalls).
"""
from __future__ import annotations

from typing import Any

from evidence_ledger import OFFSET_SPEC


def bounded_string(
    value: Any,
    name: str,
    maximum: int = 256,
    error: type[Exception] = ValueError,
) -> str:
    """Validate a required, non-empty, length-bounded string (shared skeleton).

    `error` lets each kernel keep its own spec-error contract (E6SpecError,
    E11SpecError, …) without re-implementing the bounds logic — historically
    seven kernels raised their own class from a byte-identical copy.
    """
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise error(f"{name} must be a bounded non-empty string")
    return value


def bounded_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    """Validate an integer within [minimum, maximum] (shared skeleton)."""
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
    return value


def capability_decision(
    session: Any,
    *,
    min_runtime_revision: int = 3,
    expected_offset_spec: str = OFFSET_SPEC,
) -> dict[str, Any]:
    """Raw decision shared by the style-A capability gates (e1/e4/e9/e10/e11).

    Each kernel keeps its own ledger append (event_type/source per stage) and
    raises its own exception class; only the decision itself is centralized so
    the OFFSET_SPEC comparison cannot drift out of evidence_ledger.
    """
    runtime_revision = int(getattr(session, "runtime_revision", 0) or 0)
    supported = (
        runtime_revision >= min_runtime_revision
        and OFFSET_SPEC == expected_offset_spec
    )
    return {
        "supported": supported,
        "runtime_revision": runtime_revision,
        "offset_spec": OFFSET_SPEC,
    }


__all__ = ["bounded_string", "bounded_int", "capability_decision"]
