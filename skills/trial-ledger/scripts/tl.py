#!/usr/bin/env python3
"""trial-ledger command line. Exit code 0: passed, 1: failed or problems found, 2: wrong usage."""
from __future__ import annotations

import argparse
import sys
from dataclasses import fields
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from trial_ledger import Ledger, LedgerError, verify  # noqa: E402
from trial_ledger.fills import MARKETS, check_fills, parse_times  # noqa: E402
from trial_ledger.gate import FAIL, Thresholds, run_gate  # noqa: E402
from trial_ledger.leak import LIMIT_NOTE, check_leak, load_function  # noqa: E402
from trial_ledger.ledger import distinct_trials, holdout_reads, readable_records, study_records  # noqa: E402
from trial_ledger.report import render_markdown, to_json_text  # noqa: E402

OK, PROBLEM, USAGE = 0, 1, 2
CHAIN_LIMIT = ("The chain cannot show that the last lines were cut off or that the whole file was replaced. "
               "Commit the ledger to git, or keep the head hash and compare it with --expect-head.")


def _show_head(head: str | None) -> None:
    print(f"ledger head: {head or 'none'}")


def _records(path: str) -> list[dict]:
    if not Path(path).is_file():
        raise LedgerError(f"ledger not found: {path}")
    return Ledger(path).records()


def cmd_gate(args: argparse.Namespace) -> int:
    limits = Thresholds(**{f.name: getattr(args, f.name) for f in fields(Thresholds)})
    result = run_gate(args.ledger, args.study, args.trial, args.cost_bps, limits, args.expect_head)
    report = render_markdown(result)
    if args.md:
        Path(args.md).write_text(report, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(to_json_text(result), encoding="utf-8")
    print(report)
    _show_head(result.head)
    return PROBLEM if result.verdict == FAIL else OK


def cmd_verify(args: argparse.Namespace) -> int:
    if not Path(args.ledger).is_file():
        raise LedgerError(f"ledger not found: {args.ledger}")
    problems = verify(args.ledger, args.expect_head)
    if problems:
        print(f"{len(problems)} problem(s) found:")
        print("\n".join(f"- {p}" for p in problems))
        readable = readable_records(Path(args.ledger))
        _show_head(readable[-1]["hash"] if readable else None)
        return PROBLEM
    records = _records(args.ledger)
    print(f"OK: {len(records)} lines and their returns files are intact.")
    print(CHAIN_LIMIT)
    _show_head(records[-1]["hash"] if records else None)
    return OK


def cmd_list(args: argparse.Namespace) -> int:
    records = _records(args.ledger)
    names = [args.study] if args.study else sorted({r["study"] for r in records})
    for name in names:
        trials = study_records(records, name, "trial")
        failed = sum(r["data"].get("error") is not None for r in trials)
        reads = len(holdout_reads(records, name))
        refused = len(study_records(records, name, "holdout")) - reads
        print(f"{name}: {len(distinct_trials(records, name))} distinct backtests, {len(trials)} runs, "
              f"{failed} failed, holdout read {reads} time(s)"
              + (f", {refused} holdout call(s) refused" if refused else ""))
        for record in trials:
            data = record["data"]
            outcome = data["error"] or f"sharpe {data['sharpe']:.4f} per period, {data['start']} to {data['end']}"
            print(f"  {record['seq']:>5}  {data['params']}  {outcome}")
    _show_head(records[-1]["hash"] if records else None)
    return OK


def _read_csv(path: str) -> pd.DataFrame:
    if not Path(path).is_file():
        raise ValueError(f"file not found: {path}")
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError as error:
        raise ValueError(f"the file is empty: {path}") from error


def cmd_leak(args: argparse.Namespace) -> int:
    table = _read_csv(args.data)
    key = next((c for c in ("time", "date") if c in table.columns), table.columns[0])
    bars = table.set_index(pd.DatetimeIndex(parse_times(table[key]), name=key)).drop(columns=key)
    if not bars.index.is_monotonic_increasing:
        bars = bars.sort_index(kind="stable")
        print("The bars were not in date order, so they were sorted oldest first.")
    report = check_leak(load_function(args.func), bars, args.cuts)
    for finding in report.findings:
        print(f"LOOK-AHEAD ({finding.test}): first differing bar {finding.first_bar}, {finding.count} bar(s) differ.")
    if not report.leaked:
        print(f"No look-ahead found at {report.cuts_run} cuts.")
    if report.cuts_skipped:
        print(f"{report.cuts_skipped} cut(s) were not tested because the function raised an error there.")
    print(LIMIT_NOTE)
    return PROBLEM if report.leaked else OK


def cmd_fills(args: argparse.Namespace) -> int:
    report = check_fills(_read_csv(args.trades), _read_csv(args.bars), args.market, args.max_participation)
    for finding in report.findings:
        print(f"trade {finding.row} ({finding.time}) {finding.flag}: {finding.message}")
    unit = "trade" if report.n_trades == 1 else "trades"
    print(f"{len(report.findings)} problem(s) found in {report.n_trades} {unit}." if report.findings
          else f"No problem found in {report.n_trades} {unit}.")
    print("".join(f"Note: {note}\n" for note in report.notes), end="")
    return PROBLEM if report.findings else OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tl.py", description="Judge a backtest against the real number of attempts.")
    commands = parser.add_subparsers(dest="command", required=True)

    gate = commands.add_parser("gate", help="judge one trial of a study and log the verdict")
    gate.add_argument("--ledger", required=True)
    gate.add_argument("--study", required=True)
    which = gate.add_mutually_exclusive_group()
    which.add_argument("--trial", type=int, metavar="SEQ", help="judge this trial")
    which.add_argument("--best", action="store_true", help="judge the trial with the best Sharpe ratio (default)")
    gate.add_argument("--cost-bps", type=float, help="extra cost per unit of turnover, in basis points")
    gate.add_argument("--md", help="also write the report to this Markdown file")
    gate.add_argument("--json", help="also write the result to this JSON file")
    gate.add_argument("--expect-head", help="head hash the ledger should have")
    for item in fields(Thresholds):
        gate.add_argument(f"--{item.name.replace('_', '-')}", type=float, default=item.default,
                          help=f"threshold, default {item.default:g}")
    gate.set_defaults(run=cmd_gate)

    check = commands.add_parser("verify", help="check the hash chain and the returns files")
    check.add_argument("--ledger", required=True)
    check.add_argument("--expect-head", help="head hash the ledger should have")
    check.set_defaults(run=cmd_verify)

    show = commands.add_parser("list", help="show every logged run, failed ones included")
    show.add_argument("--ledger", required=True)
    show.add_argument("--study")
    show.set_defaults(run=cmd_list)

    leak = commands.add_parser("leak", help="test a signal function for look-ahead (runs the file)")
    leak.add_argument("--func", required=True, metavar="FILE.py:FUNCTION")
    leak.add_argument("--data", required=True, help="CSV of bars with a time or date column")
    leak.add_argument("--cuts", type=int, default=20)
    leak.set_defaults(run=cmd_leak)

    fills = commands.add_parser("fills", help="find trades that could not have happened")
    fills.add_argument("--trades", required=True)
    fills.add_argument("--bars", required=True)
    fills.add_argument("--market", choices=MARKETS, default="generic")
    fills.add_argument("--max-participation", type=float, default=0.05)
    fills.set_defaults(run=cmd_fills)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (ValueError, LedgerError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return USAGE


if __name__ == "__main__":
    sys.exit(main())
