"""Read times that may state a UTC offset."""
from __future__ import annotations

import pandas as pd

# an offset counts only after a time of day, so that the "-04" of 2025-03-04 is not taken for one
_OFFSET = r"[T ]\d{1,2}(?::?\d{2}.*?)?(\s*(?:[Zz]|[+-]\d{2}(?::?\d{2})?))$"


def _offsets(text: pd.Series) -> pd.Series:
    """The offset at the end of each text; either every row has one or none."""
    found = text.str.extract(_OFFSET, expand=False)
    if found.notna().any() and found.isna().any():
        raise ValueError("some times state a UTC offset and others do not")
    return found


def parse_times(values: pd.Series) -> pd.Series:
    """Read ISO 8601 times. Whole numbers such as 20250303 are read as dates, never as seconds since 1970.

    Times with several UTC offsets, as in files that cross a clock change, are moved to UTC.
    """
    if pd.api.types.is_datetime64_any_dtype(values):
        return values
    text = values.astype(str) if pd.api.types.is_integer_dtype(values) else values
    several = _offsets(values.dropna().astype(str)).nunique() > 1
    parsed = pd.to_datetime(text, format="ISO8601", utc=several)
    if not pd.api.types.is_datetime64_any_dtype(parsed):
        raise ValueError("mixed or unknown time format")
    return parsed


def local_and_stored(index: pd.Index) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """The clock time of each row where it was recorded, and the time to store, both without a zone.

    Calendar days keep their date. Other times with a zone are stored in UTC, where no hour happens twice.
    """
    if not isinstance(index, pd.DatetimeIndex):
        text = pd.Series(index.astype(str), index=range(len(index)))
        offsets = _offsets(text)
        if offsets.nunique() < 2:
            return local_and_stored(pd.DatetimeIndex(pd.to_datetime(index)))
        bare = [row.removesuffix(offset) for row, offset in zip(text, offsets, strict=True)]
        local = pd.DatetimeIndex(pd.to_datetime(bare, format="ISO8601"))
        utc = pd.DatetimeIndex(pd.to_datetime(text, format="ISO8601", utc=True))
    elif index.tz is None:
        return index, index
    else:
        local, utc = index.tz_localize(None), index.tz_convert("UTC")
    return local, local if (local == local.normalize()).all() else utc.tz_localize(None)
