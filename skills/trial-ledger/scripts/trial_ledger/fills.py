"""Check simulated trades against the bars they claim to have traded in (one instrument at a time)."""
from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np
import pandas as pd

from .markets import RuleNotConfirmed, limit_prices, on_tick
from .times import parse_times

MARKETS = ("generic", "tw-stock")
TAIPEI = "Asia/Taipei"
PRICES = ["open", "high", "low", "close"]
TOLERANCE = 1e-9
SIDES = {"buy": "buy", "b": "buy", "sell": "sell", "s": "sell"}


class FillsError(ValueError):
    """The trades or bars cannot be read."""


@dataclass(frozen=True)
class FillFinding:
    row: int
    time: pd.Timestamp
    flag: str
    message: str


@dataclass(frozen=True)
class FillsReport:
    findings: tuple[FillFinding, ...]
    n_trades: int
    notes: tuple[str, ...]


class _Context(NamedTuple):
    bars: pd.DataFrame
    share: pd.Series
    limits: dict
    max_participation: float
    taiwan: bool


# ---------------------------------------------------------------- reading

def _times(values: pd.Series, name: str) -> pd.Series:
    """Times with a zone are moved to Taipei time, so that dates match the exchange's days."""
    try:
        parsed = parse_times(values)
    except (ValueError, TypeError) as error:
        raise FillsError(f"cannot read the times in {name}, use ISO dates such as 2025-03-04 or "
                         f"2025-03-04 09:05: {error}") from error
    return parsed.dt.tz_convert(TAIPEI).dt.tz_localize(None) if parsed.dt.tz is not None else parsed


def _numbers(frame: pd.DataFrame, columns: list[str], name: str) -> pd.DataFrame:
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise FillsError(f"{name}: missing column(s) {', '.join(missing)}")
    if frame.empty:
        raise FillsError(f"{name}: there are no rows to check")
    values = frame[columns].apply(pd.to_numeric, errors="coerce").astype(float)
    if not np.isfinite(values.to_numpy()).all():
        raise FillsError(f"{name}: {', '.join(columns)} must be numbers in every row")
    return values.reset_index(drop=True)


def _read_bars(bars: pd.DataFrame) -> pd.DataFrame:
    values = _numbers(bars, [*PRICES, "volume"], "bars")
    if "time" not in bars.columns:
        raise FillsError("bars: missing column(s) time")
    times = _times(bars["time"].reset_index(drop=True), "bars")
    clean = values.assign(time=times).sort_values("time", ignore_index=True)
    if clean["time"].duplicated().any():
        raise FillsError("bars: duplicate times (use one instrument at a time)")
    if ((clean["high"] < clean[PRICES].max(axis=1)) | (clean["low"] > clean[PRICES].min(axis=1))).any():
        raise FillsError("bars: high must be the highest and low the lowest price of every bar")
    return clean


def _read_trades(trades: pd.DataFrame) -> pd.DataFrame:
    missing = [c for c in ("time", "side", "price", "qty") if c not in trades.columns]
    if missing:
        raise FillsError(f"trades: missing column(s) {', '.join(missing)}")
    values = _numbers(trades, ["price", "qty"], "trades")
    for column in ("price", "qty"):
        if (values[column] <= 0).any():
            raise FillsError(f"trades: {column} must be positive in every row")
    side = trades["side"].astype(str).str.strip().str.lower().map(SIDES).reset_index(drop=True)
    if side.isna().any():
        raise FillsError("trades: side must be buy or sell in every row")
    signal = trades["signal_time"] if "signal_time" in trades.columns else pd.Series(pd.NaT, index=trades.index)
    signal = pd.Series(pd.NaT, index=trades.index) if signal.isna().all() else signal
    return values.assign(side=side, time=_times(trades["time"].reset_index(drop=True), "trades"),
                         signal=_times(signal.reset_index(drop=True), "trades"))


def _find_bars(times: pd.Series, bars: pd.DataFrame) -> pd.Series:
    """Position of the bar each time falls in, or -1. A bar's time is taken as its start."""
    starts = bars["time"]
    daily = (starts == starts.dt.normalize()).all()
    wanted = times.dt.normalize() if daily else times
    position = pd.Series(starts.searchsorted(wanted.fillna(starts.iloc[0]), side="right") - 1, index=times.index)
    offset = wanted - starts.iloc[position.clip(lower=0)].set_axis(times.index)
    gaps = starts.diff().dropna()
    width = pd.Timedelta(1, "ns") if daily else (gaps.mode().iloc[0] if len(gaps) else pd.Timedelta(days=1))
    return position.where((position >= 0) & (offset < width) & wanted.notna(), -1)


# ---------------------------------------------------------------- Taiwan limits

def _daily_limits(bars: pd.DataFrame) -> tuple[dict, set[str]]:
    """Limit prices per day, taking the previous day's last close as the reference price."""
    closes = bars.groupby(bars["time"].dt.date)["close"].last()
    days, limits, notes = list(closes.index), {}, set()
    for before, day in zip(days[:-1], days[1:], strict=True):
        try:
            limits[day] = limit_prices(closes[before], day)
        except RuleNotConfirmed as error:
            notes.add(f"Limit check skipped for some days: {error}.")
    return limits, notes


# ---------------------------------------------------------------- checks

def _generic_flags(trade, bar, share: float, max_share: float) -> Iterator[tuple[str, str]]:
    slack = TOLERANCE * max(1.0, bar.high)
    if not bar.low - slack <= trade.price <= bar.high + slack:
        yield "price_outside_bar", f"price {trade.price:g} is outside the bar's range {bar.low:g} to {bar.high:g}"
    if bar.volume <= 0:
        yield "zero_volume", "nothing traded in this bar"
    elif share > max_share:
        yield "participation", f"the trades in this bar are {share:.1%} of its volume (limit {max_share:.1%})"
    if pd.notna(trade.signal) and trade.signal > trade.time:
        yield "signal_after_fill", "the signal is later than the fill"
    elif trade.signal_bar == trade.bar and abs(trade.price - bar.close) <= slack:
        yield "same_bar_close", "filled at the close of the bar that produced the signal"


def _taiwan_flags(trade, bar, limits) -> Iterator[tuple[str, str]]:
    if limits is not None and bar.high == bar.low:
        if trade.side == "buy" and bar.low >= float(limits.up):
            yield "locked_limit_up", f"bought in a bar locked at limit-up ({limits.up})"
        if trade.side == "sell" and bar.high <= float(limits.down):
            yield "locked_limit_down", f"sold in a bar locked at limit-down ({limits.down})"
    if not on_tick(trade.price, bar.time.date()):
        yield "off_tick", f"price {trade.price:g} is not on the legal tick"


def _check_trade(trade, context: _Context, notes: set[str]) -> Iterator[tuple[str, str]]:
    if trade.bar < 0:
        yield "no_bar", "there is no bar at this time"
        return
    bar = context.bars.iloc[trade.bar]
    yield from _generic_flags(trade, bar, context.share.get(trade.bar, 0.0), context.max_participation)
    if not context.taiwan:
        return
    day = bar.time.date()
    if day == context.bars["time"].iloc[0].date():
        notes.add("Limit check skipped for the first day: there is no earlier day to take the reference price from.")
    try:
        yield from _taiwan_flags(trade, bar, context.limits.get(day))
    except RuleNotConfirmed as error:
        notes.add(f"Tick check skipped for some trades: {error}.")


def check_fills(trades: pd.DataFrame, bars: pd.DataFrame, market: str = "generic",
                max_participation: float = 0.05) -> FillsReport:
    """List fills that could not, or could hardly, have happened."""
    if market not in MARKETS:
        raise FillsError(f"market must be one of {', '.join(MARKETS)}")
    if not (math.isfinite(max_participation) and 0 < max_participation <= 1):
        raise FillsError("max_participation must be above 0 and at most 1")
    clean_bars, clean = _read_bars(bars), _read_trades(trades)
    if (parse_times(bars["time"]).dt.tz is None) != (parse_times(trades["time"]).dt.tz is None):
        raise FillsError("either both files or neither must state a time zone")
    clean = clean.assign(bar=_find_bars(clean["time"], clean_bars), signal_bar=_find_bars(clean["signal"], clean_bars))
    traded = clean[clean["bar"] >= 0].groupby("bar")["qty"].sum()
    volume = clean_bars["volume"].iloc[traded.index].set_axis(traded.index)
    limits, notes = _daily_limits(clean_bars) if market == "tw-stock" else ({}, set())
    context = _Context(clean_bars, traded / volume.where(volume > 0), limits, max_participation, market == "tw-stock")
    findings = tuple(FillFinding(trade.Index + 1, trade.time, flag, message)
                     for trade in clean.itertuples() for flag, message in _check_trade(trade, context, notes))
    return FillsReport(findings, len(clean), tuple(sorted(notes)))
