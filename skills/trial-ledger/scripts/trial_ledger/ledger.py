"""Append-only, hash-chained log of backtests (JSON Lines) and the returns files stored next to it."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import time
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .stats import moments

ZERO_HASH = "0" * 64
KINDS = ("open", "trial", "holdout", "verdict")
FIELDS = {"seq", "ts", "kind", "study", "data", "prev", "hash"}
RETURNS_DIR = "returns"
_RETURNS_NAME = re.compile(r"\d+\.csv\.gz")
_ADVICE = "run `tl.py verify` to see the problems"


class LedgerError(Exception):
    """The ledger cannot be read or extended safely."""


# ---------------------------------------------------------------- canonical form

def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _record_hash(record: Mapping) -> str:
    return _sha256(canonical_json({k: v for k, v in record.items() if k != "hash"}).encode("utf-8"))


def _table_bytes(value: pd.DataFrame | pd.Series) -> bytes:
    try:
        return pd.util.hash_pandas_object(value).to_numpy().tobytes()
    except (TypeError, ValueError, NotImplementedError):  # cells such as lists cannot be hashed
        return repr((value.index.tolist(), value.to_numpy().tolist())).encode("utf-8", "replace")


def _data_label(value) -> str:
    """A short stable name for tables and arrays passed as parameters."""
    if isinstance(value, np.ndarray):
        raw = repr(value.tolist()).encode("utf-8", "replace") if value.dtype == object else value.tobytes()
    else:
        names = repr(list(value.columns) if isinstance(value, pd.DataFrame) else value.name)
        raw = names.encode("utf-8", "replace") + _table_bytes(value)
    return f"{type(value).__name__}{value.shape} sha256:{_sha256(raw)[:16]}"


def to_jsonable(value):
    """Turn parameters into plain JSON values without touching the original."""
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((to_jsonable(v) for v in value), key=canonical_json)
    if isinstance(value, (pd.DataFrame, pd.Series, np.ndarray)):
        return _data_label(value)
    return to_jsonable(re.sub(r" at 0x[0-9a-fA-F]+", "", repr(value)))


# ---------------------------------------------------------------- returns files

def _encode_returns(frame: pd.DataFrame) -> bytes:
    """CSV text with floats written so that they read back exactly."""
    columns = [frame[c].astype(float).tolist() for c in frame.columns]
    rows = zip((stamp.isoformat() for stamp in frame.index), *columns, strict=True)
    lines = [",".join(["date", *frame.columns])]
    lines += [",".join([stamp.removesuffix("T00:00:00"), *map(repr, numbers)]) for stamp, *numbers in rows]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _decode_returns(raw: bytes) -> pd.DataFrame:
    header, *rows = [line.split(",") for line in raw.decode("utf-8").splitlines()]
    index = pd.DatetimeIndex(pd.to_datetime([row[0] for row in rows], format="ISO8601"), name="date")
    return pd.DataFrame([[float(cell) for cell in row[1:]] for row in rows], columns=header[1:], index=index)


def _returns_path(ledger_path: Path, record: Mapping) -> Path:
    name = record["data"].get("returns_file")
    if name != f"{RETURNS_DIR}/{record['seq']}.csv.gz":
        raise LedgerError(f"unexpected returns path {name!r} in seq {record['seq']}")
    return ledger_path.parent / RETURNS_DIR / f"{record['seq']}.csv.gz"


def _stored_names(ledger_path: Path) -> set[str]:
    return {p.name for p in (ledger_path.parent / RETURNS_DIR).glob("*.csv.gz") if _RETURNS_NAME.fullmatch(p.name)}


def _content_hash(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return _sha256(gzip.decompress(raw))
    except (OSError, EOFError, zlib.error):
        return _sha256(raw)


# ---------------------------------------------------------------- locking

def _acquire(handle) -> Callable[[], None]:
    """Block until this process holds the lock; return the function that releases it."""
    if os.name == "nt":  # pragma: no cover - needs Windows
        import msvcrt

        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                time.sleep(0.02)
    import fcntl

    fcntl.flock(handle, fcntl.LOCK_EX)
    return lambda: fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def _lock(ledger_path: Path) -> Iterator[None]:
    with open(f"{ledger_path}.lock", "a+b") as handle:
        handle.seek(0)
        release = _acquire(handle)
        try:
            yield
        finally:
            handle.seek(0)
            release()


# ---------------------------------------------------------------- ledger

def _parse(raw: bytes) -> list[dict]:
    if raw and not raw.endswith(b"\n"):
        raise LedgerError(f"the last line of the ledger is incomplete; {_ADVICE}")
    try:
        records = [json.loads(line) for line in raw.decode("utf-8").split("\n")[:-1]]
    except ValueError as error:
        raise LedgerError(f"the ledger contains a line that is not valid JSON; {_ADVICE}") from error
    if not all(isinstance(r, dict) and set(r) == FIELDS and isinstance(r["data"], dict) for r in records):
        raise LedgerError(f"the ledger contains a line with unexpected fields; {_ADVICE}")
    return records


class Ledger:
    """A JSON Lines file in which every line carries the hash of the line before it."""

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)

    def records(self) -> list[dict]:
        return _parse(self.path.read_bytes()) if self.path.is_file() else []

    def head(self) -> str | None:
        records = self.records()
        return records[-1]["hash"] if records else None

    def append(self, kind: str, study: str, data: Mapping, returns: pd.DataFrame | None = None,
               skip_if: Callable[[list[dict]], bool] | None = None) -> dict | None:
        """Add one record under a file lock. `skip_if` sees the current records and can cancel the append."""
        if kind not in KINDS:
            raise LedgerError(f"unknown record kind {kind!r}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _lock(self.path):
            records = self.records()
            if skip_if is not None and skip_if(records):
                return None
            last = records[-1] if records else None
            if last is not None and _record_hash(last) != last["hash"]:
                raise LedgerError(f"the last line of the ledger was edited; {_ADVICE}")
            seq = last["seq"] + 1 if last else 0
            stored = {**data, **(self._store_returns(seq, returns) if returns is not None else {})}
            body = {"seq": seq, "ts": datetime.now(timezone.utc).isoformat(timespec="microseconds"), "kind": kind,
                    "study": study, "data": to_jsonable(stored), "prev": last["hash"] if last else ZERO_HASH}
            record = {**body, "hash": _record_hash(body)}
            with open(self.path, "ab") as handle:
                handle.write((canonical_json(record) + "\n").encode("utf-8"))
        return record

    def _store_returns(self, seq: int, returns: pd.DataFrame) -> dict:
        raw = _encode_returns(returns)
        target = self.path.parent / RETURNS_DIR / f"{seq}.csv.gz"
        target.parent.mkdir(exist_ok=True)
        stored = {"returns_file": f"{RETURNS_DIR}/{seq}.csv.gz", "returns_sha256": _sha256(raw)}
        if target.exists():
            if not self._left_by_a_crash(seq):
                raise LedgerError(
                    f"{target} already exists. Either another ledger uses this folder (give each ledger its own "
                    "folder) or lines were cut off this ledger. Nothing was overwritten.")
            old = _content_hash(target)
            if old == stored["returns_sha256"]:
                return stored
            stored = {**stored, "replaced_returns_sha256": old}
        partial = target.with_suffix(".tmp")
        partial.write_bytes(gzip.compress(raw, mtime=0))
        os.replace(partial, target)
        return stored

    def _left_by_a_crash(self, seq: int) -> bool:
        """A run killed before its line was written leaves one file, for the next line, that no ledger points to."""
        if any(int(name.split(".")[0]) > seq for name in _stored_names(self.path)):
            return False
        folder = self.path.parent
        ledgers = {p.with_suffix("") for p in folder.glob("*.lock")} | set(folder.glob("*.jsonl"))
        name = f"{RETURNS_DIR}/{seq}.csv.gz"
        return not any(record["data"].get("returns_file") == name for path in ledgers if path.is_file()
                       for record in readable_records(path))

    def read_returns(self, record: Mapping) -> pd.DataFrame:
        return _decode_returns(gzip.decompress(_returns_path(self.path, record).read_bytes()))


# ---------------------------------------------------------------- verification

def _check_line(number: int, line: str, prev: str) -> tuple[dict | None, list[str]]:
    where = f"line {number}"
    line = line.removesuffix("\r")  # git can check a file out with Windows line endings
    try:
        record = json.loads(line)
        canonical = canonical_json(record)
    except ValueError:
        return None, [f"{where} is not valid JSON"]
    if not isinstance(record, dict) or set(record) != FIELDS or not isinstance(record["data"], dict):
        return None, [f"{where} does not have the expected fields"]
    problems = []
    if line != canonical:
        problems.append(f"{where} is not in canonical form (it was rewritten by hand)")
    if _record_hash(record) != record["hash"]:
        problems.append(f"{where} was edited: its hash does not match its content")
    if record["prev"] != prev or record["seq"] != number - 1:
        problems.append(f"{where} does not follow the previous line (a line was edited, deleted, added or moved)")
    if record["kind"] not in KINDS:
        problems.append(f"{where} has the unknown kind {record['kind']!r}")
    return record, problems


def _check_returns(path: Path, record: dict) -> list[str]:
    data = record["data"]
    if data.get("returns_file") is None:
        return []
    try:
        target = _returns_path(path, record)
    except LedgerError as error:
        return [str(error)]
    name = data["returns_file"]
    if not target.is_file():
        return [f"{name} is missing"]
    try:
        raw = gzip.decompress(target.read_bytes())
        if _sha256(raw) != data.get("returns_sha256"):
            return [f"{name} was edited: its hash does not match the ledger"]
        actual = moments(_decode_returns(raw)["ret"])
    except (OSError, EOFError, ValueError, KeyError) as error:
        return [f"{name} cannot be read ({type(error).__name__})"]
    claimed = data.get("sharpe")
    if claimed is not None and not math.isclose(claimed, actual.sharpe, rel_tol=1e-6, abs_tol=1e-9):
        return [f"the Sharpe ratio logged in seq {record['seq']} does not match {name}"]
    return []


def _check_head(records: list[dict], expect_head: str) -> list[str]:
    hashes = [r["hash"] for r in records]
    if hashes and hashes[-1] == expect_head:
        return []
    if expect_head in hashes:
        added = len(hashes) - 1 - hashes.index(expect_head)
        return [f"the head hash differs from the expected one: {added} line(s) were added after it"]
    return ["the head hash differs from the expected one, which is not in this ledger: "
            "lines were cut off or the file was replaced"]


def verify(path: str | os.PathLike, expect_head: str | None = None) -> list[str]:
    """List every problem found; an empty list means the chain and the returns files are intact.

    The chain alone cannot show that the last lines were cut off or that the whole file was replaced.
    Compare the head hash with one kept elsewhere (`expect_head`) for that.
    """
    path = Path(path)
    if not path.is_file():
        return [f"ledger not found: {path}"]
    with _lock(path):
        raw = path.read_bytes()
        stored = _stored_names(path)
    lines = raw.decode("utf-8", "replace").split("\n")
    problems = [] if lines[-1] == "" else ["the last line is incomplete"]
    records, prev = [], ZERO_HASH
    for number, line in enumerate(lines if lines[-1] else lines[:-1], start=1):
        record, found = _check_line(number, line, prev)
        problems += found
        if record is not None:
            problems += _check_returns(path, record)
            records.append(record)
            prev = record["hash"]
    known = {f"{r['seq']}.csv.gz" for r in records}
    problems += [f"{RETURNS_DIR}/{name} has no ledger line (lines were removed, a run was killed while saving, or "
                 "another ledger uses this folder)"
                 for name in sorted(stored - known)]
    return problems + (_check_head(records, expect_head) if expect_head else [])


# ---------------------------------------------------------------- queries

def readable_records(path: Path) -> list[dict]:
    """Records that can still be parsed in a damaged ledger, for counting only."""
    records = []
    for line in path.read_bytes().decode("utf-8", "replace").split("\n"):
        try:
            record = json.loads(line)
            canonical_json(record)
        except ValueError:
            continue
        if isinstance(record, dict) and set(record) == FIELDS and isinstance(record["data"], dict):
            records.append(record)
    return records


def study_records(records: list[dict], study: str, kind: str) -> list[dict]:
    return [r for r in records if r["study"] == study and r["kind"] == kind]


def holdout_reads(records: list[dict], study: str) -> list[dict]:
    """Holdout calls that saw the data. A call whose result the tool refused is in the ledger with `read: false`."""
    return [r for r in study_records(records, study, "holdout") if r["data"].get("read", True)]


def distinct_trials(records: list[dict], study: str) -> list[dict]:
    """Successful trials of a study; the same parameters with the same returns count once (first run kept)."""
    seen: dict[tuple, dict] = {}
    for record in study_records(records, study, "trial"):
        data = record["data"]
        if data.get("error") is None:
            seen.setdefault((canonical_json(data.get("params")), data.get("returns_sha256")), record)
    return list(seen.values())
