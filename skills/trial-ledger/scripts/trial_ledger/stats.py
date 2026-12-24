"""Sharpe-ratio statistics. Every Sharpe ratio in this module is per period, never annualised.

Sources are listed in references/method.md.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()


@dataclass(frozen=True)
class Moments:
    """Length, per-period Sharpe ratio, skewness and non-excess kurtosis of a return series."""

    n: int
    sharpe: float
    skew: float
    kurtosis: float


def moments(returns) -> Moments:
    """Summarise a return series. A series of zeros (never traded) has a Sharpe ratio of 0."""
    values = np.asarray(returns, dtype=float)
    if values.size < 2:
        raise ValueError("a return series needs at least 2 observations")
    if not values.any():
        return Moments(int(values.size), 0.0, 0.0, 3.0)
    mean = values.mean()
    centred = values - mean
    variance = float(np.mean(centred**2))
    if variance <= 1e-20 * max(mean * mean, 1e-300):
        raise ValueError("returns are constant, so the Sharpe ratio is undefined")
    return Moments(
        n=int(values.size),
        sharpe=float(mean / values.std(ddof=1)),
        skew=float(np.mean(centred**3) / variance**1.5),
        kurtosis=float(np.mean(centred**4) / variance**2),
    )


def _spread(sr: float, skew: float, kurt: float) -> float:
    """Variance factor of the Sharpe-ratio estimate for non-normal returns."""
    value = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if value <= 0:
        raise ValueError(f"no valid variance for sharpe={sr}, skew={skew}, kurtosis={kurt}")
    return value


def psr(sr: float, benchmark: float, n: float, skew: float, kurt: float) -> float:
    """Probabilistic Sharpe ratio: probability that the true Sharpe ratio exceeds `benchmark`."""
    if n <= 1:
        raise ValueError("psr needs more than 1 observation")
    return _NORMAL.cdf((sr - benchmark) * math.sqrt(n - 1) / math.sqrt(_spread(sr, skew, kurt)))


def expected_max_sharpe(var: float, trials: int) -> float:
    """Best Sharpe ratio to expect from `trials` skill-less strategies whose Sharpe ratios have variance `var`."""
    if var < 0:
        raise ValueError("variance cannot be negative")
    if trials < 1:
        raise ValueError("the number of trials must be at least 1")
    if trials == 1:
        return 0.0
    first = _NORMAL.inv_cdf(1 - 1 / trials)
    second = _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
    return math.sqrt(var) * ((1 - EULER_GAMMA) * first + EULER_GAMMA * second)


def dsr(sr: float, var: float, trials: int, n: float, skew: float, kurt: float) -> float:
    """Deflated Sharpe ratio: `psr` measured against the best result expected from luck."""
    return psr(sr, expected_max_sharpe(var, trials), n, skew, kurt)


def min_track_record(sr: float, benchmark: float, skew: float, kurt: float, alpha: float = 0.05) -> float:
    """Observations needed before `psr` reaches 1 - alpha, if every other number stayed the same."""
    if not 0 < alpha < 1:
        raise ValueError("alpha must be between 0 and 1")
    if sr <= benchmark:
        return math.inf
    return 1 + _spread(sr, skew, kurt) * (_NORMAL.inv_cdf(1 - alpha) / (sr - benchmark)) ** 2
