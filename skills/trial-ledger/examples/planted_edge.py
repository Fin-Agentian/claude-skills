"""Synthetic prices with a real, planted effect: yesterday's `signal` moves today's return. The gate must pass it.

Usage: python planted_edge.py [output folder]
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

HOLDOUT = "2024-01-01"
LAGS = (1, 2, 3, 5, 10, 20)


def make_data() -> pd.DataFrame:
    days = pd.bdate_range("2018-01-01", "2025-12-31")
    rng = np.random.default_rng(11)
    signal = pd.Series(rng.normal(0, 1, len(days)), index=days)
    returns = 0.0025 * signal.shift(1).fillna(0) + rng.normal(0, 0.01, len(days))
    return pd.DataFrame({"signal": signal, "ret": returns})


def strategy(data: pd.DataFrame, lag: int) -> pd.DataFrame:
    position = np.sign(data["signal"].shift(lag)).fillna(0)
    return pd.DataFrame({"ret": position * data["ret"], "turnover": position.diff().abs().fillna(0)})


def main() -> int:
    folder = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="trial-ledger-")
    path = Path(folder) / "planted_edge" / "ledger.jsonl"
    data = make_data()
    study = Study.open(path, "planted", hypothesis="The signal predicts the next day's return", periods_per_year=252,
                       mechanism="The effect was put into the synthetic data", planned_trials=len(LAGS),
                       holdout_start=HOLDOUT)

    @study.trial
    def backtest(lag: int) -> pd.DataFrame:
        return strategy(data[data.index < HOLDOUT], lag)

    for lag in LAGS:
        backtest(lag)
    study.holdout(lambda lag: strategy(data, lag), lag=1)  # the frozen choice, once, last
    result = run_gate(path, "planted", cost_bps=1)
    print(render_markdown(result))
    return 1 if result.verdict == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
