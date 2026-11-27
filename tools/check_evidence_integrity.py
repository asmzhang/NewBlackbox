"""Local acceptance for F1 evidence integrity and deterministic replay.

Runs entirely on saved local reports. No device session, no sample/SO/APK/
report-body/dump byte export.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import evidence_integrity as ei  # noqa: E402

ART = ROOT / "artifacts"
PY = sys.executable
EI = TOOLS / "evidence_integrity.py"


def run_ei(*args: str) -> tuple[int, dict[str, Any]]:
    result = subprocess.run(
        [PY, str(EI), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = json.loads(result.stdout)
    except Exception:
        payload = {"stdout": result.stdout, "stderr": result.stderr}
    return result.returncode, payload


def make_checks() -> dict[str, bool]:
    checks: dict[str, bool] = {}

    def check(name: str, condition: bool) -> None:
        checks[name] = bool(condition)

    campaign = ART / "e7-analysis-campaign-acceptance.json"
    check("campaign_report_present", campaign.exists())

    # 1. Canonical digest determinism
    data = json.loads(campaign.read_text(encoding="utf-8"))
    records = ei.ledger_records(data)
    check("digest_deterministic", ei.ledger_digest(records) == ei.ledger_digest(records))
    check("event_digest_deterministic", ei.canonical_event_digest(records[0]) == ei.canonical_event_digest(records[0]))

    # 2. Digest changes when a raw field is tampered
    tampered = json.loads(campaign.read_text(encoding="utf-8"))
    tampered_records = ei.ledger_records(tampered)
    original = json.loads(json.dumps(tampered_records[0]))
    tampered_records[0]["raw"] = {"tampered": True}
    check("digest_detects_tamper", ei.ledger_digest(tampered_records) != ei.ledger_digest(records))
    tampered_records[0] = original

    # 3. digest_command on the real campaign report
    result = ei.digest_command(campaign)
    check("digest_command_passed", result.get("passed") is True)
    check("digest_command_event_count", result.get("event_count") == len(records))
    check("digest_command_algorithm", result.get("algorithm") == "sha256")

    # 4. Digest sidecar roundtrip
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "campaign.json"
        copy.write_text(campaign.read_text(encoding="utf-8"), encoding="utf-8")
        sidecar_result = ei.write_digest_sidecar(copy)
        check("write_sidecar_passed", sidecar_result.get("passed") is True)
        check("write_sidecar_path", Path(sidecar_result.get("sidecar", "")).exists())
        verify = ei.verify_command(copy)
        check("verify_passes_on_untampered", verify.get("verified") is True)
        # Tamper the copy and re-verify
        payload = json.loads(copy.read_text(encoding="utf-8"))
        payload["ledger"]["records"][0]["event_id"] = "tampered:000000"
        copy.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        verify_tampered = ei.verify_command(copy)
        check("verify_detects_tamper", verify_tampered.get("verified") is False)
        # Remove sidecar and re-verify
        Path(sidecar_result["sidecar"]).unlink()
        verify_no_sidecar = ei.verify_command(copy)
        check("verify_without_sidecar_is_none", verify_no_sidecar.get("verified") is None)

    # 5. Index over artifacts
    index = ei.index_command(ART)
    check("index_passed", index.get("passed") is True)
    check("index_ledger_count", index.get("ledger_count", 0) >= 10)
    check("index_entries_have_digest", all("digest" in entry or "error" in entry for entry in index.get("entries", [])))

    # 6. Non-object report is flagged
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "not_object.json"
        bad.write_text("[1, 2, 3]", encoding="utf-8")
        bad_digest = ei.digest_command(bad)
        check("non_object_report_flagged", bad_digest.get("passed") is False and "non_object" in str(bad_digest.get("error")))

    # 7. Malformed JSON is flagged
    with tempfile.TemporaryDirectory() as tmp:
        malformed = Path(tmp) / "malformed.json"
        malformed.write_text("{not json", encoding="utf-8")
        bad_digest = ei.digest_command(malformed)
        check("malformed_report_flagged", bad_digest.get("passed") is False)

    # 8. Replay: same report against itself → deterministic
    replay_self = ei.replay_command(campaign, campaign)
    check("replay_self_passed", replay_self.get("passed") is True)
    check("replay_self_plan_hash_equal", replay_self.get("plan_hash_a") == replay_self.get("plan_hash_b"))
    check("replay_self_digest_equal", replay_self.get("digest_a") == replay_self.get("digest_b"))

    # 9. Replay mismatch detection: tampered plan_hash
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "campaign_copy.json"
        payload = json.loads(campaign.read_text(encoding="utf-8"))
        payload["plan_hash"] = "0" * 64
        copy.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        replay_bad = ei.replay_command(campaign, copy)
        check("replay_detects_plan_hash_mismatch", replay_bad.get("passed") is False)
        check("replay_mismatch_listed", "plan_hash" in replay_bad.get("mismatches", []))

    # 10. CLI subcommands
    code, cli_digest = run_ei("digest", "--report", str(campaign))
    check("cli_digest_exit_zero", code == 0)
    check("cli_digest_has_digest", len(cli_digest.get("digest", "")) == 64)
    code, cli_index = run_ei("index")
    check("cli_index_exit_zero", code == 0)
    check("cli_index_ledger_count", cli_index.get("ledger_count", 0) >= 10)
    code, cli_replay = run_ei("replay", "--report-a", str(campaign), "--report-b", str(campaign))
    check("cli_replay_exit_zero", code == 0)
    check("cli_replay_passed", cli_replay.get("passed") is True)

    # 11. No sample bytes emitted: digest/verify/index/replay responses never echo raw payloads
    def _has_raw_payload(payload: Any) -> bool:
        text = json.dumps(payload, ensure_ascii=False)
        forbidden = ("libengine_fixture", "/data/app", "dex_bytes", "so_bytes")
        return any(token in text for token in forbidden)

    check("no_sample_bytes_in_digest", not _has_raw_payload(result))
    check("no_sample_bytes_in_index", not _has_raw_payload(index))
    check("no_sample_bytes_in_replay", not _has_raw_payload(replay_self))

    # 12. INTEGRITY_VERSION pinned
    check("integrity_version_pinned", ei.INTEGRITY_VERSION == "evidence-integrity-1.0")
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    checks = make_checks()
    result = {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for value in checks.values() if value),
        "integrity_version": ei.INTEGRITY_VERSION,
        "scope": "Metadata-only evidence integrity; no hooks, native code, transport, UI, sample bytes, report bodies, or dump bytes.",
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "passed": result["passed"],
        "checks_total": result["checks_total"],
        "checks_passed": result["checks_passed"],
        "output": str(output),
    }, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
