import json
import subprocess
import sys

import pandas as pd
import pytest

import tl


@pytest.fixture
def ledger(open_study, make_returns):
    study = open_study()
    run = study.trial(lambda k: make_returns(k + 10, 750, 0.002 if k == 0 else 0.0, exact=True))
    for k in range(4):
        run(k)
    return study.ledger


def _run(capsys, *args):
    code = tl.main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_gate_pass_and_files(ledger, tmp_path, capsys):
    md, js = tmp_path / "r.md", tmp_path / "r.json"
    code, out, _ = _run(capsys, "gate", "--ledger", ledger.path, "--study", "demo", "--best", "--md", md, "--json", js)
    assert code == 0
    assert out.startswith("This result was picked from 4 distinct backtests (0 failed runs).")
    assert out.strip().endswith(f"ledger head: {ledger.head()}")
    assert md.read_text(encoding="utf-8").split("\n")[0] == out.split("\n")[0]
    assert json.loads(js.read_text(encoding="utf-8"))["verdict"] == "PASS"


def test_gate_fail_and_usage_codes(ledger, capsys):
    assert _run(capsys, "gate", "--ledger", ledger.path, "--study", "demo", "--trial", 2)[0] == 1
    code, _, err = _run(capsys, "gate", "--ledger", ledger.path, "--study", "typo")
    assert code == 2 and "no study named" in err
    with pytest.raises(SystemExit) as stop:
        tl.main(["gate", "--study", "demo"])
    assert stop.value.code == 2


def test_gate_threshold_flags(ledger, capsys):
    code, out, _ = _run(capsys, "gate", "--ledger", ledger.path, "--study", "demo", "--min-dsr", "0.99999")
    assert code == 1 and "min_dsr = 0.99999 (default 0.95)" in out


def test_verify_and_list(ledger, capsys):
    code, out, _ = _run(capsys, "verify", "--ledger", ledger.path)
    assert code == 0 and ledger.head() in out and "cut off" in out
    code, out, _ = _run(capsys, "list", "--ledger", ledger.path, "--study", "demo")
    assert code == 0 and "4 distinct" in out and ledger.head() in out
    ledger.path.write_text(ledger.path.read_text().replace('"k":1', '"k":5'))
    code, out, _ = _run(capsys, "verify", "--ledger", ledger.path)
    assert code == 1 and "edited" in out


def test_verify_expect_head(ledger, capsys):
    assert _run(capsys, "verify", "--ledger", ledger.path, "--expect-head", ledger.head())[0] == 0
    assert _run(capsys, "verify", "--ledger", ledger.path, "--expect-head", "0" * 64)[0] == 1


def test_leak_command_on_the_documented_samples(skill_dir, make_bars, tmp_path, capsys):
    data = tmp_path / "bars.csv"
    make_bars().to_csv(data)
    sample = skill_dir / "examples" / "sample.py"
    code, out, _ = _run(capsys, "leak", "--func", f"{sample}:clean_signal", "--data", data)
    assert code == 0 and "No look-ahead found" in out and "loads by itself" in out
    code, out, _ = _run(capsys, "leak", "--func", f"{sample}:leaking_signal", "--data", data, "--cuts", 5)
    assert code == 1 and "first differing bar" in out
    assert _run(capsys, "leak", "--func", f"{sample}:nope", "--data", data)[0] == 2
    assert _run(capsys, "leak", "--func", f"{sample}:clean_signal", "--data", tmp_path / "none.csv")[0] == 2


def test_fills_command(make_bars, tmp_path, capsys):
    bars = make_bars()
    bars.to_csv(tmp_path / "bars.csv")
    trades = tmp_path / "trades.csv"
    row = bars.iloc[5]
    trades.write_text(f"time,side,price,qty\n{bars.index[5].date()},buy,{row['close']},1\n")
    args = ("fills", "--trades", trades, "--bars", tmp_path / "bars.csv")
    code, out, _ = _run(capsys, *args)
    assert code == 0 and "No problem found in 1 trade" in out
    trades.write_text(f"time,side,price,qty\n{bars.index[5].date()},buy,{row['high'] * 2},1\n")
    code, out, _ = _run(capsys, *args)
    assert code == 1 and "price_outside_bar" in out


def test_script_runs_from_any_folder(skill_dir, tmp_path):
    done = subprocess.run([sys.executable, str(skill_dir / "scripts" / "tl.py"), "--help"], cwd=tmp_path,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "gate" in done.stdout


@pytest.mark.parametrize("name, code, verdict", [("noise_sweep", 1, "FAIL"), ("planted_edge", 0, "PASS")])
def test_examples(skill_dir, tmp_path, name, code, verdict):
    done = subprocess.run([sys.executable, str(skill_dir / "examples" / f"{name}.py"), str(tmp_path)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == code, done.stderr
    assert f"Verdict: {verdict}\n" in done.stdout
    if name == "noise_sweep":
        assert done.stdout.startswith("This result was picked from 200 distinct backtests")


def test_leak_command_sorts_newest_first_files(make_bars, tmp_path, capsys):
    source = tmp_path / "signals.py"
    source.write_text(
        "def leak(b):\n    s = b.sort_index()\n    return s['close'].shift(-1).reindex(b.index)\n"
        "def clean(b):\n    s = b.sort_index()\n    return s['close'].rolling(5).mean().reindex(b.index)\n")
    data = tmp_path / "bars.csv"
    make_bars()[::-1].to_csv(data)
    code, out, _ = _run(capsys, "leak", "--func", f"{source}:leak", "--data", data)
    assert code == 1 and "sorted oldest first" in out
    code, out, _ = _run(capsys, "leak", "--func", f"{source}:clean", "--data", data)
    assert code == 0 and "sorted oldest first" in out
    make_bars().to_csv(data)
    assert "sorted" not in _run(capsys, "leak", "--func", f"{source}:clean", "--data", data)[1]


def test_leak_command_reads_two_utc_offsets(skill_dir, make_bars, tmp_path, capsys):
    index = pd.date_range("2024-03-08 09:00", periods=300, freq="30min", tz="America/New_York", name="time")
    make_bars().set_axis(pd.Index([t.isoformat() for t in index], name="time")).to_csv(tmp_path / "bars.csv")
    sample = skill_dir / "examples" / "sample.py"
    code, out, err = _run(capsys, "leak", "--func", f"{sample}:clean_signal", "--data", tmp_path / "bars.csv")
    assert code == 0 and "sorted" not in out, err


@pytest.mark.parametrize("text, message", [("", "is empty"), ("time,side,price,qty\n", "no rows")])
def test_empty_trades_file_is_a_usage_error(make_bars, tmp_path, capsys, text, message):
    make_bars().to_csv(tmp_path / "bars.csv")
    (tmp_path / "trades.csv").write_text(text)
    code, _, err = _run(capsys, "fills", "--trades", tmp_path / "trades.csv", "--bars", tmp_path / "bars.csv")
    assert code == 2 and "trades" in err and message in err


def test_best_is_the_default_and_excludes_trial(ledger, capsys):
    args = ("gate", "--ledger", ledger.path, "--study", "demo")
    assert "Trial: seq 1," in _run(capsys, *args)[1]
    assert "Trial: seq 1," in _run(capsys, *args, "--best")[1]
    with pytest.raises(SystemExit) as stop:
        _run(capsys, *args, "--best", "--trial", 2)
    assert stop.value.code == 2


def test_list_separates_holdout_reads_from_refused_calls(open_study, make_returns, capsys):
    study = open_study(holdout_start="2021-01-01")
    with pytest.raises(ValueError):
        study.holdout(lambda: make_returns(1, 20))
    study.holdout(lambda: make_returns(1))
    out = _run(capsys, "list", "--ledger", study.ledger.path)[1]
    assert "holdout read 1 time(s)" in out and "1 holdout call(s) refused" in out


def test_error_rate_script_prints_its_repetitions(skill_dir):
    done = subprocess.run([sys.executable, str(skill_dir / "examples" / "error_rates.py"), "--studies", "20"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    rows = [line for line in done.stdout.splitlines() if line.startswith("  ") and line.endswith("%")]
    assert "20 studies per row" in done.stdout and len(rows) == 12
