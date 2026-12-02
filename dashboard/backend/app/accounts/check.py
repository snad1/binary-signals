"""Connect-only check of a DEMO session with the bot's own client (`po_demo.client.POClient`, verified TLS).

It logs in, waits for successauth and a balance event carrying isDemo 1, reads the balance and disconnects. It
can never send an order: `ConnectOnlyGuard` refuses any order frame before it reaches the socket, on top of the
bot's demo guard, and nothing here calls `place_order`.
"""
import asyncio
import contextlib
import logging
from dataclasses import dataclass

from po_demo.client import AuthRefused, POClient
from po_demo.guard import ORDER_EVENTS, DemoGuard, GuardError

log = logging.getLogger(__name__)


class ConnectOnlyGuard(DemoGuard):
    """The bot's DemoGuard without the HALT file (a failed dashboard check must not stop the live bot), plus a
    hard refusal of every order frame whatever its isDemo flag."""

    def __init__(self) -> None:
        super().__init__(halt_path="")
        self.balance_is_demo: bool | None = None

    def halt(self, reason: str) -> None:
        raise GuardError(reason)

    def check_incoming(self, event, payload) -> None:
        if "balance" in str(event).lower() and isinstance(payload, dict) and "isDemo" in payload:
            self.balance_is_demo = payload.get("isDemo") == 1 and not isinstance(payload.get("isDemo"), bool)
        super().check_incoming(event, payload)

    def check_outgoing(self, frame: str) -> None:
        if any(e in frame for e in ORDER_EVENTS):
            raise GuardError("refusing to send an order frame during a connection test")
        super().check_outgoing(frame)


@dataclass
class CheckResult:
    ok: bool
    balance: float | None = None
    is_demo: bool | None = None
    error: str | None = None


async def run_check(frame: str, urls: list[str], timeout: float, connect=None) -> CheckResult:
    """Connect, prove demo, read the balance, disconnect. Every failure becomes a plain `error`; never raises."""
    guard = ConnectOnlyGuard()
    try:
        client = POClient(frame, guard, urls, connect=connect, ready_timeout=timeout, idle_timeout=timeout)
    except GuardError as e:
        return CheckResult(False, error=_guard_text(str(e)))
    try:
        await asyncio.wait_for(client.connect_once(), timeout)
        return CheckResult(True, balance=client.balance, is_demo=True)
    except GuardError as e:
        return CheckResult(False, is_demo=guard.balance_is_demo, error=_guard_text(str(e)))
    except AuthRefused:
        return CheckResult(False, error="Pocket Option refused this session. Paste a fresh session frame.")
    except TimeoutError:
        return CheckResult(False, error=f"No answer from Pocket Option within {timeout:g} s.")
    except ConnectionError:
        return CheckResult(False, error="No socket URL answered.")
    except Exception as e:  # noqa: BLE001 - the result is shown to the user; nothing may escape with the frame
        log.warning("connection test failed: %s", type(e).__name__)
        return CheckResult(False, error="The connection test failed unexpectedly.")
    finally:
        with contextlib.suppress(Exception):
            await client.drop()


def _guard_text(reason: str) -> str:
    if "not a Pocket Option demo host" in reason:
        return "A socket URL is not a known Pocket Option demo host; the test only connects to demo hosts."
    if "isDemo" in reason:
        return "Pocket Option did not confirm a demo account (isDemo was not 1). Disconnected; nothing was sent."
    if "order frame" in reason:
        return "Stopped: the test tried to send an order frame."
    return "The demo safety check stopped the test."
