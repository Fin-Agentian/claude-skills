"""Shared fixtures. Every number here is synthetic; no real security is used."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))


@pytest.fixture
def skill_dir():
    return SKILL


@pytest.fixture
def make_returns():
    def build(seed=0, n=600, mean=0.0, vol=0.01, start="2020-01-01", exact=False):
        """Normal returns; with `exact` the sample mean and deviation equal `mean` and `vol`."""
        noise = np.random.default_rng(seed).normal(0, 1, n)
        noise = (noise - noise.mean()) / noise.std(ddof=1) if exact else noise
        return pd.Series(mean + vol * noise, index=pd.bdate_range(start, periods=n), name="ret")

    return build


@pytest.fixture
def make_bars():
    def build(seed=0, n=300, start="2020-01-01"):
        rng = np.random.default_rng(seed)
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        opens = close * (1 + rng.normal(0, 0.003, n))
        high = np.maximum(opens, close) * 1.004
        low = np.minimum(opens, close) * 0.996
        return pd.DataFrame(
            {"open": opens, "high": high, "low": low, "close": close, "volume": rng.integers(1_000, 9_000, n)},
            index=pd.bdate_range(start, periods=n, name="time"),
        )

    return build


@pytest.fixture
def open_study(tmp_path):
    from trial_ledger import Study

    def build(**changes):
        settings = {"hypothesis": "A synthetic effect exists", "periods_per_year": 252, **changes}
        return Study.open(tmp_path / "ledger.jsonl", "demo", **settings)

    return build
