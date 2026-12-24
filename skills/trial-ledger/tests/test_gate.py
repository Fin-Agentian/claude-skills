import json

import numpy as np
import pandas as pd
import pytest

from trial_ledger.gate import GateError, Thresholds, check_deflated_sharpe, run_gate
from trial_ledger.ledger import verify
from trial_ledger.report import DISCLAIMER, render_markdown, to_json_text
from trial_ledger.stats import moments

HOLDOUT = "2023-01-02"


def _status(result):
    return {c.name: c.status for c in result.checks}


def _message(result, name):
    return next(c.message for c in result.checks if c.name == name)


@pytest.fixture
def study_with(open_study, make_returns):
    """A study with an edge in trial k=0 (if any) and noise in the others."""

    def build(edge=0.002, trials=6, n=750, holdout_mean=None, turnover=None, **settings):
        study = open_study(holdout_start=HOLDOUT, **settings)

        def series(k):
            ret = make_returns(k + 10, n, edge, exact=True) if k == 0 and edge else make_returns(k + 10, n)
            return ret if turnover is None else pd.DataFrame({"ret": ret, "turnover": turnover})

        run = study.trial(lambda k: series(k))
        for k in range(trials):
            run(k)
        if holdout_mean is not None:
            study.holdout(lambda k: make_returns(77, 250, holdout_mean, start=HOLDOUT, exact=True), k=0)
        return study

    return build


def _gate(study, **kw):
    return run_gate(study.ledger.path, "demo", **kw)


def test_edge_passes_and_verdict_is_logged(study_with):
    study = study_with(planned_trials=6, turnover=0.1, holdout_mean=0.0012)
    result = _gate(study, cost_bps=5)
    assert result.verdict == "PASS", [c for c in result.checks if c.status != "PASS"]
    assert list(_status(result)) == ["ledger", "deflated_sharpe", "out_of_sample_loss", "overfit_rank", "cost_stress",
                                     "few_days", "holdout", "planned_trials"]
    assert (result.trial_seq, result.n_distinct, result.n_failed) == (1, 6, 0)
    last = study.ledger.records()[-1]
    assert last["kind"] == "verdict" and last["data"]["verdict"] == "PASS"
    assert result.head == last["hash"] and verify(study.ledger.path) == []


def test_noise_fails(study_with):
    result = _gate(study_with(edge=0.0, trials=30))
    assert result.verdict == "FAIL"
    assert _status(result)["deflated_sharpe"] == "FAIL"
    assert "more observations" in _message(result, "deflated_sharpe")


def test_report_first_and_last_lines(study_with):
    study = study_with()
    with pytest.raises(ValueError):
        study.trial(lambda k: (_ for _ in ()).throw(ValueError("x")))(1)
    text = render_markdown(_gate(study))
    lines = text.strip().split("\n")
    assert lines[0] == "This result was picked from 6 distinct backtests (1 failed runs)."
    assert lines[-1] == DISCLAIMER == (
        "A PASS means the result is not explained by the number of attempts. "
        "It does not mean the strategy will make money.")


def test_changed_threshold_is_printed(study_with):
    study = study_with()
    assert "Changed thresholds" not in render_markdown(_gate(study))
    text = render_markdown(_gate(study, thresholds=Thresholds(min_dsr=0.5)))
    assert "Changed thresholds" in text and "min_dsr = 0.5 (default 0.95)" in text


def test_thresholds_are_validated():
    with pytest.raises(GateError, match="min_dsr"):
        Thresholds(min_dsr=1.5)
    with pytest.raises(GateError, match="max_pbo"):
        Thresholds(max_pbo=float("nan"))


def test_json_report_is_strict_json(study_with):
    def refuse(name):
        raise AssertionError(name)

    body = json.loads(to_json_text(_gate(study_with(edge=-0.001, trials=1))), parse_constant=refuse)
    assert body["verdict"] == "FAIL" and body["n_distinct"] == 1
    assert body["summary"].startswith("This result was picked from 1 ")
    assert {"name", "value", "threshold", "status", "message"} == set(body["checks"][0])


def test_tampering_fails_and_leaves_the_ledger_untouched(study_with):
    study = study_with()
    path = study.ledger.path
    path.write_text(path.read_text().replace('"k":3', '"k":9'))
    before = path.read_bytes()
    result = _gate(study)
    assert result.verdict == "FAIL" and _status(result)["ledger"] == "FAIL"
    assert set(list(_status(result).values())[1:]) == {"SKIP"}
    assert path.read_bytes() == before


def test_expect_head_mismatch_fails(study_with):
    result = _gate(study_with(), expect_head="f" * 64)
    assert _status(result)["ledger"] == "FAIL"


def test_single_trial_skips_cscv(study_with):
    status = _status(_gate(study_with(trials=1)))
    assert status["out_of_sample_loss"] == status["overfit_rank"] == "SKIP"


def test_trials_on_other_dates_are_not_compared(open_study, make_returns):
    study = open_study()
    run = study.trial(lambda k, start: make_returns(k, 300, 0.001, start=start))
    run(1, "2010-01-01")
    run(2, "2020-01-01")
    result = _gate(study)
    assert _status(result)["out_of_sample_loss"] == "SKIP"
    assert result.n_distinct == 2


def test_short_overlap_does_not_shrink_the_comparison(open_study, make_returns):
    study = open_study()
    run = study.trial(lambda k, n: make_returns(k, n, 0.001))
    for k in range(3):
        run(k, 600)
    run(9, 60)
    result = _gate(study, trial=1)
    assert "1 trial(s) on other dates left out" in _message(result, "out_of_sample_loss")


def test_cost_stress(study_with):
    study = study_with(turnover=1.0)
    assert _status(_gate(study))["cost_stress"] == "SKIP"
    assert _status(_gate(study, cost_bps=0.5))["cost_stress"] == "PASS"
    assert _status(_gate(study, cost_bps=12))["cost_stress"] == "WARN"
    assert _status(_gate(study, cost_bps=50))["cost_stress"] == "FAIL"
    with pytest.raises(GateError, match="cost"):
        _gate(study, cost_bps=-1)


def test_cost_stress_without_turnover_is_skipped(study_with):
    assert _status(_gate(study_with(), cost_bps=5))["cost_stress"] == "SKIP"


def test_few_days(open_study):
    study = open_study()
    values = np.full(400, -0.0005)
    values[[10, 200, 300]] = 0.2
    values[::7] += 0.0001
    study.trial(lambda: pd.Series(values, index=pd.bdate_range("2020-01-01", periods=400)))()
    assert _status(_gate(study))["few_days"] == "WARN"


def test_holdout_rules(study_with, make_returns):
    study = study_with()
    skipped = _gate(study)
    assert _status(skipped)["holdout"] == "SKIP"
    assert "untouched, read it once, last" in _message(skipped, "holdout")
    for expected in ("PASS", "FAIL"):
        study.holdout(lambda k: make_returns(77, 250, 0.0012, start=HOLDOUT, exact=True), k=0)
        assert _status(_gate(study))["holdout"] == expected


@pytest.mark.parametrize("mean, status", [(-0.002, "FAIL"), (0.0004, "WARN")])
def test_weak_holdout(study_with, mean, status):
    assert _status(_gate(study_with(edge=0.002, holdout_mean=mean)))["holdout"] == status


def test_failed_holdout_read_is_not_a_pass(study_with):
    study = study_with()
    with pytest.raises(RuntimeError):
        study.holdout(lambda k: (_ for _ in ()).throw(RuntimeError("peek")), k=0)
    assert _status(_gate(study))["holdout"] == "FAIL"


def test_holdout_for_other_parameters_or_followed_by_trials_warns(study_with, make_returns):
    study = study_with(holdout_mean=0.0012)
    result = _gate(study, trial=2)
    assert "different parameters" in _message(result, "holdout")
    study.trial(lambda k: make_returns(k, 750))(55)
    result = _gate(study, trial=1)
    assert _status(result)["holdout"] == "WARN"
    assert "after the holdout" in _message(result, "holdout")


def test_planned_trials(study_with):
    assert _status(_gate(study_with(planned_trials=3)))["planned_trials"] == "WARN"


def test_very_short_samples_cannot_pass_cleanly():
    lucky = moments([0.010, 0.012, 0.009, 0.011, 0.010, 0.0105])
    check = check_deflated_sharpe(lucky, [lucky.sharpe], Thresholds())
    assert check.value > 0.95 and check.status == "WARN"


def test_other_studies_in_the_ledger_are_disclosed(study_with, make_returns):
    from trial_ledger import Study

    study = study_with()
    other = Study.open(study.ledger.path, "demo-2", hypothesis="h", periods_per_year=252)
    other.trial(lambda k: make_returns(k))(1)
    assert "1 distinct backtest(s) in other studies" in render_markdown(_gate(study))


def test_parameters_without_effect_are_disclosed(open_study, make_returns):
    study = open_study()
    run = study.trial(lambda k, unused: make_returns(k))
    for unused in range(3):
        run(1, unused)
    result = _gate(study)
    assert result.n_distinct == 3 and "2 of the distinct backtests returned exactly the same" in result.notes[0]


def test_usage_errors(study_with, open_study, tmp_path):
    study = open_study(holdout_start=HOLDOUT)
    with pytest.raises(GateError, match="no successful trial"):
        _gate(study)
    study = study_with()
    with pytest.raises(GateError, match="no study named"):
        run_gate(study.ledger.path, "nope")
    with pytest.raises(GateError, match="not a successful trial"):
        _gate(study, trial=0)
    with pytest.raises(GateError, match="not found"):
        run_gate(tmp_path / "missing.jsonl", "demo")


def test_calibration_on_pure_noise():
    """300 studies of 20 noise trials x 750 rows: the best one may pass in at most 8% of studies."""
    rng = np.random.default_rng(20261224)
    passes = 0
    for _ in range(300):
        trials = [moments(column) for column in rng.normal(0, 0.01, (750, 20)).T]
        best = max(trials, key=lambda m: m.sharpe)
        check = check_deflated_sharpe(best, [m.sharpe for m in trials], Thresholds())
        passes += check.status == "PASS"
    print(f"false-pass rate on noise: {passes}/300 = {passes / 300:.1%}")
    assert passes / 300 <= 0.08


def test_trials_that_never_trade_do_not_lower_the_bar():
    """20 noise trials plus 180 that never trade: at most 5% of studies may pass (8.7% did before the fix)."""
    rng = np.random.default_rng(1)
    passes = 0
    for _ in range(400):
        trials = [moments(column) for column in rng.normal(0, 0.01, (750, 20)).T]
        best = max(trials, key=lambda m: m.sharpe)
        sharpes = [m.sharpe for m in trials] + [0.0] * 180
        passes += check_deflated_sharpe(best, sharpes, Thresholds()).value >= Thresholds().min_dsr
    assert passes / 400 <= 0.05


def test_never_trading_and_copied_trials_count_as_attempts_but_not_in_the_variance(open_study, make_returns):
    study = open_study()

    @study.trial
    def run(k, threshold=0):
        return make_returns(k, 750, 0.003 if k == 0 else 0.0, exact=k == 0) * (threshold == 0)

    for k in range(6):
        run(k)
    honest = next(c for c in _gate(study).checks if c.name == "deflated_sharpe")
    for threshold in range(1, 5):
        run(1, threshold)
    result = _gate(study)
    diluted = next(c for c in result.checks if c.name == "deflated_sharpe")
    assert honest.status == "PASS" and result.n_distinct == 10
    assert diluted.value < honest.value
    assert diluted.status == "WARN" and "3 of them returned the same series" in diluted.message
    assert result.verdict == "PASS WITH WARNINGS"


def test_luck_cannot_be_measured_from_fewer_than_two_usable_series(open_study, make_returns):
    study = open_study()
    run = study.trial(lambda k: make_returns(1, 750, 0.003, exact=True) * (k == 0))
    run(0)
    assert _status(_gate(study))["deflated_sharpe"] == "PASS"
    run(1)
    result = _gate(study)
    assert _status(result)["deflated_sharpe"] == "FAIL"
    assert "luck cannot be measured" in _message(result, "deflated_sharpe")
    assert '"value": null' in to_json_text(result) and "| deflated_sharpe | FAIL | - |" in render_markdown(result)


def test_a_refused_holdout_call_is_disclosed_but_is_not_a_read(study_with, make_returns):
    study = study_with()
    with pytest.raises(ValueError, match="no rows"):
        study.holdout(lambda k: make_returns(k, 100), k=0)
    result = _gate(study)
    assert _status(result)["holdout"] == "SKIP"
    assert any("1 holdout call(s)" in note and "not count" in note for note in result.notes)
    study.holdout(lambda k: make_returns(77, 250, 0.0012, start=HOLDOUT, exact=True), k=0)
    assert _status(_gate(study))["holdout"] == "PASS"


def test_a_study_without_holdout_does_not_call_it_untouched(open_study, make_returns):
    study = open_study()
    study.trial(lambda: make_returns(1))()
    result = _gate(study)
    assert _status(result)["holdout"] == "SKIP"
    assert "untouched" not in _message(result, "holdout") and "without holdout_start" in _message(result, "holdout")
