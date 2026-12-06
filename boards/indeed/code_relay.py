"""Indeed's emailed sign-in code, read through the Apps Script relay.

The relay (scripts/indeed_code_relay/) runs inside the mailbox that receives
Indeed's codes. A POST {"secret", "since"} returns ONLY the 6-digit code of the
newest genuine Indeed sign-in email received after `since` (epoch ms), so this
process never holds a mail password. See INDEED.md "Automatic sign-in code".

Never logs the URL, the secret or the code. When the relay is not configured,
fails or finds nothing in time, the caller falls back to the Telegram prompt.
"""

import logging
import re
import time

import requests

from config import (
    INDEED_CODE_RELAY_SECRET,
    INDEED_CODE_RELAY_URL,
    INDEED_CODE_RELAY_WAIT_SECONDS,
)

logger = logging.getLogger(__name__)

_CODE = re.compile(r"\d{6}")
_POLL_SECONDS = 5           # one call takes ~2 s (measured 2026-12-06)
_CALL_TIMEOUT = 20
_MAX_TRANSPORT_ERRORS = 3   # in a row; a refusal stops at once


class RelayError(Exception):
    """The relay could not answer. `final` = retrying cannot help (refused)."""

    def __init__(self, reason: str, final: bool = False):
        super().__init__(reason)
        self.final = final


def enabled() -> bool:
    return bool(INDEED_CODE_RELAY_URL and INDEED_CODE_RELAY_SECRET)


def fetch_code(since_ms: int) -> str | None:
    """One relay call: the code, or None when no code email arrived yet."""
    try:
        resp = requests.post(
            INDEED_CODE_RELAY_URL,
            json={"secret": INDEED_CODE_RELAY_SECRET, "since": int(since_ms)},
            timeout=_CALL_TIMEOUT,
        )
    except requests.RequestException as e:
        raise RelayError(type(e).__name__) from None
    if resp.status_code != 200:
        raise RelayError(f"HTTP {resp.status_code}", final=resp.status_code in (401, 403, 404))
    try:
        answer = resp.json()
    except ValueError:
        # A Google sign-in page instead of JSON: the deployment is not "Anyone".
        raise RelayError("answer is not JSON (web app access?)", final=True) from None
    if not isinstance(answer, dict) or not answer.get("ok"):
        raise RelayError("refused (wrong secret or old deployment?)", final=True)
    code = answer.get("code")
    if code is None:
        return None
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        raise RelayError("unexpected answer shape", final=True)
    return code


def wait_for_code(since_ms: int, still_waiting=lambda: True) -> tuple[str, str]:
    """Ask every few seconds for up to INDEED_CODE_RELAY_WAIT_SECONDS.

    Returns (code, "") or ("", reason): the reason goes into the Telegram
    prompt so a broken relay is visible the first time it matters.
    """
    if not enabled():
        return "", ""
    started = time.monotonic()
    deadline = started + INDEED_CODE_RELAY_WAIT_SECONDS
    errors, last = 0, ""
    while time.monotonic() < deadline:
        if not still_waiting():
            return "", "the code field vanished"
        try:
            code = fetch_code(since_ms)
            errors = 0
            if code:
                logger.info(f"[indeed-login] Code from the mailbox relay after "
                            f"{time.monotonic() - started:.0f}s.")
                return code, ""
        except RelayError as e:
            errors, last = errors + 1, str(e)
            logger.warning(f"[indeed-login] Code relay: {last}")
            if e.final or errors >= _MAX_TRANSPORT_ERRORS:
                return "", f"the mailbox relay failed: {last}"
        time.sleep(_POLL_SECONDS)
    return "", f"no code email reached the mailbox relay within {INDEED_CODE_RELAY_WAIT_SECONDS}s"
