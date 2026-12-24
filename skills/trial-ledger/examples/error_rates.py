"""Measure how often the checks pass noise and real edges. Every rate in references/method.md comes from this script.

Usage: python error_rates.py [--quick | --studies N]

Seeds are fixed, so the same number of studies and the same numpy version print the same rates.
"""
import argparse
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from trial_ledger.cscv import cscv  # noqa: E402
from trial_ledger.gate import PASS, Thresholds, check_deflated_sharpe  # noqa: E402
from trial_ledger.stats import moments  # noqa: E402

FULL, QUICK = 10_000, 500
TRIALS, NOISE_DAYS, DAYS_PER_YEAR, VOL = 20, 750, 252, 0.01
CORRELATIONS = (0.0, 0.5, 0.8, 0.9, 0.99)
EDGES = ((1.5, 3), (1.5, 5), (1.0, 10), (1.5, 10), (2.0, 10))  # yearly Sharpe ratio, years of daily data
NOISE_SEED, EDGE_SEED, LOSS_SEED = 101, 202, 303
LIMITS = Thresholds()


def deflated_pass(returns: np.ndarray) -> tuple[int, bool]:
    """The best trial and whether it passes `deflated_sharpe`."""
    sharpes = returns.mean(axis=0) / returns.std(axis=0, ddof=1)
    best = int(sharpes.argmax())
    check = check_deflated_sharpe(moments(returns[:, best]), sharpes.tolist(), LIMITS)
    return best, check.status == PASS


def noise_rate(correlation: float, studies: int) -> float:
    rng = np.random.default_rng([NOISE_SEED, round(100 * correlation)])
    passes = 0
    for _ in range(studies):
        common = rng.normal(0, VOL, (NOISE_DAYS, 1))
        own = rng.normal(0, VOL, (NOISE_DAYS, TRIALS))
        passes += deflated_pass(math.sqrt(correlation) * common + math.sqrt(1 - correlation) * own)[1]
    return passes / studies


def edge_rate(yearly: float, years: int, studies: int) -> float:
    """Share of studies in which the trial with the edge is the best one and passes."""
    rng = np.random.default_rng([EDGE_SEED, round(100 * yearly), years])
    drift = np.zeros(TRIALS)
    drift[0] = yearly / math.sqrt(DAYS_PER_YEAR) * VOL
    passes = 0
    for _ in range(studies):
        passes += deflated_pass(rng.normal(drift, VOL, (DAYS_PER_YEAR * years, TRIALS))) == (0, True)
    return passes / studies


def loss_rate(trials: int, studies: int) -> float:
    """Share of noise studies that stay within the limit of `out_of_sample_loss`."""
    rng = np.random.default_rng([LOSS_SEED, trials])
    passes = sum(cscv(rng.normal(0, VOL, (NOISE_DAYS, trials))).oos_loss <= LIMITS.max_oos_loss
                 for _ in range(studies))
    return passes / studies


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the error rates quoted in references/method.md.")
    size = parser.add_mutually_exclusive_group()
    size.add_argument("--quick", action="store_true", help=f"{QUICK} studies per row instead of {FULL:,}")
    size.add_argument("--studies", type=int, default=FULL, help="studies per row")
    args = parser.parse_args()
    studies = QUICK if args.quick else args.studies
    if studies < 1:
        parser.error("--studies must be at least 1")
    margin = 1.96 * math.sqrt(0.25 / studies)
    print(f"{studies:,} studies per row; sampling error at most {100 * margin:.1f} points (95% level)")
    print(f"\ndeflated_sharpe, noise that passes: {TRIALS} trials x {NOISE_DAYS} days")
    for correlation in CORRELATIONS:
        print(f"  correlation {correlation:<4g}  {noise_rate(correlation, studies):6.1%}", flush=True)
    print(f"\ndeflated_sharpe, real edges that pass: 1 trial with an edge, {TRIALS - 1} without")
    for yearly, years in EDGES:
        rate = edge_rate(yearly, years, studies)
        print(f"  yearly Sharpe ratio {yearly:.1f}, {years:>2} years  {rate:6.1%}", flush=True)
    print(f"\nout_of_sample_loss, noise that passes: {NOISE_DAYS} days")
    for trials in (TRIALS, 2):
        print(f"  {trials:>2} trials  {loss_rate(trials, studies):6.1%}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
