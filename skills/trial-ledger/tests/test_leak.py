import numpy as np
import pandas as pd
import pytest

from trial_ledger.leak import LeakTestError, check_leak, load_function


def cross(bars):
    return (bars["close"].rolling(5).mean() > bars["close"].rolling(20).mean()).astype(int)


def next_bar(bars):
    return (bars["close"].shift(-1) > bars["close"]).astype(int)


def full_sample_zscore(bars):
    return (bars["close"] - bars["close"].mean()) / bars["close"].std()


def centred_mean(bars):
    return bars["close"].rolling(5, center=True).mean()


def rolling_zscore(bars):
    window = bars["close"].rolling(20)
    return (bars["close"] - window.mean()) / window.std()


@pytest.mark.parametrize("signal", [cross, rolling_zscore, lambda b: b["volume"].diff().ewm(span=9).mean()])
def test_clean_signals_pass(make_bars, signal):
    report = check_leak(signal, make_bars())
    assert not report.leaked and report.cuts_run == 20


@pytest.mark.parametrize("signal", [next_bar, full_sample_zscore, centred_mean])
def test_leaks_are_caught_by_both_tests(make_bars, signal):
    report = check_leak(signal, make_bars())
    assert report.leaked
    assert {f.test for f in report.findings} == {"truncation", "scramble"}
    assert all(f.count > 0 for f in report.findings)


def test_first_differing_bar_is_reported(make_bars):
    bars = make_bars()
    report = check_leak(lambda b: b["close"].shift(-1), bars, cuts=1)
    first = report.findings[0]
    assert first.count == 1 and first.first_bar == bars.index[-2]


def test_bars_are_not_mutated(make_bars):
    bars = make_bars()
    before = bars.copy()

    def rude(b):
        b["close"] = 0.0
        return b["close"]

    check_leak(rude, bars)
    pd.testing.assert_frame_equal(bars, before)


def test_functions_that_need_warm_up_are_reported_as_skipped(make_bars):
    def needs_history(b):
        if len(b) < 100:
            raise ValueError("too short")
        return b["close"].diff()

    report = check_leak(needs_history, make_bars())
    assert not report.leaked and 0 < report.cuts_skipped < 20


def test_errors(make_bars):
    bars = make_bars()
    rng = np.random.default_rng(0)
    cases = [
        (lambda b: b["close"].to_numpy(), "pandas Series"),
        (lambda b: b["close"].diff().dropna(), "same index"),
        (lambda b: b["close"] + rng.normal(size=len(b)), "same input"),
        (lambda b: 1 / 0, "full data"),
        (lambda b: b["close"] if len(b) == 300 else 1 / 0, "every cut"),
    ]
    for func, message in cases:
        with pytest.raises(LeakTestError, match=message):
            check_leak(func, bars)
    with pytest.raises(LeakTestError, match="unique"):
        check_leak(cross, pd.concat([bars, bars]))
    with pytest.raises(LeakTestError, match="cuts"):
        check_leak(cross, bars, cuts=0)
    with pytest.raises(LeakTestError, match="at least"):
        check_leak(cross, bars.iloc[:5])


def test_load_function(tmp_path):
    source = tmp_path / "signals.py"
    source.write_text("def f(bars):\n    return bars['close']\nx = 3\n")
    assert load_function(f"{source}:f").__name__ == "f"
    for spec, message in [(str(source), "file.py:function"), (f"{source}:g", "no function"),
                          (f"{source}:x", "no function"), (f"{tmp_path}/none.py:f", "not found")]:
        with pytest.raises(LeakTestError, match=message):
            load_function(spec)


def test_bars_must_run_from_old_to_new(make_bars):
    bars = make_bars()
    for wrong in (bars[::-1], pd.concat([bars[100:], bars[:100]])):
        with pytest.raises(LeakTestError, match="oldest first"):
            check_leak(cross, wrong)


def test_a_signal_made_only_of_missing_values_is_not_a_pass(make_bars):
    with pytest.raises(LeakTestError, match="only missing values"):
        check_leak(lambda b: pd.Series(np.nan, index=b.index), make_bars())
