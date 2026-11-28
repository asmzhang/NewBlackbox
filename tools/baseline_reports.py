"""Baseline report snapshots for fresh clones.

artifacts/ is intentionally not committed (evidence layer, 1.4GB of one-off
device observations). Two raw reports, however, are acceptance INPUTS for
several cross-report joins (check_e0_ledger.py, check_p2_core_b.py,
check_e1_call_kernel.py, evidence_query.py), so their exact bytes are
snapshotted in tools/regression/baseline/ and bootstrapped into artifacts/
on first use. A bootstrapped copy is byte-identical to the committed
baseline, so evidence-integrity digests (F1) still apply.
"""
from pathlib import Path
import shutil

BASELINE_DIR = Path(__file__).resolve().parent / 'regression' / 'baseline'
BASELINE_REPORTS = ('p2-a2-early-start.json', 'p2-core-b-registernatives.json')


def bootstrap(artifacts_dir=None):
    """Copy missing baseline snapshots into artifacts/.

    Returns dict name -> 'copied' | 'present' | 'missing_baseline'.
    Never overwrites an existing artifacts/ file.
    """
    if artifacts_dir is None:
        artifacts_dir = Path(__file__).resolve().parent / 'artifacts'
    artifacts_dir = Path(artifacts_dir)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    result = {}
    for name in BASELINE_REPORTS:
        target = artifacts_dir / name
        if target.exists():
            result[name] = 'present'
            continue
        source = BASELINE_DIR / name
        if not source.exists():
            result[name] = 'missing_baseline'
            continue
        shutil.copyfile(source, target)
        result[name] = 'copied'
    return result


if __name__ == '__main__':
    import json
    import sys
    target_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    print(json.dumps(bootstrap(target_dir), indent=1))
