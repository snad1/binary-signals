"""Buckets for the signal-features table and the rate row every split uses (Wilson 95% interval, small-n flag).

Nothing here draws a conclusion: a row is wins, n, rate, interval and the break-even at that row's own average
payout, and `small` is set when n is under MIN_N so the page can grey it out.
"""
import functools
import math
import re
from collections.abc import Iterable

from po_demo import mg

MIN_N = 30

FX = {"AUD", "CAD", "CHF", "CNH", "EUR", "GBP", "JPY", "NZD", "USD", "AED", "BHD", "CNY", "EGP", "HKD", "HUF", "IDR",
      "ILS", "INR", "JOD", "KES", "KWD", "LBP", "MAD", "MXN", "MYR", "NGN", "NOK", "OMR", "PHP", "PKR", "PLN", "QAR",
      "RUB", "SAR", "SEK", "SGD", "THB", "TND", "TRY", "UAH", "VND", "YER", "ZAR", "BRL", "ARS", "CLP", "COP", "DKK",
      "CZK", "BDT", "LKR", "TWD", "KRW", "DZD"}
CRYPTO = {"BTC", "ETH", "LTC", "XRP", "ADA", "TON", "DOGE", "SOL", "BNB", "DOT", "LINK", "MATIC", "AVAX", "TRX", "BCH",
          "DASH", "XLM", "ATOM", "SHIB", "UNI", "NEAR", "APT", "ARB", "OP", "PEPE", "TRUMP", "XMR", "ETC", "FIL"}
COMMODITIES = {"XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER", "BRENT", "UKBRENT", "USCRUDE", "WTI", "CRUDE", "OIL",
               "NATGAS", "NGAS", "COPPER", "PLATINUM", "PALLADIUM"}
INDICES = {"SP500", "SPX", "US500", "NASDAQ", "NAS100", "US100", "DJI", "DJ30", "US30", "DAX", "GER30", "GER40",
           "D30EUR", "FTSE", "UK100", "100GBP", "CAC40", "F40EUR", "NIKKEI", "JPN225", "JP225", "225JPY", "AUS200",
           "200AUD", "HSI", "HK33", "E35EUR", "E50EUR", "STOXX50", "VIX"}

ASSET_CLASSES = {"forex_otc": "Forex OTC", "forex": "Forex", "crypto": "Crypto", "stocks": "Stocks",
                 "commodities": "Commodities", "indices": "Indices", "other": "Other"}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
PAYOUT_BUCKETS = ((0, 70, "under 70%"), (70, 75, "70-74%"), (75, 80, "75-79%"), (80, 85, "80-84%"),
                  (85, 90, "85-89%"), (90, 1000, "90% and up"))
ACCURACY_BUCKETS = ((0, 80, "under 80%"), (80, 85, "80-84%"), (85, 90, "85-89%"), (90, 1000, "90% and up"))
LEAD_BUCKETS = ((None, 60, "under 1 min"), (60, 120, "1-2 min"), (120, 300, "2-5 min"), (300, 900, "5-15 min"),
                (900, None, "15 min and more"))

_OTC = re.compile(r"(?:_|\b)OTC\b")


@functools.lru_cache(maxsize=4096)
def asset_class(asset: str | None) -> str:
    """Rough class of a Pocket Option asset name ('EURUSD_otc', 'BTCUSD', '#AAPL_otc', 'UKBrent_otc', 'TON-USD_otc')."""
    raw = str(asset or "").upper()
    otc = bool(_OTC.search(raw))
    core = _OTC.sub("", raw)
    if core.startswith("#"):
        return "stocks"
    letters = re.sub(r"[^A-Z0-9]", "", core)
    if not letters:
        return "other"
    parts = [p for p in re.split(r"[^A-Z0-9]+", core) if p]
    if any(p in CRYPTO for p in parts) or any(letters.startswith(c) and letters[len(c):] in ("USD", "USDT", "")
                                              for c in CRYPTO):
        return "crypto"
    if letters in COMMODITIES or any(letters.startswith(c) for c in ("XAU", "XAG", "XPT", "XPD")) or any(
            c in letters for c in ("BRENT", "CRUDE", "NATGAS", "WTI")):
        return "commodities"
    if letters in INDICES or any(i == letters or letters.startswith(i) for i in ("SP500", "NASDAQ", "US100", "US500")):
        return "indices"
    if len(letters) == 6 and letters[:3] in FX and letters[3:] in FX:
        return "forex_otc" if otc else "forex"
    return "stocks" if otc or letters.isalpha() else "other"


def bucket(value: float | None, buckets: Iterable[tuple], missing: str = "unknown") -> str:
    """Label of the [low, high) bucket holding value; None bounds are open."""
    if value is None:
        return missing
    for lo, hi, label in buckets:
        if (lo is None or value >= lo) and (hi is None or value < hi):
            return label
    return missing


def bucket_order(buckets: Iterable[tuple]) -> list[str]:
    return [b[2] for b in buckets]


def rate_row(key: str, label: str, wins: int, n: int, payouts: list[float] | None = None) -> dict:
    """One split: wins of n with a 95% Wilson interval, the break-even at the row's average payout, small-n flag."""
    p, lo, hi = mg.wilson(wins, n)
    ratio = math.fsum(payouts) / len(payouts) / 100.0 if payouts else None
    return {"key": key, "label": label, "wins": wins, "n": n, "rate": p if n else None,
            "ci_low": lo if n else None, "ci_high": hi if n else None,
            "break_even": mg.break_even(ratio) if ratio else None, "small": n < MIN_N}
