import datetime as dt

import pandas as pd
import pytest

from trial_ledger.fills import FillsError, check_fills
from trial_ledger.markets import (
    CONTRACT_MULTIPLIERS,
    RuleNotConfirmed,
    futures_tax_rate,
    limit_prices,
    on_tick,
    sell_tax_rate,
    tick_size,
)

BARS = pd.DataFrame({
    "time": ["2025-03-03", "2025-03-04", "2025-03-05", "2025-03-06", "2025-03-07"],
    "open": [100.0, 101.0, 110.0, 105.0, 95.0],
    "high": [101.0, 102.0, 110.0, 106.0, 95.0],
    "low": [99.0, 99.5, 110.0, 104.0, 95.0],
    "close": [100.0, 100.0, 110.0, 105.5, 95.0],
    "volume": [10_000, 20_000, 500, 0, 800],
})


def _trades(*rows):
    return pd.DataFrame(rows, columns=["time", "side", "price", "qty", "signal_time"][:len(rows[0])])


def _flags(trades, **kw):
    return [f.flag for f in check_fills(trades, BARS, **kw).findings]


def test_ordinary_fill_is_clean():
    report = check_fills(_trades(("2025-03-04", "buy", 100.5, 100)), BARS, market="tw-stock")
    assert report.findings == () and report.n_trades == 1


@pytest.mark.parametrize("row, flag", [
    (("2025-03-04", "buy", 98.0, 10), "price_outside_bar"),
    (("2025-03-06", "buy", 105.0, 10), "zero_volume"),
    (("2025-03-04", "sell", 100.0, 1_001), "participation"),
    (("2025-03-08", "sell", 95.0, 1), "no_bar"),
    (("2025-03-01", "sell", 95.0, 1), "no_bar"),
])
def test_generic_flags(row, flag):
    assert _flags(_trades(row)) == [flag]


def test_split_orders_are_added_up_per_bar():
    rows = [("2025-03-04", "buy", 100.0, 600), ("2025-03-04", "buy", 101.0, 600)]
    assert _flags(_trades(*rows)) == ["participation", "participation"]
    assert _flags(_trades(*rows), max_participation=0.1) == []


def test_same_bar_close_and_signal_after_fill():
    assert _flags(_trades(("2025-03-04", "buy", 100.0, 1, "2025-03-04"))) == ["same_bar_close"]
    assert _flags(_trades(("2025-03-04", "buy", 101.0, 1, "2025-03-04"))) == []
    assert _flags(_trades(("2025-03-05", "buy", 110.0, 1, "2025-03-04"))) == []
    assert _flags(_trades(("2025-03-04", "buy", 101.0, 1, "2025-03-05"))) == ["signal_after_fill"]
    assert _flags(_trades(("2025-03-04", "buy", 100.0, 1, None))) == []


def test_locked_limit_bars():
    assert _flags(_trades(("2025-03-05", "buy", 110.0, 1)), market="tw-stock") == ["locked_limit_up"]
    assert _flags(_trades(("2025-03-05", "sell", 110.0, 1)), market="tw-stock") == []
    assert _flags(_trades(("2025-03-07", "sell", 95.0, 1)), market="tw-stock") == ["locked_limit_down"]
    assert _flags(_trades(("2025-03-07", "buy", 95.0, 1)), market="tw-stock") == []
    assert _flags(_trades(("2025-03-05", "buy", 110.0, 1))) == []


def test_off_tick_price():
    assert _flags(_trades(("2025-03-04", "buy", 100.3, 1)), market="tw-stock") == ["off_tick"]


def test_intraday_bars_use_the_previous_day_for_limits():
    bars = pd.DataFrame({
        "time": ["2025-03-03 13:20", "2025-03-03 13:25", "2025-03-04 09:00", "2025-03-04 09:05"],
        "open": [100, 100, 110, 110], "high": [100, 100, 110, 110], "low": [100, 100, 110, 110],
        "close": [100, 100, 110, 110], "volume": [1000] * 4,
    })
    trades = _trades(("2025-03-04 09:07:30", "buy", 110, 1), ("2025-03-03 13:26", "buy", 100, 1),
                     ("2025-03-03 14:00", "buy", 100, 1))
    report = check_fills(trades, bars, market="tw-stock")
    assert [f.flag for f in report.findings] == ["locked_limit_up", "no_bar"]
    assert any("no earlier day" in n for n in report.notes)


def test_whole_number_dates_are_dates_not_seconds():
    bars = BARS.assign(time=[20250303, 20250304, 20250305, 20250306, 20250307])
    report = check_fills(_trades((20250304, "buy", 100.5, 1)), bars)
    assert report.findings == ()
    with pytest.raises(FillsError, match="ISO"):
        check_fills(_trades((1741046400, "buy", 100.5, 1)), bars)


def test_time_zones():
    bars = BARS.assign(time=pd.to_datetime(BARS["time"]).dt.tz_localize("Asia/Taipei"))
    trades = _trades(("2025-03-04T01:30:00Z", "buy", 100.5, 1))
    assert check_fills(trades, bars, market="tw-stock").findings == ()
    with pytest.raises(FillsError, match="time zone"):
        check_fills(trades, BARS)


def test_rules_that_are_not_confirmed_are_skipped_with_a_note():
    old = BARS.assign(time=BARS["time"].str.replace("2025", "2004"))
    report = check_fills(_trades(("2004-03-04", "buy", 100.3, 1)), old, market="tw-stock")
    assert report.findings == () and any("tick" in n for n in report.notes) and any("limit" in n for n in report.notes)


@pytest.mark.parametrize("trades, message", [
    (_trades(("2025-03-04", "hold", 100, 1)), "side"),
    (_trades(("2025-03-04", "buy", 100, 0)), "qty"),
    (_trades(("2025-03-04", "buy", -1, 1)), "price"),
    (_trades(("someday", "buy", 1, 1)), "time"),
    (pd.DataFrame({"time": ["2025-03-04"]}), "missing column"),
])
def test_bad_trades(trades, message):
    with pytest.raises(FillsError, match=message):
        check_fills(trades, BARS)


def test_bad_bars_and_options():
    trade = _trades(("2025-03-04", "buy", 100, 1))
    with pytest.raises(FillsError, match="duplicate"):
        check_fills(trade, pd.concat([BARS, BARS]))
    with pytest.raises(FillsError, match="market"):
        check_fills(trade, BARS, market="mars")
    with pytest.raises(FillsError, match="max_participation"):
        check_fills(trade, BARS, max_participation=0)
    with pytest.raises(FillsError, match="high"):
        check_fills(trade, BARS.assign(high=1.0))


def test_inputs_are_not_mutated():
    trades, bars = _trades(("2025-03-04", "BUY", 100.5, 1)), BARS.copy()
    before = trades.copy()
    check_fills(trades, bars, market="tw-stock")
    pd.testing.assert_frame_equal(trades, before)
    pd.testing.assert_frame_equal(bars, BARS)


BEFORE, AFTER = dt.date(2027, 7, 4), dt.date(2027, 7, 5)


@pytest.mark.parametrize("price, tick", [(9.99, .01), (10, .05), (49.95, .05), (50, .1), (100, .5), (499.5, .5),
                                         (500, 1), (999, 1)])
def test_tick_table(price, tick):
    assert float(tick_size(price, BEFORE)) == tick == float(tick_size(price, AFTER))


def test_tick_change_in_2027():
    assert tick_size(1000, BEFORE) == 5 and tick_size(1000, AFTER) == 1
    assert not on_tick(1003, BEFORE) and on_tick(1003, AFTER)
    with pytest.raises(RuleNotConfirmed):
        tick_size(100, dt.date(2005, 2, 28))


@pytest.mark.parametrize("ref, up, down", [(40.60, 44.65, 36.55), (100, 110, 90), (95, 104.5, 85.5),
                                           (0.05, 0.06, 0.04)])
def test_limit_prices(ref, up, down):
    limits = limit_prices(ref, dt.date(2025, 3, 3))
    assert (float(limits.up), float(limits.down)) == (up, down)


def test_limit_before_2015_is_not_confirmed():
    with pytest.raises(RuleNotConfirmed):
        limit_prices(100, dt.date(2015, 5, 29))


def test_taxes_and_multipliers():
    day = dt.date(2026, 12, 24)
    assert sell_tax_rate("stock", day) == 0.003
    assert sell_tax_rate("day_trade", dt.date(2027, 12, 31)) == 0.0015
    assert sell_tax_rate("stock_etf", day) == 0.001
    assert futures_tax_rate(day) == 0.00002
    assert {k: v.value for k, v in CONTRACT_MULTIPLIERS.items()} == {"TX": 200, "MTX": 50, "TMF": 10}
    with pytest.raises(RuleNotConfirmed, match="2027-12-31"):
        sell_tax_rate("day_trade", dt.date(2028, 1, 3))
    with pytest.raises(ValueError, match="kind"):
        sell_tax_rate("bond", day)


def test_files_with_two_utc_offsets():
    times = ["2024-03-08T15:30:00-05:00", "2024-03-11T09:30:00-04:00", "2024-03-11T10:00:00-04:00"]
    bars = BARS.iloc[:3].assign(time=times)
    trades = _trades((times[0], "buy", 100, 1), ("2024-03-11T09:45:00-04:00", "sell", 101, 1))
    assert check_fills(trades, bars).findings == ()
    with pytest.raises(FillsError, match="others do not"):
        check_fills(trades, bars.assign(time=[*times[:2], "2024-03-11T10:00:00"]))


def test_empty_tables_are_refused():
    trade = _trades(("2025-03-04", "buy", 100, 1))
    with pytest.raises(FillsError, match="trades: .*no rows"):
        check_fills(trade.iloc[:0], BARS)
    with pytest.raises(FillsError, match="bars: .*no rows"):
        check_fills(trade, BARS.iloc[:0])
