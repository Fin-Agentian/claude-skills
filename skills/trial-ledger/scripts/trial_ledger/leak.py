"""Look-ahead test: a signal must not change when the future is removed or replaced."""
from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

MIN_BARS = 20
FIRST_CUT_SHARE = 0.1
SEED = 20260101
LIMIT_NOTE = "Data the function loads by itself (files, web) is not cut, so leaks through it are not seen."


class LeakTestError(ValueError):
    """The function or the data cannot be tested."""


@dataclass(frozen=True)
class LeakFinding:
    test: str
    first_bar: object
    count: int


@dataclass(frozen=True)
class LeakReport:
    findings: tuple[LeakFinding, ...]
    cuts_run: int
    cuts_skipped: int

    @property
    def leaked(self) -> bool:
        return bool(self.findings)


def load_function(spec: str) -> Callable:
    """Load `path/to/file.py:function`. This runs the file."""
    file, colon, name = spec.rpartition(":")
    if not colon or not file.endswith(".py") or not name:
        raise LeakTestError(f"write the function as path/to/file.py:function, got {spec!r}")
    path = Path(file).resolve()
    if not path.is_file():
        raise LeakTestError(f"file not found: {path}")
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    module_spec = importlib.util.spec_from_file_location(f"_leak_{path.stem}", path)
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[module_spec.name] = module
    module_spec.loader.exec_module(module)
    function = getattr(module, name, None)
    if not callable(function):
        raise LeakTestError(f"{path.name} has no function {name!r}")
    return function


def _signal(func: Callable, bars: pd.DataFrame) -> pd.Series:
    result = func(bars.copy())
    if not isinstance(result, pd.Series):
        raise LeakTestError(f"the function must return a pandas Series, got {type(result).__name__}")
    if not result.index.equals(bars.index):
        raise LeakTestError("the signal must have the same index as the bars (keep the empty rows)")
    return result


def _differs(left: pd.Series, right: pd.Series) -> np.ndarray:
    """True where two signals disagree; missing values equal each other, rounding noise is ignored."""
    a, b = left.reset_index(drop=True), right.reset_index(drop=True)
    both_missing = (a.isna() & b.isna()).to_numpy()
    if pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b):
        x, y = a.to_numpy(dtype=float, na_value=np.nan), b.to_numpy(dtype=float, na_value=np.nan)
        same = np.isclose(x, y, rtol=1e-9, atol=1e-12)
    else:
        same = (a.astype(object) == b.astype(object)).fillna(False).to_numpy(dtype=bool)
    return ~(same | both_missing)


def _scramble(bars: pd.DataFrame, cut: int, rng: np.random.Generator) -> pd.DataFrame:
    """Replace every bar from `cut` on by a random bar of the sample, rescaled by a random factor."""
    rows = len(bars) - cut
    picked = bars.iloc[rng.integers(0, len(bars), rows)]
    factor = rng.uniform(0.5, 1.5, rows)
    columns = {}
    for name in bars.columns:
        future = picked[name]
        if pd.api.types.is_numeric_dtype(future) and not pd.api.types.is_bool_dtype(future):
            scaled = future.to_numpy(dtype=float, na_value=np.nan) * factor
            future = pd.Series(np.rint(scaled) if pd.api.types.is_integer_dtype(future) else scaled)
        past = bars[name].iloc[:cut]
        joined = pd.concat([past.reset_index(drop=True), future.reset_index(drop=True)], ignore_index=True)
        columns[name] = joined.astype(bars[name].dtype).to_numpy()
    return pd.DataFrame(columns, index=bars.index)


def _check_input(func: Callable, bars: pd.DataFrame, cuts: int) -> pd.Series:
    if cuts < 1:
        raise LeakTestError("cuts must be at least 1")
    if len(bars) < MIN_BARS:
        raise LeakTestError(f"the test needs at least {MIN_BARS} bars, got {len(bars)}")
    if not bars.index.is_unique or not bars.columns.is_unique:
        raise LeakTestError("the bars need unique times and column names (one instrument at a time)")
    if not bars.index.is_monotonic_increasing:
        raise LeakTestError("the bars must be sorted by time, oldest first, with no missing times; "
                            "use bars.sort_index()")
    try:
        full, again = _signal(func, bars), _signal(func, bars)
    except LeakTestError:
        raise
    except Exception as error:
        raise LeakTestError(f"the function fails on the full data: {type(error).__name__}: {error}") from error
    if _differs(full, again).any():
        raise LeakTestError("the function gives different signals for the same input, so it cannot be tested")
    if full.isna().all():
        raise LeakTestError("inconclusive: the signal has only missing values, so there is nothing to compare")
    return full


def check_leak(func: Callable, bars: pd.DataFrame, cuts: int = 20) -> LeakReport:
    """Compare the full run with runs in which the bars after each cut are missing or scrambled."""
    full = _check_input(func, bars, cuts)
    n = len(bars)
    first = n - 1 if cuts == 1 else max(2, int(n * FIRST_CUT_SHARE))
    points = np.unique(np.linspace(first, n - 1, cuts).astype(int))
    rng = np.random.default_rng(SEED)
    wrong = {"truncation": np.zeros(n, dtype=bool), "scramble": np.zeros(n, dtype=bool)}
    skipped = 0
    for cut in points:
        past = full.iloc[:cut]
        inputs = {"truncation": bars.iloc[:cut], "scramble": _scramble(bars, cut, rng)}
        try:
            signals = {name: _signal(func, data).iloc[:cut] for name, data in inputs.items()}
        except LeakTestError:
            raise
        except Exception:
            skipped += 1  # reported to the user; typically too few bars for the function's warm-up
            continue
        wrong = {name: mask | np.pad(_differs(past, signals[name]), (0, n - cut)) for name, mask in wrong.items()}
    if skipped == len(points):
        raise LeakTestError("the function failed at every cut, so nothing was tested")
    findings = tuple(LeakFinding(name, bars.index[int(mask.argmax())], int(mask.sum()))
                     for name, mask in wrong.items() if mask.any())
    return LeakReport(findings, len(points) - skipped, skipped)
