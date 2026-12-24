from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trial_ledger import HoldoutError, Study, StudyError
from trial_ledger.ledger import distinct_trials, holdout_reads, verify


def _kinds(study):
    return [r["kind"] for r in study.ledger.records()]


def test_open_records_the_settings(open_study):
    study = open_study(mechanism="slow news", planned_trials=12, holdout_start="2025-01-01")
    data = study.ledger.records()[0]["data"]
    assert data == {"hypothesis": "A synthetic effect exists", "mechanism": "slow news", "periods_per_year": 252,
                    "planned_trials": 12, "holdout_start": "2025-01-01"}


def test_open_resumes_with_same_settings_and_refuses_different_ones(open_study):
    open_study(planned_trials=5)
    assert _kinds(open_study(planned_trials=5)) == ["open"]
    with pytest.raises(StudyError, match="planned_trials"):
        open_study(planned_trials=50)


@pytest.mark.parametrize("bad", [
    {"hypothesis": "  "}, {"periods_per_year": 0}, {"planned_trials": 0}, {"holdout_start": "soon"},
])
def test_open_validates_settings(open_study, bad):
    with pytest.raises(StudyError):
        open_study(**bad)


def test_trial_logs_and_returns_the_result_unchanged(open_study, make_returns):
    study = open_study()
    series = make_returns(1)

    @study.trial
    def backtest(lookback, hold=5):
        """doc"""
        return series

    assert backtest(20) is series
    assert backtest.__name__ == "backtest" and backtest.__doc__ == "doc"
    record = study.ledger.records()[-1]
    data = record["data"]
    assert record["kind"] == "trial" and data["params"] == {"lookback": 20, "hold": 5}
    assert data["n_obs"] == 600 and data["error"] is None
    assert data["start"] == "2020-01-01" and data["end"] == str(series.index[-1].date())
    assert data["sharpe"] == pytest.approx(series.mean() / series.std(ddof=1))
    assert data["kurtosis"] == pytest.approx(3, abs=0.7)
    assert set(data) == {"params", "returns_file", "returns_sha256", "n_obs", "start", "end", "sharpe", "skew",
                         "kurtosis", "error"}
    assert verify(study.ledger.path) == []


def test_exceptions_are_logged_and_raised_again(open_study):
    study = open_study()

    @study.trial
    def broken(x):
        raise KeyError("no data")

    with pytest.raises(KeyError):
        broken(1)
    data = study.ledger.records()[-1]["data"]
    assert data["error"].startswith("KeyError") and data["params"] == {"x": 1}
    assert data["returns_file"] is None and data["sharpe"] is None


def test_a_trial_called_with_wrong_arguments_is_logged_too(open_study, make_returns):
    study = open_study()
    with pytest.raises(TypeError):
        study.trial(lambda k: make_returns(k))(1, 2)
    data = study.ledger.records()[-1]["data"]
    assert data["params"] == {"args": [1, 2]} and data["error"].startswith("TypeError")


def test_returns_picker_keeps_the_rich_result(open_study, make_returns):
    study = open_study()
    rich = SimpleNamespace(curve=make_returns(2), other="kept")
    run = study.trial(returns=lambda r: r.curve)(lambda k: rich)
    assert run(3) is rich
    assert study.ledger.records()[-1]["data"]["n_obs"] == 600


def test_distinct_counting(open_study, make_returns):
    study = open_study()

    @study.trial
    def run(seed, scale=1):
        if seed < 0:
            raise ValueError("bad seed")
        return make_returns(seed)

    run(1)
    run(1)
    run(seed=1, scale=1)
    run(2)
    run(2, scale=2)
    with pytest.raises(ValueError):
        run(-1)
    assert len(distinct_trials(study.ledger.records(), "demo")) == 3


@pytest.mark.parametrize("bad, message", [
    (lambda s: s.tolist(), "pandas Series"),
    (lambda s: s.reset_index(drop=True), "dates"),
    (lambda s: s.where(s.index != s.index[5]), "missing or infinite"),
    (lambda s: pd.concat([s, s.iloc[-1:]]), "duplicate"),
    (lambda s: s.to_frame("profit"), "'ret'"),
    (lambda s: s.iloc[:1], "at least 2"),
    (lambda s: s * 0 + 0.01, "constant"),
    (lambda s: pd.DataFrame({"ret": s, "turnover": -1.0}), "turnover"),
    (lambda s: s.astype(str) + "x", "numeric"),
])
def test_bad_returns_are_logged_as_failed_and_raise(open_study, make_returns, bad, message):
    study = open_study()
    with pytest.raises(StudyError, match=message):
        study.trial(lambda: bad(make_returns(1)))()
    assert message.strip("'") in study.ledger.records()[-1]["data"]["error"]


def test_flat_strategy_counts_with_sharpe_zero(open_study, make_returns):
    study = open_study()
    study.trial(lambda: make_returns(1) * 0)()
    assert study.ledger.records()[-1]["data"]["sharpe"] == 0.0


def test_unsorted_and_text_dates_are_accepted_without_mutation(open_study, make_returns):
    study = open_study()
    series = make_returns(1)[::-1]
    series.index = series.index.strftime("%Y-%m-%d")
    before = series.copy()
    study.trial(lambda: series)()
    pd.testing.assert_series_equal(series, before)
    assert study.ledger.records()[-1]["data"]["start"] == "2020-01-01"


def test_trial_that_reaches_the_holdout_is_refused(open_study, make_returns):
    study = open_study(holdout_start="2021-01-01")
    with pytest.raises(HoldoutError, match=r"index < '2021-01-01'"):
        study.trial(lambda: make_returns(1))()
    record = study.ledger.records()[-1]
    assert record["kind"] == "trial" and "HoldoutError" in record["data"]["error"]
    assert record["data"]["returns_file"] is None


def test_holdout_runs_once_per_call_and_keeps_only_holdout_rows(open_study, make_returns):
    study = open_study(holdout_start="2021-01-01")
    full = make_returns(1)

    @study.trial
    def run(k):
        return full[full.index < "2021-01-01"]

    run(1)
    assert study.holdout(lambda k: full, k=1) is full
    data = study.ledger.records()[-1]["data"]
    assert study.ledger.records()[-1]["kind"] == "holdout"
    assert data["start"] == "2021-01-01" and data["params"] == {"k": 1}
    assert data["n_obs"] == int((full.index >= "2021-01-01").sum())


def test_holdout_accepts_a_decorated_function_without_logging_a_trial(open_study, make_returns):
    study = open_study(holdout_start="2021-01-01")
    run = study.trial(returns=lambda r: r["curve"])(lambda k: {"curve": make_returns(k)})
    study.holdout(run, k=4)
    assert _kinds(study) == ["open", "holdout"]


def test_holdout_errors(open_study, make_returns):
    study = open_study(holdout_start="2021-01-01")
    with pytest.raises(TypeError):
        study.holdout(lambda k: make_returns(k), wrong=1)
    assert _kinds(study) == ["open"]
    with pytest.raises(StudyError, match="no rows"):
        study.holdout(lambda k: make_returns(k, n=20), k=1)
    assert _kinds(study) == ["open", "holdout"]


def test_holdout_needs_a_start_date(open_study, make_returns):
    with pytest.raises(StudyError, match="holdout_start"):
        open_study().holdout(lambda: make_returns(1))


def test_two_studies_share_one_ledger(tmp_path, make_returns):
    path = tmp_path / "l.jsonl"
    for name in ("a", "b"):
        study = Study.open(path, name, hypothesis="h", periods_per_year=252)
        study.trial(lambda k: make_returns(k))(1)
    assert verify(path) == []
    assert len(distinct_trials(study.ledger.records(), "a")) == 1


def test_star_arguments_and_numpy_parameters(open_study, make_returns):
    study = open_study()
    study.trial(lambda *args, **kw: make_returns(1))(np.int64(2), 3, fast=np.float64(0.5))
    assert study.ledger.records()[-1]["data"]["params"] == {"args": [2, 3], "fast": 0.5}


def _error_line(study):
    return study.ledger.records()[-1]


@pytest.mark.parametrize("spoil", [
    lambda s: s[s.index < "2021-01-01"],
    lambda s: s.where(s.index != s.index[-1]),
    lambda s: s.to_frame("profit"),
])
def test_unusable_holdout_results_are_logged_but_are_not_reads(open_study, make_returns, spoil):
    study = open_study(holdout_start="2021-01-01")
    with pytest.raises(StudyError):
        study.holdout(lambda: spoil(make_returns(1)))
    record = _error_line(study)
    assert record["kind"] == "holdout" and record["data"]["read"] is False and record["data"]["error"]
    assert holdout_reads(study.ledger.records(), "demo") == []


@pytest.mark.parametrize("error", [RuntimeError("peek"), StudyError("raised by the strategy")])
def test_errors_inside_the_strategy_or_picker_are_reads(open_study, make_returns, error):
    def fail(*_):
        raise error

    study = open_study(holdout_start="2021-01-01")
    with pytest.raises(type(error)):
        study.holdout(fail)
    with pytest.raises(type(error)):
        study.holdout(study.trial(returns=fail)(lambda: make_returns(1)))
    assert len(holdout_reads(study.ledger.records(), "demo")) == 2


def test_problems_before_the_holdout_rows_do_not_matter(open_study, make_returns):
    study = open_study(holdout_start="2021-01-01")
    full = make_returns(1)
    study.holdout(lambda: full.where(full.index > full.index[20]))
    data = _error_line(study)["data"]
    assert data["error"] is None and data["start"] == "2021-01-01"


def test_intraday_times_across_the_autumn_clock_change_are_stored_in_utc(open_study, make_returns):
    study = open_study()
    index = pd.date_range("2024-11-02 12:00", periods=60, freq="30min", tz="America/New_York")
    values = make_returns(1, 60).to_numpy()
    expected = index.tz_convert("UTC").tz_localize(None)
    for times in (index, pd.Index([t.isoformat() for t in index]), pd.Index(list(index), dtype=object)):
        study.trial(lambda times: pd.Series(values, index=times))(times)
        record = _error_line(study)
        assert record["data"]["start"] == "2024-11-02T16:00:00"
        assert list(study.ledger.read_returns(record).index) == list(expected)


def test_daily_dates_with_a_zone_keep_their_calendar_day(open_study, make_returns):
    study = open_study(holdout_start="2024-06-03")
    days = pd.date_range("2024-01-01", "2024-05-31", freq="B", tz="Europe/Berlin")
    for index in (days, pd.Index([str(t) for t in days])):
        study.trial(lambda index: pd.Series(make_returns(1, len(days)).to_numpy(), index=index))(index)
        data = _error_line(study)["data"]
        assert (data["start"], data["end"]) == ("2024-01-01", "2024-05-31")


def test_the_holdout_starts_at_local_midnight(open_study, make_returns):
    study = open_study(holdout_start="2025-01-01")
    index = pd.date_range("2024-12-31 20:00", periods=10, freq="30min", tz="Asia/Taipei")  # ends 00:30 on 01-01
    with pytest.raises(HoldoutError, match="reaches 2025-01-01"):
        study.trial(lambda: pd.Series(make_returns(1, 10).to_numpy(), index=index))()


def test_times_with_and_without_offset_cannot_be_mixed(open_study):
    index = ["2024-01-02 09:00+08:00", "2024-01-02 10:00"]
    with pytest.raises(StudyError, match="others do not"):
        open_study().trial(lambda: pd.Series([0.1, 0.2], index=index))()


def test_a_parameter_that_cannot_be_hashed_is_labelled(open_study, make_returns):
    study = open_study()
    run = study.trial(lambda table: make_returns(1))
    for tags in (["a"], ["b"], ["b"]):
        run(pd.DataFrame({"tags": [tags, ["c"]]}))
    run(pd.Series([["a"], ["b"]]))
    labels = [r["data"]["params"]["table"] for r in study.ledger.records()[1:]]
    assert labels[0] != labels[1] == labels[2] and labels[0].startswith("DataFrame(2, 1) sha256:")
    assert len(distinct_trials(study.ledger.records(), "demo")) == 3
