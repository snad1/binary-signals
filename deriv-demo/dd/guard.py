"""Hard-coded DEMO-account guard. No config flag can disable this."""
DEMO_ACCOUNT_ID = "DOT95309700"
REAL_ACCOUNT_ID = "ROT92986998"  # must NEVER be used


class GuardError(Exception):
    pass


def assert_demo(loginid, account_type, ws_url=None):
    """Raise GuardError unless every check proves we are on the DEMO account."""
    if loginid != DEMO_ACCOUNT_ID:
        raise GuardError(f"connected loginid {loginid!r} != {DEMO_ACCOUNT_ID}")
    if loginid == REAL_ACCOUNT_ID or str(loginid).upper().startswith("ROT"):
        raise GuardError("real account loginid")
    if account_type != "demo":
        raise GuardError(f"REST account_type {account_type!r} != 'demo'")
    if ws_url is not None and not ws_url.split("?")[0].endswith("/ws/demo"):
        raise GuardError("websocket is not the /ws/demo gateway")
    return True
