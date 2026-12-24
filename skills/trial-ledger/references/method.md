# Method

Every formula was implemented from the papers listed at the end. All Sharpe ratios in formulas are **per period**
(for daily data: mean / standard deviation of daily returns). Yearly values are for display only.

## What is counted

- **N** is the number of distinct backtests: the same parameters with the same returns count once. The same parameters
  on different data count again, because that was another chance to get a good number.
- Runs that raised an error, and trials refused because they reached the holdout, are listed as failed and not counted in N.
- Arguments are named and defaults filled in, so `f(20)` and `f(lookback=20)` are the same parameters.
- A strategy that never trades counts, with a Sharpe ratio of 0.
- Times with a zone: calendar days keep their date, other times are stored in UTC. The holdout starts at midnight in
  the zone of the data, or by the clock time written in the data when the offsets differ.

## Formulas

`Phi` is the normal distribution function, `PhiInv` its inverse, `n` the number of observations, `skew` and `kurt`
the sample skewness and non-excess kurtosis (3 for a normal distribution).

**Probabilistic Sharpe ratio** [1]: the probability that the true Sharpe ratio is above a benchmark.

    psr = Phi( (sr - benchmark) * sqrt(n - 1) / sqrt(1 - skew*sr + (kurt - 1)/4 * sr^2) )

**Expected best of N lucky trials** [2], with g = 0.5772156649015329 and V the sample variance of the Sharpe
ratios of the distinct return series that trade:

    luck = sqrt(V) * ( (1 - g) * PhiInv(1 - 1/N) + g * PhiInv(1 - 1/(N*e)) )        (0 when N = 1)

Copies of a series and series that never trade stay in N but not in V, because they would lower V and with it the bar.
With N above 1 and fewer than two series left, V is unknown and the check fails. If it passes although some trials
returned the same series, the result is a WARN.

**Deflated Sharpe ratio** [2]: `psr` with `benchmark = luck`.

**Minimum track record** [1]: observations needed to reach confidence `1 - alpha` if nothing else changed.

    min_track_record = 1 + (1 - skew*sr + (kurt - 1)/4 * sr^2) * ( PhiInv(1 - alpha) / (sr - benchmark) )^2

The tests reproduce the published example in [2]: 1,250 daily observations, yearly Sharpe ratio 2.5, variance of the
trials' Sharpe ratios 0.5 (yearly), 250 periods per year.

| trials | skew | kurtosis | luck (per day) | deflated Sharpe ratio |
|---|---|---|---|---|
| 100 | -3 | 10 | 0.1132 | 0.9004 |
| 46 | -3 | 10 | 0.1004 | 0.9505 |
| 88 | 0 | 3 | 0.1111 | 0.9505 |

**Combinatorially symmetric cross-validation (CSCV)** [3]: the common dates are cut into 16 blocks. For each of the
12,870 ways to choose 8 blocks, the best trial on those blocks is looked up on the other 8.

- `oos_loss`: share of splits in which that winner has a negative Sharpe ratio on the other half.
- `pbo`: share of splits in which it ranks in the lower half there (`rank / (N + 1) <= 0.5`; ties get the average rank).
- Each block needs at least 10 rows. Shorter samples use fewer blocks and the report says so; below 40 rows it is skipped.
- Only trials that cover at least 80% of the chosen trial's dates are compared. The report says how many were left out.

## Thresholds

They are conventions, not laws. Each can be changed by a flag, and a changed one is printed in the report.

| Check | Default | Flag |
|---|---|---|
| `deflated_sharpe` | FAIL below 0.95 (WARN if it passes on fewer than 30 observations or with copied series) | `--min-dsr` |
| `out_of_sample_loss` | FAIL above 0.25 | `--max-oos-loss` |
| `overfit_rank` | WARN above 0.50 | `--max-pbo` |
| `cost_stress` | FAIL if the Sharpe ratio is gone, WARN if over 50% is lost | `--max-cost-loss` |
| `few_days` | WARN if the compounded return is negative without the best 1% of periods | `--trim-share` |
| `holdout` | FAIL if read more than once, ended in an error, or Sharpe ratio <= 0; WARN below 50% of in-sample | `--min-holdout-ratio` |

The holdout check also warns when the holdout was read with other parameters than the judged trial, or when more trials
were run after it was read. A holdout run in which the strategy raised an error counts as a read, because the function
had seen the data. A result that the tool refuses (no holdout rows, missing values, no dates) is logged with
`read: false` and not counted; the report states how many there were. Only the holdout rows are validated.

## Measured error rates

Printed by `examples/error_rates.py`: normal daily returns, fixed seeds, **10,000 simulated studies per number**, so the
sampling error is at most 1.0 percentage point (95% level). The full run takes several minutes; `--quick` uses 500
studies. Each `deflated_sharpe` rate is for that check alone. "Correlated" trials share a common factor.

**Noise that passes `deflated_sharpe` (should be rare)**: 750 days, 20 trials without skill.

| correlation between trials | 0 | 0.5 | 0.8 | 0.9 | 0.99 |
|---|---|---|---|---|---|
| passes | 0.1% | 1.5% | 4.0% | 4.3% | 4.9% |

**Real edges that pass `deflated_sharpe` (should be common, and is not on short samples)**: one trial with a real edge
among 19 without. A study counts when the trial with the edge is the best one and passes.

| true yearly Sharpe ratio | years of daily data | passes |
|---|---|---|
| 1.5 | 3 | 6.1% |
| 1.5 | 5 | 21.3% |
| 1.0 | 10 | 16.0% |
| 1.5 | 10 | 68.9% |
| 2.0 | 10 | 97.8% |

So the check is strict: **a FAIL is not proof that an edge is absent.** It means this sample cannot tell the edge from
luck. The remedy is more data or fewer trials, never a lower threshold chosen after the fact.

`out_of_sample_loss` is not a test for noise on its own: over 750 days, 20 independent trials of pure noise stayed
within its 0.25 limit in 11.1% of studies, and pairs of noise trials in 22.9%.

## Known limits

- **Uncounted attempts.** Runs outside the decorator, other people's published results and ideas chosen with
  hindsight are attempts too. The true N is at least the N shown.
- **V comes from the trials that were run.** Many near-copies of one strategy lower V and with it the bar.
  Exact copies are left out of V and reported; near-copies are not detected.
- **One good trial raises V** when N is small, which makes the check stricter than needed.
- **Failed runs are not counted.** Code that prints a result and then raises an error hides an attempt. Look at the
  number of failed runs in the first line.
- **Independent observations are assumed.** Overlapping or autocorrelated returns make every value look more certain
  than it is. Trials with different bar sizes should not share a study.
- **Ledger.** Whoever can write the file can also rebuild it from scratch with valid hashes. Only a copy of the head
  hash kept elsewhere (a git commit that was pushed) shows this. A returns file without a ledger line is reported,
  which catches a careless cut but not a careful one. A run killed while saving leaves such a file too: the next trial
  takes its place and logs the hash of the old file as `replaced_returns_sha256`. Several such files are never replaced.
- **Look-ahead test.** It compares signals at 20 cut points with the later bars removed and scrambled. A leak that
  matters only on rare bars can be missed, and leaks through data the function loads itself are not seen. It tests
  the signal only, so it cannot see a backtest that multiplies a signal with the return of the same bar. It does
  not find survivorship bias or restated data. A signal made only of missing values is an error, not a pass.
- **Fill check.** One instrument at a time. `qty` and `volume` must share one unit. A bar's time is taken as its
  start; daily bars should carry plain dates, because with a time of day an earlier trade that day falls in the bar before.
  It knows nothing about queues, spreads or your own market impact.

## Ledger format

JSON Lines, UTF-8, keys sorted, no spaces; Windows line endings are accepted. `hash` is the SHA-256 of the record
without `hash`; `prev` is the hash of the line before. `returns_sha256` is the hash of the uncompressed CSV, so it does not depend on the compression library.
A small `.lock` file next to the ledger keeps parallel runs in order; it can be ignored by git.

## Sources

1. D. H. Bailey and M. Lopez de Prado, "The Sharpe Ratio Efficient Frontier", *Journal of Risk*.
   <https://www.risk.net/journal-risk/2223785/sharpe-ratio-efficient-frontier>
2. D. H. Bailey and M. Lopez de Prado, "The Deflated Sharpe Ratio: Correcting for Selection Bias, Backtest Overfitting
   and Non-Normality", *Journal of Portfolio Management* 40(5), 2014, 94-107. <https://papers.ssrn.com/abstract=2460551>
3. D. H. Bailey, J. M. Borwein, M. Lopez de Prado and Q. J. Zhu, "The Probability of Backtest Overfitting",
   *Journal of Computational Finance* 20(4), 2017. <https://papers.ssrn.com/abstract=2326253>
