"""Taiwan market rules, versioned by date. Sources and wording: references/taiwan-rules.md.

A date for which no official page was found raises RuleNotConfirmed instead of returning a guess.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

CHECKED_ON = date(2026, 12, 24)
_TWSE_RULES = "https://twse-regulation.twse.com.tw/TW/law/DOC01.aspx?FLCODE=FL007304&FLNO="
_TAX_LAW = "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078"


class RuleNotConfirmed(LookupError):
    """No official source was found for this rule on this date."""


@dataclass(frozen=True)
class Rule:
    """One value with the dates it applies to and the official page it was read from."""

    value: object
    start: date
    source: str
    end: date | None = None

    def covers(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)


@dataclass(frozen=True)
class Limits:
    up: Decimal
    down: Decimal


def _ticks(*rows: tuple[str | None, str]) -> tuple[tuple[Decimal | None, Decimal], ...]:
    return tuple((None if below is None else Decimal(below), Decimal(tick)) for below, tick in rows)


_LOWER_BANDS = (("10", "0.01"), ("50", "0.05"), ("100", "0.1"), ("500", "0.5"))
STOCK_TICKS = (
    Rule(_ticks(*_LOWER_BANDS, ("1000", "1"), (None, "5")), date(2005, 3, 1),
         "https://www.twse.com.tw/downloads/zh/trading/introduce/introduce004.pdf", date(2027, 7, 4)),
    Rule(_ticks(*_LOWER_BANDS, (None, "1")), date(2027, 7, 5), _TWSE_RULES + "62"),
)
DAILY_LIMIT = (Rule(Decimal("0.10"), date(2015, 6, 1), _TWSE_RULES + "63"),)
SELL_TAX = {
    "stock": (Rule(0.003, date(1993, 2, 1), _TAX_LAW),),
    "day_trade": (Rule(0.0015, date(2017, 4, 28), _TAX_LAW, date(2027, 12, 31)),),
    "stock_etf": (Rule(0.001, date(1993, 2, 1), "https://www.twse.com.tw/zh/products/securities/etf/overview/rules.html"),),
}
# Up to this rate no special notice is needed; since 2008-02-12 a broker may charge more after telling the client.
COMMISSION_REFERENCE = Rule(0.001425, date(2000, 7, 1), _TWSE_RULES + "94")
FUTURES_TAX = (Rule(0.00002, date(2019, 1, 1), "https://www.taifex.com.tw/cht/4/feeSchedules"),)
# New Taiwan dollars per index point; `start` is the listing date of the contract.
CONTRACT_MULTIPLIERS = {
    "TX": Rule(200, date(1998, 7, 21), "https://www.taifex.com.tw/cht/2/tX"),
    "MTX": Rule(50, date(2001, 4, 9), "https://www.taifex.com.tw/cht/2/mTX"),
    "TMF": Rule(10, date(2024, 7, 29), "https://www.taifex.com.tw/cht/2/tMF"),
}


def _lookup(name: str, rules: tuple[Rule, ...], day: date) -> object:
    for rule in rules:
        if rule.covers(day):
            return rule.value
    spans = "; ".join(f"{r.start} to {r.end or 'further notice'}" for r in rules)
    raise RuleNotConfirmed(f"{name}: no confirmed value for {day} (known: {spans})")


def _decimal(price: float | Decimal) -> Decimal:
    return price if isinstance(price, Decimal) else Decimal(str(round(float(price), 6)))


def tick_size(price: float | Decimal, day: date) -> Decimal:
    """Smallest price step for a common stock at this price on this day."""
    amount = _decimal(price)
    table = _lookup("stock tick", STOCK_TICKS, day)
    return next(tick for below, tick in table if below is None or amount < below)


def on_tick(price: float | Decimal, day: date) -> bool:
    return _decimal(price) % tick_size(price, day) == 0


def limit_prices(reference: float | Decimal, day: date) -> Limits:
    """Daily limit-up and limit-down prices, rounded inwards to the legal tick."""
    share = _lookup("daily price limit", DAILY_LIMIT, day)
    base = _decimal(reference)

    def rounded(price: Decimal, rounding: str) -> Decimal:
        tick = tick_size(price, day)
        return (price / tick).to_integral_value(rounding) * tick

    up, down = rounded(base * (1 + share), ROUND_FLOOR), rounded(base * (1 - share), ROUND_CEILING)
    step = tick_size(base, day)  # a limit smaller than one tick counts as one tick, never below one tick
    return Limits(up if up > base else base + step, down if down < base else max(base - step, step))


def sell_tax_rate(kind: str, day: date) -> float:
    """Securities transaction tax, paid by the seller: `stock`, `day_trade` or `stock_etf`."""
    if kind not in SELL_TAX:
        raise ValueError(f"kind must be one of {', '.join(SELL_TAX)}")
    return _lookup(f"sell tax ({kind})", SELL_TAX[kind], day)


def futures_tax_rate(day: date) -> float:
    """Futures transaction tax on the contract value for stock-index futures, paid by buyer and seller."""
    return _lookup("futures tax", FUTURES_TAX, day)
