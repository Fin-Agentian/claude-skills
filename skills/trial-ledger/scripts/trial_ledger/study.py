"""Automatic logging: every call of a decorated backtest becomes a line in the ledger."""
from __future__ import annotations

import functools
import inspect
import os
from collections.abc import Callable
from datetime import date

import numpy as np
import pandas as pd

from .ledger import Ledger, study_records, to_jsonable
from .stats import moments
from .times import local_and_stored

MAX_ERROR_LENGTH = 500
_EMPTY = {"returns_file": None, "returns_sha256": None, "n_obs": 0, "start": None, "end": None, "sharpe": None,
          "skew": None, "kurtosis": None}


class StudyError(ValueError):
    """Wrong settings or a return series that cannot be judged."""


class HoldoutError(StudyError):
    """A trial touched data that is reserved for the final check."""


# ---------------------------------------------------------------- input checks

def _read_dates(index: pd.Index) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    if isinstance(index, pd.PeriodIndex):
        index = index.to_timestamp()
    if pd.api.types.is_numeric_dtype(index):
        raise StudyError("returns must be indexed by dates, not by row numbers")
    try:
        local, stored = local_and_stored(index)
    except (ValueError, TypeError) as error:
        raise StudyError(f"returns must be indexed by dates: {error}") from error
    if stored.hasnans:
        raise StudyError("returns have rows without dates")
    return local, stored


def _by_date(result) -> tuple[pd.DataFrame, pd.DatetimeIndex]:
    """The return columns sorted by date, not validated yet, and the local time of each row."""
    if isinstance(result, pd.Series):
        frame = result.to_frame("ret")
    elif isinstance(result, pd.DataFrame):
        if "ret" not in result.columns:
            raise StudyError("a returns DataFrame needs a 'ret' column")
        frame = result[[c for c in ("ret", "turnover") if c in result.columns]]
    else:
        raise StudyError(f"expected a pandas Series or DataFrame of returns, got {type(result).__name__}; "
                         "use study.trial(returns=...) to pick the returns out of a richer result")
    local, stored = _read_dates(frame.index)
    order = stored.argsort()
    return frame.set_axis(stored, axis=0).iloc[order], local[order]


def _validated(table: pd.DataFrame) -> pd.DataFrame:
    try:
        frame = table.astype(float)
    except (ValueError, TypeError) as error:
        raise StudyError("returns must be numeric") from error
    if frame.index.has_duplicates:
        raise StudyError("returns have duplicate dates")
    bad = int((~np.isfinite(frame.to_numpy())).any(axis=1).sum())
    if bad:
        raise StudyError(f"returns have {bad} missing or infinite rows; fill or drop them in the backtest")
    if "turnover" in frame and (frame["turnover"] < 0).any():
        raise StudyError("turnover cannot be negative")
    return frame.rename_axis("date")


def normalise_returns(result) -> pd.DataFrame:
    """Copy a Series, or a DataFrame with `ret` and optional `turnover`, into a clean date-sorted table."""
    return _validated(_by_date(result)[0])


def _check_settings(settings: dict) -> dict:
    if not isinstance(settings["hypothesis"], str) or not settings["hypothesis"].strip():
        raise StudyError("hypothesis is required: say what should work, and why, before testing it")
    if not settings["periods_per_year"] > 0:
        raise StudyError("periods_per_year must be positive")
    if settings["planned_trials"] is not None and settings["planned_trials"] < 1:
        raise StudyError("planned_trials must be at least 1")
    start = settings["holdout_start"]
    if start is None:
        return settings
    try:
        return {**settings, "holdout_start": date.fromisoformat(str(start)[:10]).isoformat()}
    except ValueError as error:
        raise StudyError(f"holdout_start must be an ISO date such as 2025-01-01, got {start!r}") from error


def _bind(fn: Callable, args: tuple, kwargs: dict) -> dict:
    """Name every argument and fill in defaults, so that f(20) and f(lookback=20) are the same trial."""
    try:
        signature = inspect.signature(fn)
    except (ValueError, TypeError):
        return to_jsonable({"args": args, **kwargs})
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    extra = [p.name for p in signature.parameters.values() if p.kind is p.VAR_KEYWORD]
    named = {k: v for k, v in bound.arguments.items() if k not in extra}
    return to_jsonable({**named, **(bound.arguments[extra[0]] if extra else {})})


def _describe(frame: pd.DataFrame) -> dict:
    try:
        stats = moments(frame["ret"])
    except ValueError as error:
        raise StudyError(str(error)) from error
    first, last = (stamp.isoformat().removesuffix("T00:00:00") for stamp in (frame.index[0], frame.index[-1]))
    return {"n_obs": stats.n, "start": first, "end": last, "sharpe": stats.sharpe, "skew": stats.skew,
            "kurtosis": stats.kurtosis, "error": None}


# ---------------------------------------------------------------- study

class Study:
    """One research question with its settings, trials and holdout, stored in a ledger."""

    def __init__(self, ledger: Ledger, name: str, settings: dict) -> None:
        self.ledger = ledger
        self.name = name
        self.settings = settings

    @classmethod
    def open(cls, path: str | os.PathLike, name: str, *, hypothesis: str, periods_per_year: float,
             mechanism: str | None = None, planned_trials: int | None = None,
             holdout_start: str | date | None = None) -> Study:
        """Start a study, or resume it when it already exists with exactly the same settings."""
        settings = to_jsonable(_check_settings({
            "hypothesis": hypothesis, "mechanism": mechanism, "periods_per_year": periods_per_year,
            "planned_trials": planned_trials, "holdout_start": holdout_start}))

        def already_open(records: list[dict]) -> bool:
            opened = study_records(records, name, "open")
            if not opened:
                return False
            changed = [k for k, v in settings.items() if opened[0]["data"].get(k) != v]
            if changed:
                raise StudyError(f"study {name!r} already exists with different settings: {', '.join(changed)}. "
                                 "Use the original settings or open a study with a new name.")
            return True

        ledger = Ledger(path)
        ledger.append("open", name, settings, skip_if=already_open)
        return cls(ledger, name, settings)

    def trial(self, fn: Callable | None = None, *, returns: Callable | None = None) -> Callable:
        """Decorator that logs every call, including calls that raise. The result is passed through unchanged."""
        if fn is None:
            return functools.partial(self.trial, returns=returns)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return self._run("trial", fn, args, kwargs, returns)

        wrapper.__trial_ledger__ = (fn, returns)
        return wrapper

    def holdout(self, fn: Callable, /, **params):
        """Run the frozen choice on the holdout. Every read is logged and counted, so do this once, last.

        `fn` should return returns that reach past `holdout_start`; earlier rows (warm-up) are ignored. An error
        inside `fn` counts as a read. A result that this tool refuses is logged but does not count.
        """
        if self.settings["holdout_start"] is None:
            raise StudyError("this study was opened without holdout_start, so it has no holdout")
        inner, picker = getattr(fn, "__trial_ledger__", (fn, None))
        return self._run("holdout", inner, (), params, picker)

    def _run(self, kind: str, fn: Callable, args: tuple, kwargs: dict, picker: Callable | None):
        try:
            params = _bind(fn, args, kwargs)
        except TypeError as error:
            if kind == "trial":  # a holdout call with wrong arguments never saw the data, so it is not a read
                self._log_failure(kind, to_jsonable({"args": args, **kwargs}), error)
            raise
        try:
            result = fn(*args, **kwargs)
            picked = picker(result) if picker else result
        except BaseException as error:
            self._log_failure(kind, params, error)
            raise
        try:
            frame = _validated(self._cut(kind, *_by_date(picked)))
            data = _describe(frame)
        except BaseException as error:
            self._log_failure(kind, params, error, refused=isinstance(error, StudyError))
            raise
        self.ledger.append(kind, self.name, {"params": params, **data}, returns=frame)
        return result

    def _log_failure(self, kind: str, params: dict, error: BaseException, refused: bool = False) -> None:
        """`refused` means that this tool could not use the result, which does not use up the holdout."""
        message = f"{type(error).__name__}: {error}"[:MAX_ERROR_LENGTH]
        unread = {"read": False} if refused and kind == "holdout" else {}
        self.ledger.append(kind, self.name, {"params": params, **_EMPTY, "error": message, **unread})

    def _cut(self, kind: str, frame: pd.DataFrame, local: pd.DatetimeIndex) -> pd.DataFrame:
        """Keep the rows this kind of run may use. The holdout starts at midnight in the data's own time zone."""
        start = self.settings["holdout_start"]
        if start is None:
            return frame
        reserved = local >= pd.Timestamp(start)
        if kind == "holdout":
            if not reserved.any():
                raise StudyError(f"the holdout run returned no rows on or after {start}")
            return frame[reserved]
        if reserved.any():
            raise HoldoutError(
                f"this trial reaches {local[-1].date()}, but data from {start} on is reserved for the holdout. "
                f"Cut the input before the backtest, for example: prices = prices[prices.index < '{start}']")
        return frame
