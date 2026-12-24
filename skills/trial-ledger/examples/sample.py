"""Two tiny signal functions for the look-ahead test. They are teaching examples, not trading ideas."""
import pandas as pd


def clean_signal(bars: pd.DataFrame) -> pd.Series:
    """Moving-average cross that uses only bars up to and including the current one."""
    fast = bars["close"].rolling(5).mean()
    slow = bars["close"].rolling(20).mean()
    return (fast > slow).astype(int)


def leaking_signal(bars: pd.DataFrame) -> pd.Series:
    """The classic mistake: shift(-1) reads tomorrow's close."""
    return (bars["close"].shift(-1) > bars["close"]).astype(int)
