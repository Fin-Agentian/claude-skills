"""Judge one chosen backtest against everything the ledger knows about how it was found."""
from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

import numpy as np
import pandas as pd

from .cscv import cscv
from .ledger import (
    Ledger,
    canonical_json,
    distinct_trials,
    holdout_reads,
    readable_records,
    study_records,
    verify,
)
from .stats import Moments, expected_max_sharpe, min_track_record, moments, psr

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
VERDICT_WARN = "PASS WITH WARNINGS"
CHECK_NAMES = ("ledger", "deflated_sharpe", "out_of_sample_loss", "overfit_rank", "cost_stress", "few_days",
               "holdout", "planned_trials")
MIN_RELIABLE_OBS = 30
MIN_DATE_OVERLAP = 0.8


class GateError(ValueError):
    """The gate was called in a way that cannot produce a verdict."""


@dataclass(frozen=True)
class Thresholds:
    """Conventions, not laws of nature. Every change is printed in the report."""

    min_dsr: float = 0.95
    max_oos_loss: float = 0.25
    max_pbo: float = 0.50
    max_cost_loss: float = 0.50
    trim_share: float = 0.01
    min_holdout_ratio: float = 0.50

    def __post_init__(self) -> None:
        for item in fields(self):
            if not 0 < getattr(self, item.name) < 1:
                raise GateError(f"{item.name} must be between 0 and 1")

    def changed(self) -> dict[str, tuple[float, float]]:
        """Thresholds that differ from the defaults: name -> (value used, default)."""
        return {f.name: (getattr(self, f.name), f.default) for f in fields(self) if getattr(self, f.name) != f.default}


@dataclass(frozen=True)
class Check:
    name: str
    value: float | int | None
    threshold: float | int | None
    status: str
    message: str


@dataclass(frozen=True)
class GateResult:
    study: str
    trial_seq: int | None
    params: dict | None
    n_distinct: int
    n_failed: int
    verdict: str
    checks: tuple[Check, ...]
    thresholds: Thresholds
    periods_per_year: float | None = None
    sharpe: float | None = None
    cost_bps: float | None = None
    notes: tuple[str, ...] = ()
    head: str | None = None

    @property
    def summary(self) -> str:
        return f"This result was picked from {self.n_distinct} distinct backtests ({self.n_failed} failed runs)."


# ---------------------------------------------------------------- single checks

def check_deflated_sharpe(chosen: Moments, sharpes: Sequence[float], limits: Thresholds,
                          series: Sequence[str] | None = None) -> Check:
    """`sharpes` are the per-period Sharpe ratios of all distinct trials, the chosen one included.

    `series` names the returns behind each of them (`returns_sha256`); without it, equal Sharpe ratios are taken for
    the same series. Copies and series that never trade count as attempts but are left out of the variance.
    """
    names = list(sharpes) if series is None else list(series)
    by_series = dict(zip(names, sharpes, strict=True))
    copies = len(names) - len(by_series)
    usable = [sharpe for sharpe in by_series.values() if sharpe != 0]
    if len(sharpes) > 1 and len(usable) < 2:
        return Check("deflated_sharpe", None, limits.min_dsr, FAIL,
                     f"Only {len(usable)} of {len(sharpes)} attempts gave a series of its own that trades, so luck "
                     "cannot be measured. This counts as a failure to be on the safe side.")
    variance = float(np.var(usable, ddof=1)) if len(usable) > 1 else 0.0
    luck = expected_max_sharpe(variance, len(sharpes))
    value = psr(chosen.sharpe, luck, chosen.n, chosen.skew, chosen.kurtosis)

    def result(status: str, message: str) -> Check:
        return Check("deflated_sharpe", value, limits.min_dsr, status, message)

    if value < limits.min_dsr:
        needed = min_track_record(chosen.sharpe, luck, chosen.skew, chosen.kurtosis, 1 - limits.min_dsr)
        if math.isinf(needed):
            return result(FAIL, f"The Sharpe ratio is no better than the best of {len(sharpes)} attempts would be by "
                                "luck, so more observations would not help.")
        extra = math.ceil(needed - chosen.n)
        return result(FAIL, f"Luck over {len(sharpes)} attempts cannot be ruled out; about {extra:,} more "
                            "observations at the same Sharpe ratio would be needed.")
    if chosen.n < MIN_RELIABLE_OBS:
        return result(WARN, f"Only {chosen.n} observations: too few for this statistic to be reliable.")
    message = f"The result beats the best that luck would be expected to give over {len(sharpes)} attempts"
    if copies:
        return result(WARN, f"{message}, but {copies} of them returned the same series as another one. Check that "
                            "every parameter has an effect.")
    return result(PASS, f"{message}.")


def _comparable(chosen: int, returns: dict[int, pd.DataFrame]) -> pd.DataFrame:
    """Trials that cover most of the chosen trial's dates, one column each, on their common dates."""
    dates = returns[chosen].index
    kept = {seq: f["ret"] for seq, f in returns.items() if dates.isin(f.index).mean() >= MIN_DATE_OVERLAP}
    return pd.concat(kept, axis=1, join="inner")


def check_cross_validation(chosen: int, returns: dict[int, pd.DataFrame], limits: Thresholds) -> tuple[Check, Check]:
    matrix = _comparable(chosen, returns)
    try:
        result = cscv(matrix)
    except ValueError as error:
        reason = f"Not run: {error}."
        return (Check("out_of_sample_loss", None, limits.max_oos_loss, SKIP, reason),
                Check("overfit_rank", None, limits.max_pbo, SKIP, reason))
    left_out = len(returns) - matrix.shape[1]
    extras = [result.note, f"{left_out} trial(s) on other dates left out" if left_out else ""]
    suffix = "".join(f" ({text})" for text in extras if text)
    loss = Check("out_of_sample_loss", result.oos_loss, limits.max_oos_loss,
                 FAIL if result.oos_loss > limits.max_oos_loss else PASS,
                 f"The best trial on one half of the data lost money on the other half in {result.oos_loss:.0%} of "
                 f"{result.splits:,} splits{suffix}.")
    rank = Check("overfit_rank", result.pbo, limits.max_pbo, WARN if result.pbo > limits.max_pbo else PASS,
                 f"The best trial on one half ranked in the lower half of all trials on the other half in "
                 f"{result.pbo:.0%} of splits; equally good settings also give a high share{suffix}.")
    return loss, rank


def check_cost_stress(frame: pd.DataFrame, cost_bps: float | None, limits: Thresholds) -> Check:
    def result(value: float | None, status: str, message: str) -> Check:
        return Check("cost_stress", value, limits.max_cost_loss, status, message)

    if cost_bps is None:
        return result(None, SKIP, "Not run: give --cost-bps to subtract trading costs once more.")
    if "turnover" not in frame:
        return result(None, SKIP, "Not run: the backtest did not return a turnover column.")
    before = moments(frame["ret"]).sharpe
    after = moments(frame["ret"] - frame["turnover"] * cost_bps / 10_000).sharpe
    if after <= 0:
        return result(1.0, FAIL, f"With another {cost_bps:g} bps of cost per unit of turnover the result is gone.")
    lost = max(0.0, 1 - after / before)
    status = WARN if lost > limits.max_cost_loss else PASS
    return result(lost, status, f"Another {cost_bps:g} bps of cost per unit of turnover removes {lost:.0%} of the "
                                "Sharpe ratio.")


def _total_return(values: np.ndarray) -> float:
    return -1.0 if (values <= -1).any() else float(np.prod(1 + values) - 1)


def check_few_days(frame: pd.DataFrame, limits: Thresholds) -> Check:
    values = np.sort(frame["ret"].to_numpy())
    cut = max(1, math.ceil(len(values) * limits.trim_share))
    left = _total_return(values[:-cut])
    if left < 0:
        return Check("few_days", left, 0.0, WARN, f"Without its best {cut} period(s) the total return is negative.")
    return Check("few_days", left, 0.0, PASS, f"The total return stays positive without its best {cut} period(s).")


def check_holdout(chosen: dict, sharpe: float, records: list[dict], limits: Thresholds) -> Check:
    study = chosen["study"]
    reads = holdout_reads(records, study)

    def result(value: float | None, status: str, message: str) -> Check:
        return Check("holdout", value, limits.min_holdout_ratio, status, message)

    opened = study_records(records, study, "open")
    if not reads and opened and opened[0]["data"].get("holdout_start") is None:
        return result(None, SKIP, "This study was opened without holdout_start, so no data was kept aside.")
    if not reads:
        return result(None, SKIP, "The holdout is untouched, read it once, last.")
    value = reads[0]["data"].get("sharpe")
    if len(reads) > 1:
        return result(value, FAIL, f"The holdout was read {len(reads)} times, so it is no longer unseen data.")
    if value is None:
        return result(None, FAIL, "The only holdout run ended in an error, so the holdout confirms nothing.")
    if value <= 0:
        return result(value, FAIL, "The strategy did not make money on the holdout.")
    if canonical_json(reads[0]["data"].get("params")) != canonical_json(chosen["data"]["params"]):
        return result(value, WARN, "The holdout was read with different parameters than this trial.")
    later = sum(r["seq"] > reads[0]["seq"] for r in study_records(records, study, "trial"))
    if later:
        return result(value, WARN, f"{later} trial(s) were run after the holdout was read, so it no longer is a "
                                   "final check.")
    if value < limits.min_holdout_ratio * sharpe:
        return result(value, WARN, f"The holdout Sharpe ratio is only {value / sharpe:.0%} of the in-sample one.")
    return result(value, PASS, "The single holdout read supports the in-sample result.")


def check_planned(n_distinct: int, planned: int | None) -> Check:
    if planned is None:
        return Check("planned_trials", n_distinct, None, SKIP, "No number of trials was planned when the study began.")
    if n_distinct > planned:
        return Check("planned_trials", n_distinct, planned, WARN,
                     f"{n_distinct} distinct trials were run although {planned} were planned.")
    return Check("planned_trials", n_distinct, planned, PASS, f"{n_distinct} of {planned} planned trials were used.")


# ---------------------------------------------------------------- the gate

def _verdict(checks: Sequence[Check]) -> str:
    statuses = {c.status for c in checks}
    return FAIL if FAIL in statuses else VERDICT_WARN if WARN in statuses else PASS


def _damaged_result(path: Path, study: str, problems: list[str], limits: Thresholds) -> GateResult:
    records = readable_records(path)
    message = "The ledger does not verify: " + "; ".join(problems[:5])
    message += f"; and {len(problems) - 5} more." if len(problems) > 5 else "."
    skipped = tuple(Check(name, None, None, SKIP, "Not run because the ledger does not verify.")
                    for name in CHECK_NAMES[1:])
    return GateResult(
        study=study, trial_seq=None, params=None, n_distinct=len(distinct_trials(records, study)),
        n_failed=_count_failed(records, study), verdict=FAIL,
        checks=(Check("ledger", len(problems), 0, FAIL, message), *skipped), thresholds=limits,
        notes=("The counts come from a ledger that does not verify. No verdict was appended to it.",),
        head=records[-1]["hash"] if records else None)


def _count_failed(records: list[dict], study: str) -> int:
    return sum(r["data"].get("error") is not None for r in study_records(records, study, "trial"))


def _pick(records: list[dict], study: str, trial: int | None, stats: dict[int, Moments]) -> dict:
    distinct = distinct_trials(records, study)
    if trial is None:
        return max(distinct, key=lambda r: stats[r["seq"]].sharpe)
    asked = next((r for r in study_records(records, study, "trial")
                  if r["seq"] == trial and r["data"].get("error") is None), None)
    if asked is None:
        raise GateError(f"seq {trial} is not a successful trial of study {study!r}")
    same = (canonical_json(asked["data"]["params"]), asked["data"]["returns_sha256"])
    return next(r for r in distinct if (canonical_json(r["data"]["params"]), r["data"]["returns_sha256"]) == same)


def _notes(records: list[dict], study: str) -> tuple[str, ...]:
    """Facts that change no verdict but that a reader should know."""
    others = {r["study"] for r in records} - {study}
    elsewhere = sum(len(distinct_trials(records, name)) for name in others)
    hashes = [r["data"]["returns_sha256"] for r in distinct_trials(records, study)]
    copies = len(hashes) - len(set(hashes))
    notes = []
    if elsewhere:
        notes.append(f"This ledger also holds {elsewhere} distinct backtest(s) in other studies, which are not "
                     "counted above.")
    if copies:
        notes.append(f"{copies} of the distinct backtests returned exactly the same series as another one. They "
                     "count as attempts but are left out of the variance between trials.")
    refused = len(study_records(records, study, "holdout")) - len(holdout_reads(records, study))
    if refused:
        notes.append(f"{refused} holdout call(s) returned something the tool could not use. They are in the ledger but "
                     "do not count as reads.")
    return tuple(notes)


def run_gate(ledger_path: str | os.PathLike, study: str, trial: int | None = None, cost_bps: float | None = None,
             thresholds: Thresholds | None = None, expect_head: str | None = None) -> GateResult:
    """Run every check on one trial (the best one by default) and append the verdict to the ledger."""
    limits = thresholds or Thresholds()
    if cost_bps is not None and not (math.isfinite(cost_bps) and cost_bps >= 0):
        raise GateError("cost_bps must be zero or more")
    ledger = Ledger(ledger_path)
    if not ledger.path.is_file():
        raise GateError(f"ledger not found: {ledger.path}")
    problems = verify(ledger.path, expect_head)
    if problems:
        return _damaged_result(ledger.path, study, problems, limits)
    records = ledger.records()
    opened = study_records(records, study, "open")
    if not opened:
        raise GateError(f"no study named {study!r}; the ledger has: {', '.join(sorted({r['study'] for r in records}))}")
    distinct = distinct_trials(records, study)
    if not distinct:
        raise GateError(f"study {study!r} has no successful trial to judge")

    returns = {r["seq"]: ledger.read_returns(r) for r in distinct}
    stats = {seq: moments(frame["ret"]) for seq, frame in returns.items()}
    chosen = _pick(records, study, trial, stats)
    seq = chosen["seq"]
    checks = (
        Check("ledger", 0, 0, PASS, f"All {len(records)} lines and their returns files are intact."),
        check_deflated_sharpe(stats[seq], [m.sharpe for m in stats.values()], limits,
                              [r["data"]["returns_sha256"] for r in distinct]),
        *check_cross_validation(seq, returns, limits),
        check_cost_stress(returns[seq], cost_bps, limits),
        check_few_days(returns[seq], limits),
        check_holdout(chosen, stats[seq].sharpe, records, limits),
        check_planned(len(distinct), opened[0]["data"].get("planned_trials")),
    )
    result = GateResult(
        study=study, trial_seq=seq, params=chosen["data"]["params"], n_distinct=len(distinct),
        n_failed=_count_failed(records, study), verdict=_verdict(checks), checks=checks, thresholds=limits,
        periods_per_year=opened[0]["data"].get("periods_per_year"), sharpe=stats[seq].sharpe, cost_bps=cost_bps,
        notes=_notes(records, study))
    return _log_verdict(ledger, result)


def _log_verdict(ledger: Ledger, result: GateResult) -> GateResult:
    record = ledger.append("verdict", result.study, {
        "trial": result.trial_seq, "verdict": result.verdict, "n_distinct": result.n_distinct,
        "n_failed": result.n_failed, "cost_bps": result.cost_bps, "thresholds": asdict(result.thresholds),
        "checks": {c.name: {"status": c.status, "value": c.value} for c in result.checks}})
    return replace(result, head=record["hash"])
