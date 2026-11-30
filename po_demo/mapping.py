"""Recorder asset -> Pocket Option asset code.

The recorder marks broker OTC signals with source='otc'; those map to '<PAIR>_otc', everything else
to the plain real-market code. A code only counts if the live updateAssets list has it.
"""
import re

# Fallback list from the library's constants.py, used only before the live asset list arrives.
KNOWN = frozenset({
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
    "EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "USDCHF_otc", "USDCAD_otc", "AUDUSD_otc", "AUDNZD_otc",
    "AUDCAD_otc", "AUDCHF_otc", "AUDJPY_otc", "CADCHF_otc", "CADJPY_otc", "CHFJPY_otc", "EURCHF_otc",
    "EURGBP_otc", "EURJPY_otc", "EURNZD_otc", "GBPAUD_otc", "GBPJPY_otc", "NZDJPY_otc", "NZDUSD_otc",
    "XAUUSD", "XAUUSD_otc", "XAGUSD", "XAGUSD_otc", "BTCUSD", "ETHUSD",
    "EURRUB_otc", "USDRUB_otc", "EURHUF_otc", "CHFNOK_otc",
})


def po_code(asset, source):
    """Candidate PO code for a recorder asset ('USD/BRL', 'USDBRL', 'UKBRENT', '#AAPL') and source.

    Not limited to currency pairs: commodities and stocks ('UKBrent_otc', '#AAPL_otc') are matched
    case-insensitively against the live asset list, so the recorder's upper-casing does not matter.
    """
    a = re.sub(r"(?:_|\b)OTC\b", "", str(asset or "").upper())
    a = re.sub(r"[^A-Z0-9#]", "", a)
    if len(a) < 3:
        return None
    return a + "_otc" if source == "otc" else a


def _norm(code):
    """Compare codes without case or separators: 'TON-USD_otc', 'tonusd_OTC' and 'TONUSD_otc' are one asset."""
    return re.sub(r"[^A-Z0-9#]", "", str(code).upper())


def map_signal(asset, source, available=None):
    """PO code present in available (ignoring case and separators), else None (counted as no_equivalent)."""
    code = po_code(asset, source)
    if code is None:
        return None
    avail = available if available else KNOWN
    by_norm = {}
    for k in avail:
        by_norm.setdefault(_norm(k), k)
    return by_norm.get(_norm(code))
