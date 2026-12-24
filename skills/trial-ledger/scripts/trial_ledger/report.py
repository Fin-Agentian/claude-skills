"""Turn a gate result into text that a person can read or a program can parse."""
from __future__ import annotations

import json
import math
from dataclasses import asdict

from .gate import SKIP, Check, GateResult

DISCLAIMER = ("A PASS means the result is not explained by the number of attempts. "
              "It does not mean the strategy will make money.")


def _number(value: float | int | None) -> str:
    if value is None:
        return "-"
    return str(value) if isinstance(value, int) else f"{value:.4g}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _row(check: Check) -> str:
    return (f"| {check.name} | {check.status} | {_number(check.value)} | {_number(check.threshold)} "
            f"| {_cell(check.message)} |")


def _details(result: GateResult) -> list[str]:
    lines = [f"Study: {_cell(result.study)}"]
    if result.trial_seq is not None:
        lines.append(f"Trial: seq {result.trial_seq}, parameters `{json.dumps(result.params, ensure_ascii=False)}`")
        yearly = result.sharpe * math.sqrt(result.periods_per_year)
        lines.append(f"Sharpe ratio: {yearly:.2f} per year before deflation "
                     f"({result.sharpe:.4f} per period, {result.periods_per_year:g} periods)")
    return lines


def render_markdown(result: GateResult) -> str:
    """The full report. The first and last lines are fixed on purpose."""
    lines = [result.summary, "", f"Verdict: {result.verdict}", "", *(f"- {line}" for line in _details(result)), "",
             "| check | status | value | threshold | meaning |", "|---|---|---|---|---|",
             *map(_row, result.checks), ""]
    skipped = [c.name for c in result.checks if c.status == SKIP]
    if skipped:
        lines += [f"Not checked: {', '.join(skipped)}. The verdict says nothing about these.", ""]
    changed = result.thresholds.changed()
    if changed:
        text = ", ".join(f"{name} = {used:g} (default {default:g})" for name, (used, default) in changed.items())
        lines += [f"Changed thresholds: {text}", ""]
    lines += [line for note in result.notes for line in (note, "")]
    return "\n".join([*lines, DISCLAIMER]) + "\n"


def to_json_text(result: GateResult) -> str:
    changed = {name: {"used": used, "default": default}
               for name, (used, default) in result.thresholds.changed().items()}
    body = {"summary": result.summary, **asdict(result), "changed_thresholds": changed, "disclaimer": DISCLAIMER}
    return json.dumps(body, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
