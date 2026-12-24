---
name: trial-ledger
description: Keep an honest record of every backtest and judge the chosen one against the real number of attempts. Whenever Claude writes, tunes, sweeps or compares trading strategies or signals, it logs each run automatically in a hash-chained ledger, tests signals for look-ahead, checks simulated fills, and runs a gate (deflated Sharpe ratio, out-of-sample loss, cost stress, holdout) before calling any result good. Gives no market opinions and names no securities.
when_to_use: backtest, backtesting, trading strategy, parameter sweep, grid search, optimise strategy, Sharpe ratio, overfitting, data snooping, look-ahead bias, deflated Sharpe, PBO, walk-forward, holdout, fill check, 回測, 策略回測, 交易策略, 參數最佳化, 參數掃描, 過度擬合, 過擬合, 夏普值, 夏普比率, 未來函數, 偷看未來, 樣本外, 成交檢查, 漲跌停, 升降單位
---

# trial-ledger — no hidden attempts

An agent can try 200 strategies in an hour and show only the best one. The best of 200 random strategies looks
good. This skill logs every attempt and judges the chosen result against the true count.

## Rules for the agent

1. **Open a study before the first backtest.** Write the hypothesis and the planned number of trials first.
2. **Run every backtest through `@study.trial`**, including quick looks and runs that you expect to discard.
   Never compute a performance number for a variant outside it.
3. **Never edit, delete or restart a ledger** to get a lower count, and never open a second study for the same idea.
4. **Report the first line of the gate** ("picked from N distinct backtests") with every result, and report a FAIL
   as a FAIL. Do not change thresholds to turn it into a PASS.
5. **Do not advise trades.** A PASS is not a reason to buy or sell anything, and never say that a strategy will profit.

## Workflow

Needs Python 3.10+, `numpy` and `pandas` 2.0+. Put this skill's `scripts` folder on the path. Give each ledger its own folder.

```python
import sys
sys.path.insert(0, "<skill folder>/scripts")
from trial_ledger import Study

study = Study.open("research/ledger.jsonl", "tw-momentum",
                   hypothesis="Recent winners keep winning for a month",
                   mechanism="Investors react slowly to news",
                   periods_per_year=252, planned_trials=12, holdout_start="2025-01-01")

@study.trial
def backtest(lookback, hold):
    return strategy(prices[prices.index < "2025-01-01"], lookback, hold)
```

- `backtest` returns a pandas Series of period returns indexed by date, or a DataFrame with `ret` and `turnover`
  (traded value as a share of capital, for the cost test). For a richer result use
  `@study.trial(returns=lambda result: result.returns)`. The result comes back unchanged.
- Returns should already include the costs you know about. A trial that reaches `holdout_start` is refused; cut the data as shown.

**1. Test the signal for look-ahead** before the sweep:

```bash
python "<skill folder>/scripts/tl.py" leak --func path/to/file.py:function --data bars.csv
```

The function takes a bars DataFrame and returns a signal Series on the same index. `examples/sample.py` has one clean
and one leaking function. Two leaks stay invisible: data that the function loads by itself, and a backtest that
multiplies the signal with the return of the same bar. Shift the signal by at least one bar before you multiply.
A signal made only of missing values ends as inconclusive (exit code 2), never as a pass.

**2. Run the sweep**, then judge the best trial (the default, `--best`) or another one with `--trial SEQ`:

```bash
python "<skill folder>/scripts/tl.py" gate --ledger research/ledger.jsonl --study tw-momentum --cost-bps 10 --md report.md
```

**3. Read the holdout once, last,** with the frozen parameters, then run the gate again:

```python
study.holdout(lambda lookback, hold: strategy(prices, lookback, hold), lookback=60, hold=20)
```

An error inside the strategy counts as a read. A result that the tool refuses (say, no holdout rows) is logged but not
counted: fix the call and repeat it with the same parameters.

**4. Check the simulated trades** if there are any (one instrument, unadjusted prices, ISO dates):

```bash
python "<skill folder>/scripts/tl.py" fills --trades trades.csv --bars bars.csv --market tw-stock
```

`qty` and `volume` must be in the same unit: shares with shares, or lots with lots. Give daily bars plain dates; a trade
then matches the bar of its day. A daily bar stamped 13:30 starts then, so a morning trade falls in the previous bar.

**5. Commit the ledger and its `returns` folder to git** after each session. `"<skill folder>/scripts/tl.py" list --ledger
FILE` shows every run, failed ones included; `verify --ledger FILE` checks the ledger.

## Reading the verdict

| Verdict | Meaning | Exit code |
|---|---|---|
| PASS | No check failed or warned. Read "Not checked": skipped checks prove nothing. | 0 |
| PASS WITH WARNINGS | Explain each warning to the user. | 0 |
| FAIL | Do not present the result as an edge. Say which check failed. | 1 |

| Check | Question |
|---|---|
| `ledger` | Are the log and the stored returns intact? |
| `deflated_sharpe` | Is the result better than the best of N lucky attempts? |
| `out_of_sample_loss` | Does the winner on one half of the data lose money on the other half? |
| `overfit_rank` | Does the winner on one half rank low on the other? Only a warning: equally good settings do this too. |
| `cost_stress` | Does it survive paying the costs once more? |
| `few_days` | Does it depend on the best 1% of periods? |
| `holdout` | Did one single look at unseen data agree? |
| `planned_trials` | Were more trials run than planned? |

Exit code 2 means wrong usage. A FAIL on `deflated_sharpe` often means "not enough data", not "no edge": with 20 trials,
a true yearly Sharpe ratio of 1.5 passed in 21.3% of 10,000 simulated five-year daily studies (`references/method.md`).

## Limits to tell the user

- Only runs that go through the decorator are counted. The tool cannot see backtests done elsewhere, or ideas that
  were chosen because of what people already know about past prices.
- The hash chain shows edits and deletions inside the ledger. It cannot show that the last lines were cut off or that
  the whole file was replaced. Every ledger command prints the head hash: commit the ledger to git, and compare with
  `verify --expect-head HASH`.
- "A PASS means the result is not explained by the number of attempts. It does not mean the strategy will make money."

## Files

- `references/method.md` — formulas, thresholds, measured error rates, citations, known limits.
- `references/taiwan-rules.md` — Taiwan ticks, price limits, taxes and contract sizes with dates and official links.
- `examples/noise_sweep.py` (must FAIL), `examples/planted_edge.py` (must PASS), `examples/sample.py`, `examples/error_rates.py`.
