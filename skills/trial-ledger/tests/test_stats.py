import math
import time

import numpy as np
import pandas as pd
import pytest

from trial_ledger.cscv import cscv
from trial_ledger.stats import dsr, expected_max_sharpe, min_track_record, moments, psr

ANNUAL = 250
SR = 2.5 / math.sqrt(ANNUAL)
VAR = 0.5 / ANNUAL


@pytest.mark.parametrize("trials, skew, kurt, benchmark, expected", [
    (100, -3, 10, 0.1132, 0.9004),
    (46, -3, 10, 0.1004, 0.9505),
    (88, 0, 3, 0.1111, 0.9505),
])
def test_published_reference_values(trials, skew, kurt, benchmark, expected):
    level = expected_max_sharpe(VAR, trials)
    assert level == pytest.approx(benchmark, abs=5e-5)
    assert psr(SR, level, 1250, skew, kurt) == pytest.approx(expected, abs=5e-5)
    assert dsr(SR, VAR, trials, 1250, skew, kurt) == pytest.approx(expected, abs=5e-5)


def test_expected_max_matches_simulation():
    draws = np.random.default_rng(0).normal(0, 1, (20_000, 50)).max(axis=1).mean()
    assert expected_max_sharpe(1.0, 50) == pytest.approx(draws, rel=0.02)


def test_edge_cases():
    assert expected_max_sharpe(0.3, 1) == 0.0
    assert expected_max_sharpe(0.0, 10) == 0.0
    assert psr(0.1, 0.1, 500, 0, 3) == pytest.approx(0.5)
    assert min_track_record(0.05, 0.05, 0, 3) == math.inf
    for call in (lambda: expected_max_sharpe(-1, 5), lambda: expected_max_sharpe(1, 0),
                 lambda: psr(0.1, 0, 1, 0, 3), lambda: psr(1.0, 0, 100, 2, 1), lambda: min_track_record(1, 0, 0, 3, 2)):
        with pytest.raises(ValueError):
            call()


def test_min_track_record_is_the_length_where_psr_reaches_the_level():
    needed = min_track_record(0.08, 0.02, -0.5, 6)
    assert psr(0.08, 0.02, needed, -0.5, 6) == pytest.approx(0.95, abs=1e-9)


def test_moments():
    x = np.random.default_rng(1).exponential(1, 200_000)
    m = moments(x)
    assert m.n == 200_000
    assert m.sharpe == pytest.approx(1, abs=0.02)
    assert m.skew == pytest.approx(2, abs=0.1)
    assert m.kurtosis == pytest.approx(9, abs=0.8)
    assert moments(np.zeros(5)).sharpe == 0
    with pytest.raises(ValueError, match="constant"):
        moments(np.full(5, 0.1))
    with pytest.raises(ValueError, match="at least 2"):
        moments([0.1])


def _brute_force(matrix, blocks):
    from itertools import combinations

    size = len(matrix) // blocks
    parts = [matrix[i * size:(i + 1) * size] for i in range(blocks)]
    below, loss, splits = 0, 0, 0
    for chosen in combinations(range(blocks), blocks // 2):
        inside = np.vstack([parts[i] for i in chosen])
        outside = np.vstack([parts[i] for i in range(blocks) if i not in chosen])
        best = (inside.mean(0) / inside.std(0, ddof=1)).argmax()
        out = outside.mean(0) / outside.std(0, ddof=1)
        rank = (out <= out[best]).sum()
        below += math.log(rank / (matrix.shape[1] + 1 - rank)) <= 0
        loss += out[best] < 0
        splits += 1
    return below / splits, loss / splits


def test_cscv_matches_a_direct_computation():
    matrix = np.random.default_rng(5).normal(0.02, 1, (240, 6))
    result = cscv(matrix, blocks=8)
    assert (result.pbo, result.oos_loss) == pytest.approx(_brute_force(matrix, 8))
    assert (result.splits, result.blocks, result.rows) == (70, 8, 240)


def test_cscv_noise_and_edge():
    rng = np.random.default_rng(2)
    noise = rng.normal(0, 1, (1000, 40))
    assert cscv(noise).oos_loss > 0.25
    edge = noise.copy()
    edge[:, 7] += 0.15
    result = cscv(edge)
    assert result.pbo < 0.05 and result.oos_loss < 0.05


def test_cscv_aligns_dates_and_lowers_blocks(make_returns):
    frame = pd.concat({"a": make_returns(1, 100), "b": make_returns(2, 80)}, axis=1)
    result = cscv(frame)
    assert result.rows == 80 and result.blocks == 8
    assert "8 blocks instead of 16" in result.note


def test_cscv_errors_and_flat_columns():
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="2 trials"):
        cscv(rng.normal(size=(100, 1)))
    with pytest.raises(ValueError, match="too short"):
        cscv(rng.normal(size=(20, 3)))
    with pytest.raises(ValueError, match="even"):
        cscv(rng.normal(size=(400, 3)), blocks=7)
    flat = np.column_stack([np.zeros(200), rng.normal(-1, 1, 200)])
    assert cscv(flat).oos_loss == 0


def test_cscv_is_fast_enough():
    matrix = np.random.default_rng(0).normal(size=(2500, 200))
    start = time.perf_counter()
    cscv(matrix)
    assert time.perf_counter() - start < 20
