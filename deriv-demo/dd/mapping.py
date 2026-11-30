"""Pocket Option pair -> Deriv forex symbol. Only direct (same base/quote) pairs map."""
import re

# Deriv forex symbols seen in active_symbols (2026-11-28). Refreshed live by the bot.
DERIV_FX = {
    "frxAUDCAD", "frxAUDCHF", "frxAUDJPY", "frxAUDNZD", "frxAUDUSD", "frxEURAUD", "frxEURCAD",
    "frxEURCHF", "frxEURGBP", "frxEURJPY", "frxEURNZD", "frxEURUSD", "frxGBPAUD", "frxGBPCAD",
    "frxGBPCHF", "frxGBPJPY", "frxGBPNZD", "frxGBPUSD", "frxNZDJPY", "frxNZDUSD", "frxUSDCAD",
    "frxUSDCHF", "frxUSDJPY", "frxUSDMXN", "frxUSDPLN",
}


def normalize(asset):
    s = re.sub(r"\bOTC\b", "", str(asset).upper())
    s = re.sub(r"[^A-Z]", "", s)
    return s if len(s) == 6 else None


def to_deriv(asset, available=None):
    avail = available if available else DERIV_FX
    n = normalize(asset)
    if not n:
        return None
    sym = "frx" + n
    return sym if sym in avail else None
