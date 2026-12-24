"""200 random strategies without any skill. The best one looks good, and the gate must fail it.

Usage: python noise_sweep.py [output folder]
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from trial_ledger import Study  # noqa: E402
from trial_ledger.gate import FAIL, run_gate  # noqa: E402
from trial_ledger.report import render_markdown  # noqa: E402

DAYS = pd.bdate_range("2021-01-01", periods=1000)


def main() -> int:
    folder = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="trial-ledger-")
    path = Path(folder) / "noise_sweep" / "ledger.jsonl"
    market = np.random.default_rng(7).normal(0, 0.01, len(DAYS))
    study = Study.open(path, "noise", hypothesis="Random long/short positions have no edge", periods_per_year=252)

    @study.trial
    def backtest(seed: int) -> pd.Series:
        position = np.random.default_rng(seed).choice([-1, 1], len(DAYS))
        return pd.Series(position * market, index=DAYS)

    for seed in range(200):
        backtest(seed)
    result = run_gate(path, "noise")
    print(render_markdown(result))
    return 1 if result.verdict == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
