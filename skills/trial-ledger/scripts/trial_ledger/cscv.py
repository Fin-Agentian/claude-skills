"""Combinatorially symmetric cross-validation (Bailey, Borwein, Lopez de Prado, Zhu)."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

import numpy as np
import pandas as pd

MIN_ROWS_PER_BLOCK = 10
MIN_BLOCKS = 4


@dataclass(frozen=True)
class CscvResult:
    pbo: float
    oos_loss: float
    blocks: int
    rows: int
    splits: int
    note: str = ""


def _choose_blocks(rows: int, requested: int) -> int:
    if requested < MIN_BLOCKS or requested % 2:
        raise ValueError(f"blocks must be an even number of at least {MIN_BLOCKS}")
    affordable = rows // MIN_ROWS_PER_BLOCK
    blocks = min(requested, affordable - affordable % 2)
    if blocks < MIN_BLOCKS:
        raise ValueError(f"{rows} common dates are too short for cross-validation "
                         f"(at least {MIN_BLOCKS * MIN_ROWS_PER_BLOCK} needed)")
    return blocks


def _block_sums(values: np.ndarray, blocks: int) -> tuple[np.ndarray, np.ndarray, int]:
    size = len(values) // blocks
    cube = values[: size * blocks].reshape(blocks, size, values.shape[1])
    return cube.sum(axis=1), (cube**2).sum(axis=1), size


def _sharpe(total: np.ndarray, squares: np.ndarray, count: int) -> np.ndarray:
    """Sharpe ratios from sums; a flat stretch counts as 0."""
    mean = total / count
    mean_square = squares / count
    variance = mean_square - mean**2
    flat = variance <= 1e-12 * mean_square
    spread = np.sqrt(np.where(flat, 1.0, variance) * count / (count - 1))
    return np.where(flat, 0.0, mean / spread)


def cscv(matrix, blocks: int = 16) -> CscvResult:
    """Pick the best trial on every half of the sample and check it on the other half.

    `matrix` holds one column of returns per trial. A DataFrame is aligned on the dates all trials share.
    `pbo` is the share of splits in which the winner ranks in the lower half out of sample; `oos_loss` is the
    share in which the winner has a negative Sharpe ratio out of sample.
    """
    frame = matrix.dropna() if isinstance(matrix, pd.DataFrame) else pd.DataFrame(matrix)
    values = frame.to_numpy(dtype=float)
    if values.shape[1] < 2:
        raise ValueError("cross-validation needs at least 2 trials")
    used = _choose_blocks(len(values), blocks)
    sums, squares, size = _block_sums(values, used)

    picks = np.array(list(combinations(range(used), used // 2)))
    inside = np.zeros((len(picks), used))
    np.put_along_axis(inside, picks, 1.0, axis=1)
    count = size * used // 2

    def pooled(chosen: np.ndarray) -> np.ndarray:
        # einsum instead of @: some macOS builds of numpy print false overflow warnings for @
        return _sharpe(np.einsum("sb,bt->st", chosen, sums), np.einsum("sb,bt->st", chosen, squares), count)

    in_sample, out_sample = pooled(inside), pooled(1 - inside)

    winner = in_sample.argmax(axis=1)
    result = out_sample[np.arange(len(picks)), winner][:, None]
    rank = (out_sample < result).sum(axis=1) + ((out_sample == result).sum(axis=1) + 1) / 2
    lower_half = rank / (values.shape[1] + 1) <= 0.5
    note = "" if used == blocks else f"short sample: {used} blocks instead of {blocks}"
    return CscvResult(float(lower_half.mean()), float((result < 0).mean()), used, len(values), len(picks), note)
