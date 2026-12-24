import gzip
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import pandas as pd
import pytest

from trial_ledger.ledger import ZERO_HASH, Ledger, LedgerError, canonical_json, to_jsonable, verify


def _append_many(args):
    path, worker = args
    for i in range(5):
        Ledger(path).append("trial", "s", {"worker": worker, "i": i})


@pytest.fixture
def filled(open_study, make_returns):
    study = open_study()
    for seed in range(4):
        study.trial(lambda seed: make_returns(seed))(seed)
    return study.ledger


def _lines(ledger):
    return ledger.path.read_text(encoding="utf-8").split("\n")[:-1]


def _rewrite(ledger, lines):
    ledger.path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_record_format_and_chain(tmp_path):
    ledger = Ledger(tmp_path / "a" / "ledger.jsonl")
    first = ledger.append("open", "s", {"hypothesis": "動能"})
    second = ledger.append("trial", "s", {"b": 1, "a": 2})
    assert (first["seq"], first["prev"]) == (0, ZERO_HASH)
    assert (second["seq"], second["prev"]) == (1, first["hash"])
    body = {k: v for k, v in second.items() if k != "hash"}
    expected = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert second["hash"] == hashlib.sha256(expected.encode("utf-8")).hexdigest()
    assert _lines(ledger)[1] == canonical_json(second)
    assert "動能" in _lines(ledger)[0]
    assert set(first) == {"seq", "ts", "kind", "study", "data", "prev", "hash"}
    assert first["ts"].endswith("+00:00")
    assert ledger.head() == second["hash"]
    assert verify(ledger.path) == []


def test_line_separator_characters_do_not_split_records(tmp_path):
    ledger = Ledger(tmp_path / "l.jsonl")
    ledger.append("trial", "s", {"note": "a\u2028b\u0085c"})
    ledger.append("trial", "s", {})
    assert len(ledger.records()) == 2
    assert verify(ledger.path) == []


def test_unknown_kind_is_refused(tmp_path):
    with pytest.raises(LedgerError, match="kind"):
        Ledger(tmp_path / "l.jsonl").append("note", "s", {})


def test_clean_ledger_verifies(filled):
    assert verify(filled.path) == []
    assert verify(filled.path, expect_head=filled.head()) == []


def test_edited_line_is_detected(filled):
    lines = _lines(filled)
    _rewrite(filled, [lines[0], lines[1].replace('"seed":0', '"seed":7'), *lines[2:]])
    assert any("line 2" in p and "edited" in p for p in verify(filled.path))


def test_edited_line_with_recomputed_hash_breaks_the_chain(filled):
    lines = _lines(filled)
    record = json.loads(lines[1])
    body = {**{k: v for k, v in record.items() if k != "hash"}, "study": "other"}
    forged = {**body, "hash": hashlib.sha256(canonical_json(body).encode()).hexdigest()}
    _rewrite(filled, [lines[0], canonical_json(forged), *lines[2:]])
    assert any("line 3" in p and "previous" in p for p in verify(filled.path))


def test_deleted_middle_line_is_detected(filled):
    lines = _lines(filled)
    _rewrite(filled, lines[:2] + lines[3:])
    assert any("line 3" in p for p in verify(filled.path))


def test_edited_returns_file_is_detected(filled):
    target = filled.path.parent / "returns" / "2.csv.gz"
    text = gzip.decompress(target.read_bytes()).decode()
    rows = text.split("\n")
    rows[1] = rows[1].split(",")[0] + ",0.5"
    target.write_bytes(gzip.compress("\n".join(rows).encode()))
    assert any("returns/2.csv.gz" in p and "edited" in p for p in verify(filled.path))


def test_missing_and_corrupt_returns_files_are_detected(filled):
    folder = filled.path.parent / "returns"
    (folder / "1.csv.gz").unlink()
    (folder / "2.csv.gz").write_bytes(b"not gzip")
    problems = "\n".join(verify(filled.path))
    assert "returns/1.csv.gz is missing" in problems
    assert "returns/2.csv.gz cannot be read" in problems


def test_rewritten_sharpe_with_valid_chain_is_detected(tmp_path, make_returns):
    ledger = Ledger(tmp_path / "l.jsonl")
    frame = make_returns(1).to_frame("ret")
    ledger.append("trial", "s", {"sharpe": 9.9, "n_obs": 600, "error": None}, returns=frame)
    assert any("Sharpe" in p for p in verify(ledger.path))


def test_returns_path_outside_the_folder_is_refused(tmp_path):
    ledger = Ledger(tmp_path / "l.jsonl")
    ledger.append("trial", "s", {"returns_file": "../secret.csv.gz", "returns_sha256": "0" * 64})
    assert any("unexpected returns path" in p for p in verify(ledger.path))
    with pytest.raises(LedgerError, match="unexpected returns path"):
        ledger.read_returns(ledger.records()[0])


def test_cut_tail_is_invisible_to_the_chain_but_not_to_expect_head(filled):
    head = filled.head()
    _rewrite(filled, _lines(filled)[:-1])
    (filled.path.parent / "returns" / "4.csv.gz").unlink()
    assert verify(filled.path) == []
    assert any("head" in p for p in verify(filled.path, expect_head=head))


def test_cut_tail_leaves_an_orphan_returns_file(filled):
    _rewrite(filled, _lines(filled)[:-1])
    assert any("returns/4.csv.gz" in p and "no ledger line" in p for p in verify(filled.path))


def test_expect_head_says_when_lines_were_only_added(filled):
    old = filled.head()
    filled.append("verdict", "demo", {})
    assert any("1 line(s) were added after it" in p for p in verify(filled.path, expect_head=old))


def test_garbage_and_missing_ledgers(filled, tmp_path):
    assert "not found" in verify(tmp_path / "none.jsonl")[0]
    filled.path.write_text(filled.path.read_text() + "{broken\n")
    assert any("not valid JSON" in p for p in verify(filled.path))
    with pytest.raises(LedgerError, match="verify"):
        filled.append("trial", "demo", {})


def test_unfinished_and_reformatted_lines(filled):
    lines = _lines(filled)
    _rewrite(filled, [lines[0].replace('"seq":0', '"seq": 0'), *lines[1:]])
    assert any("canonical" in p for p in verify(filled.path))
    filled.path.write_text("\n".join(lines))
    assert any("incomplete" in p for p in verify(filled.path))


def test_append_refuses_to_extend_an_edited_tail(filled):
    lines = _lines(filled)
    _rewrite(filled, [*lines[:-1], lines[-1].replace('"seed":3', '"seed":9')])
    with pytest.raises(LedgerError, match="verify"):
        filled.append("trial", "demo", {})


def test_two_ledgers_cannot_share_a_returns_folder(filled, make_returns):
    other = Ledger(filled.path.with_name("other.jsonl"))
    other.append("open", "x", {})
    with pytest.raises(LedgerError, match="already exists"):
        other.append("trial", "x", {}, returns=make_returns(99).to_frame("ret"))


def test_returns_round_trip_exactly(tmp_path, make_returns):
    ledger = Ledger(tmp_path / "l.jsonl")
    frame = pd.DataFrame({"ret": make_returns(3), "turnover": make_returns(4).abs()})
    before = frame.copy()
    record = ledger.append("trial", "s", {}, returns=frame)
    assert record["data"]["returns_file"] == "returns/0.csv.gz"
    loaded = ledger.read_returns(record)
    pd.testing.assert_frame_equal(loaded, frame, check_names=False, check_freq=False, check_index_type=False)
    pd.testing.assert_frame_equal(frame, before)


def test_parallel_appends_keep_the_chain(tmp_path):
    path = tmp_path / "l.jsonl"
    with ProcessPoolExecutor(3) as pool:
        list(pool.map(_append_many, [(path, w) for w in range(3)]))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(_append_many, [(path, w) for w in range(4)]))
    assert len(Ledger(path).records()) == 35
    assert verify(path) == []


def test_to_jsonable_handles_common_parameter_types():
    import datetime as dt

    import numpy as np

    frame = pd.DataFrame({"a": [1, 2]})
    value = to_jsonable(
        {"i": np.int64(3), "f": np.float64(0.5), "b": np.bool_(True), "t": (1, 2), "s": {2, 1}, "nan": float("nan"),
         "d": dt.date(2024, 1, 2), "frame": frame, "arr": np.arange(3), "fn": max, "obj": object(), 5: None}
    )
    assert value["i"] == 3 and value["f"] == 0.5 and value["b"] is True
    assert value["t"] == [1, 2] and value["s"] == [1, 2] and value["nan"] == "nan"
    assert value["d"] == "2024-01-02" and value["5"] is None
    assert value["frame"].startswith("DataFrame(2, 1) sha256:")
    assert value["arr"].startswith("ndarray(3,) sha256:")
    assert " at 0x" not in value["obj"]
    canonical_json(value)


def test_windows_line_endings_are_accepted(filled):
    head = filled.head()
    raw = filled.path.read_bytes()
    filled.path.write_bytes(raw.replace(b"\n", b"\r\n"))
    assert verify(filled.path, expect_head=head) == [] and filled.head() == head
    filled.append("verdict", "demo", {})
    assert verify(filled.path) == []
    filled.path.write_bytes(raw.replace(b"\n", b"\r\r\n"))
    assert any("canonical" in p for p in verify(filled.path))


def test_a_returns_file_left_by_a_crash_does_not_block_later_trials(filled, make_returns):
    same, other = make_returns(50).to_frame("ret"), make_returns(51).to_frame("ret")
    filled._store_returns(5, same)
    assert any("returns/5.csv.gz has no ledger line" in p for p in verify(filled.path))
    record = filled.append("trial", "demo", {}, returns=same)
    assert record["seq"] == 5 and "replaced_returns_sha256" not in record["data"]
    left = filled._store_returns(6, same)
    record = filled.append("trial", "demo", {}, returns=other)
    assert record["data"]["replaced_returns_sha256"] == left["returns_sha256"] != record["data"]["returns_sha256"]
    (filled.path.parent / "returns" / "7.csv.gz").write_bytes(b"not gzip")
    filled.append("trial", "demo", {}, returns=other)
    assert verify(filled.path) == []


def test_several_unexplained_returns_files_are_not_overwritten(filled, make_returns):
    _rewrite(filled, _lines(filled)[:-2])
    with pytest.raises(LedgerError, match="already exists"):
        filled.append("trial", "demo", {}, returns=make_returns(9).to_frame("ret"))
    assert (filled.path.parent / "returns" / "3.csv.gz").is_file()


def test_a_neighbour_ledger_with_any_name_keeps_its_returns(tmp_path, make_returns):
    frame = make_returns(1).to_frame("ret")
    Ledger(tmp_path / "first.log").append("trial", "s", {}, returns=frame)
    with pytest.raises(LedgerError, match="already exists"):
        Ledger(tmp_path / "second.log").append("trial", "s", {}, returns=frame)
