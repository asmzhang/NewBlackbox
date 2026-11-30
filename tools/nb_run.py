#!/usr/bin/env python3
"""Live driver for the NewBlackbox engine.

`tools/nb.py` is deliberately read-only: its `bind`/`call`/`scope`/`campaign`
commands summarize evidence that already exists on disk. That is a good
property for an evidence surface, but it means `nb.py` alone cannot run an
analysis. This module is the other half: it attaches to a running target, runs
one declarative `AnalysisSpec` through the E6 kernel, and returns the report.

It lives in its own file for two reasons:

1. `nb.py` stays free of device transport, so the read-only guarantee is
   mechanical rather than a promise (`check_nb_stable_surface.py` asserts it).
2. The live path is the only place that starts or attaches to a target, so an
   audit only has to read one file to see every device-touching call.

Boundary: no hooks, no native code, no new transport. Everything here delegates
to `engine_session.TargetSession` and `e6_analysis_session.E6AnalysisSession`,
both of which are already covered by the E1-E6 acceptance ladder. No sample/SO/
APK/report-body/memory-dump bytes are produced or exported.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any


RUN_VERSION = "nb-run-1.0"

# A spec written by hand cannot know a module's runtime instance_id: it changes
# every process start and depends on which copy of the library got loaded. So a
# spec may say "auto" and let the driver bind it from the live module list.
AUTO_INSTANCE = (None, "", "auto")


class RunError(RuntimeError):
    """A run failed before or during the live analysis."""


def load_spec(spec_path: str | Path) -> dict[str, Any]:
    path = Path(spec_path)
    if not path.is_file():
        raise RunError(f"spec not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise RunError(f"spec is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise RunError("spec must be a JSON object")
    return data


def resolve_target(serial: str, pid: int | None) -> tuple[int, str]:
    """Return (pid, runtime). Without an explicit pid, start the fixture.

    Starting the fixture force-stops the host app, so it is only done when the
    caller did not name a pid. Attaching to an existing pid never disturbs it.
    """
    if pid is not None:
        return int(pid), "existing"
    from fixture_control import start_fixture

    started = start_fixture(serial)
    if isinstance(started, (tuple, list)):
        return int(started[0]), str(started[1]) if len(started) > 1 else "fixture"
    return int(started), "fixture"


def _module_field(target: dict[str, Any]) -> Any:
    """`native` targets name a module, `native_scope` targets say `module`."""
    if target.get("kind") == "native":
        return target.get("module_name")
    return target.get("module")


def resolve_auto_instances(spec: dict[str, Any], session: Any) -> list[str]:
    """Bind `instance_id: "auto"` targets to a live module instance.

    Picks the instance whose path contains the target's `path_fragment`, else
    the first loaded instance. Mutates `spec` in place (the caller passes a
    copy) and returns one "target->instance" note per binding so the report can
    show exactly which instance the run used.
    """
    notes: list[str] = []
    for target in spec.get("targets", []):
        if not isinstance(target, dict) or target.get("kind") not in {"native", "native_scope"}:
            continue
        if target.get("instance_id") not in AUTO_INSTANCE:
            continue
        module_name = _module_field(target)
        if not module_name:
            raise RunError(
                f"target {target.get('id')!r} asks for instance_id=auto but names no module"
            )
        instances = session.modules(str(module_name), limit=64).get("instances", [])
        fragment = target.get("path_fragment")
        chosen = None
        if fragment:
            chosen = next(
                (item for item in instances if str(fragment) in str(item.get("path", ""))),
                None,
            )
        if chosen is None and instances:
            chosen = instances[0]
        if chosen is None:
            raise RunError(
                f"target {target.get('id')!r}: no loaded instance of {module_name}"
            )
        target["instance_id"] = chosen["instance_id"]
        notes.append(f"{target.get('id')}->{chosen['instance_id']}")
    return notes


def run_spec(
    spec_path: str | Path,
    serial: str,
    pid: int | None = None,
    namespace: str = "nb-run",
) -> dict[str, Any]:
    """Run one AnalysisSpec against a live target and return the E6 report."""
    spec = copy.deepcopy(load_spec(spec_path))

    # Validate before touching the device: a malformed spec must not cost a
    # fixture restart, and the error must name the offending field.
    from e6_analysis_session import E6AnalysisSession, validate_analysis_spec

    validate_analysis_spec(spec)

    resolved_pid, runtime = resolve_target(serial, pid)

    from engine_session import TargetSession
    from evidence_ledger import EvidenceLedger

    with TargetSession(serial, resolved_pid) as session:
        bound = resolve_auto_instances(spec, session)
        kernel = E6AnalysisSession(session, EvidenceLedger(namespace))
        report = kernel.run_analysis(spec)

    report["driver"] = {
        "run_version": RUN_VERSION,
        "serial": serial,
        "pid": resolved_pid,
        "target_runtime": runtime,
        "live": True,
        "spec_name": Path(spec_path).name,
        "auto_instances": bound,
    }
    return report
