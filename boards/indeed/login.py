"""Indeed login flow: email -> Continue -> emailed code -> verify.

Indeed is login-gated: anonymous sessions 403-redirect to
/account/login?branding=login-required&from=bot-detection-anonymous, and the
Cloudflare turnstile alone no longer gets a session through. This account
signs in with an emailed 6-digit code ("Sign in with a code instead" — no
password, no Google session in automation).

Automatic first (2026-12): when the mailbox relay is configured
(code_relay.py, scripts/indeed_code_relay/), the run reads the code it just
requested straight from the mailbox, no person involved. Only when that is not
configured, fails or finds nothing in time does the Telegram path below run.

Telegram-assisted: when logged out, the run emails itself a fresh code by
driving the form, alerts the failure channel with a prompt (ForceReply where
the chat allows it), and holds the browser open up to INDEED_CODE_WAIT_SECONDS
for the user to DM the code to the bot (a reply to the prompt is matched
first, any 6-digit message is accepted as fallback). Login is one-time — the
session persists in the profile volume; re-login only happens on expiry, with
a cooldown so a missed code doesn't spam Gmail with a fresh code every 6
minutes. The prompt names Indeed's `from=` reason: a bot check
(bot-detection-anonymous) is not necessarily an expired session.
"""

import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

from config import (
    INDEED_CODE_WAIT_SECONDS,
    INDEED_EMAIL,
    INDEED_LOGIN_URL,
    TELEGRAM_FAILURE_CHAT_ID,
)
from boards.indeed import code_relay
from core import board_budget, db, markup, telegram, timing
from core.human import human_wait, type_delay
from core.telegram import notify_failure

logger = logging.getLogger(__name__)

# URL fragments that mean "not logged in" after a navigation.
_LOGGED_OUT = re.compile(r"(secure\.indeed\.com/auth|/account/login)")
# Markers of a live logged-in homepage (verified against a real capture).
_LOGGED_IN_MARKERS = ('"isLoggedIn":true', "account/logout")
# Cloudflare interstitial markers (titles + body fragments). "Security Check"
# is Indeed's challenge-page title (distinct from "Just a moment"); only
# checked on auth pages, never on job content, so no false positives.
_CF_MARKERS = ("Just a moment", "Security Check", "Access Denied",
               "INDEED_CLOUDFLARE_STATIC_PAGE", "cf-chl")
# Indeed's reason (`from=`) on the sign-in redirect. Every logout logged since
# 2026-10-10 carried this one, and 2026-10-26 one cleared WITHOUT a code right
# after the host's network reconnected: the saved session may still be valid.
_BOT_CHECK = "bot-detection-anonymous"
# Indeed's own error on the sign-in form after the email step. 2026-12-11 00:03,
# right after a bot-check redirect, the form answered "Something went wrong.
# Refresh the page and try again." so the code link never appeared, and the
# run alerted "layout changed". The next run (00:06) found the session still
# valid and scraped normally: Indeed refused one attempt, the layout was fine.
# The texts live in selectors.json `login.signin_errors` (bind-mounted: a new
# wording or language is a file edit). The refusal is a run-health check
# (core/scrape_health): it alerts on the 2nd refusal in a row or the 3rd
# within an hour, retries a failed send, and the monitor's own "2 failed runs"
# alert counts it instead of sending a second message (_board_alerted).
SIGNIN_CHECK = "signin_refused"

# Episode state (login_state table, indeed-scoped so LinkedIn's keys are
# untouched). A missed/failed code sets a cooldown; the post-cooldown run
# starts a fresh episode with a fresh alert + fresh code.
AWAITING_KEY = "indeed_awaiting_code"
WINDOW_KEY = "indeed_code_window"
ALERT_MSG_KEY = "indeed_code_alert_msg_id"
ALERTED_KEY = "indeed_logout_alerted"
COOLDOWN_KEY = "indeed_code_cooldown_until"
_BLOCK_ALERTED_KEY = "indeed_block_alerted"

_CODE_WAIT = INDEED_CODE_WAIT_SECONDS
_CODE_COOLDOWN = 30 * 60  # s — quiet period after a missed/rejected code


def is_logged_out_url(url: str) -> bool:
    return bool(_LOGGED_OUT.search(url or ""))


def redirect_reason(url: str) -> str:
    """The `from=` reason on Indeed's sign-in redirect ('' when absent)."""
    try:
        return (parse_qs(urlsplit(url or "").query).get("from") or [""])[0]
    except ValueError:
        return ""


def is_jsessionid_bounce(url: str) -> bool:
    """Indeed's bot check can send a VALID session to the auth servlet with a
    cookieless `;jsessionid=` URL, which answers HTTP 400. Going Back returns
    to the requested page with the fresh cookies (found by the user, Oct
    2026). Not a real logout, so never start the emailed-code login for it."""
    return ";jsessionid=" in (url or "") and is_logged_out_url(url)


def bounce_back(page) -> str:
    """Sync pages: go Back from a ;jsessionid bounce. Returns the URL after."""
    url = page.url
    if not is_jsessionid_bounce(url):
        return url
    logger.info("[indeed-login] Bounced to the ;jsessionid auth page (HTTP 400) — going back.")
    try:
        page.go_back(wait_until="domcontentloaded", timeout=30_000)
        page.wait_for_timeout(2000)
        _settle(page, "back from ;jsessionid bounce")
        return page.url
    except Exception as exc:
        logger.info(f"[indeed-login] Back navigation failed: {type(exc).__name__}")
        return url


def _on_challenge(title: str, html: str) -> bool:
    return any(m in title or m in html for m in _CF_MARKERS)


def _settle(page, what: str, timeout_s: int = 120) -> bool:
    """Wait out any Cloudflare interstitial. Returns False if still stuck."""
    for _ in range(max(1, timeout_s // 5)):
        try:
            title = page.title()
            if not _on_challenge(title, ""):
                return True
            # Title hit — confirm with body before burning the whole budget.
            html = page.content()
            if not _on_challenge(title, html):
                return True
        except Exception:
            pass
        logger.info(f"[indeed-login] Challenge during {what} — waiting...")
        try:
            page.wait_for_timeout(5000)
        except Exception:
            time.sleep(5)
    logger.warning(f"[indeed-login] Still challenged after {what}.")
    return False


def _wait_text_gone(page, text: str, timeout_s: int = 90) -> None:
    """Wait for SPA hydration placeholders (e.g. 'Loading...') to clear."""
    for _ in range(max(1, timeout_s // 2)):
        try:
            body = page.locator("body").first.text_content() or ""
        except Exception:
            body = ""
        if text not in body:
            break
        try:
            page.wait_for_timeout(2000)
        except Exception:
            time.sleep(2)


def _snapshot(page, kind: str):
    try:
        return markup.save_snapshot("indeed", kind, page.content())
    except Exception:
        return None


def _cooldown_active() -> bool:
    try:
        return time.time() < float(db.get_state(COOLDOWN_KEY, "0"))
    except (ValueError, TypeError):
        return False


def can_sign_in() -> bool:
    """A sign-in may start now (an address to send the code to, no cooldown)."""
    return bool(INDEED_EMAIL) and not _cooldown_active()


def _set_cooldown() -> None:
    db.set_state(COOLDOWN_KEY, time.time() + _CODE_COOLDOWN)
    db.set_state(ALERTED_KEY, "0")  # post-cooldown run starts a fresh episode
    db.set_state(AWAITING_KEY, "0")


def _next_attempt() -> str:
    """Local HH:MM a cooldown starting now ends: the first run after it emails
    a fresh code and prompts again (a code sent in between is ignored)."""
    return time.strftime("%H:%M", time.localtime(time.time() + _CODE_COOLDOWN))


def clear_episode_flags() -> None:
    """Successful run — clear logout/block episode state."""
    for key in (AWAITING_KEY, WINDOW_KEY, ALERT_MSG_KEY, ALERTED_KEY,
                COOLDOWN_KEY, _BLOCK_ALERTED_KEY):
        db.set_state(key, "0")
    _signin_accepted()


def signin_error(text: str, markers) -> str:
    """Indeed's own error message in the sign-in form's text ('' when none)."""
    return next((marker for marker in markers if marker and marker in (text or "")), "")


def _visible_text(page) -> str:
    """Rendered text only: a hidden error template must not count. Short
    timeout: the page already answered a lookup, and a page without a body
    must not hold the run for Playwright's default 30 s."""
    try:
        return page.locator("body").first.inner_text(timeout=2000) or ""
    except Exception:
        return ""


def _report_signin(good: bool, detail: str = "", snapshot: str | None = None) -> None:
    from core.scrape_health import ScrapeHealth  # imported here like boards.base.report_run_checks

    health = ScrapeHealth("indeed")
    health.snapshot = snapshot
    health.check(SIGNIN_CHECK, good, detail)
    health.report(require_search=False, subject="Indeed sign-in error",
                  hint="Repeats are suppressed until a sign-in gets past the email step or an Indeed run succeeds.")


def _signin_refused(page, error: str) -> None:
    """Indeed answered the email step with its own error: not a layout change.
    The run ends login_failed and the next run retries in 3 minutes."""
    logger.warning(f"[indeed-login] Sign-in form answered {error!r} after the email step:"
                   " Indeed refused the attempt, not a layout change.")
    snapshot = _snapshot(page, "login_failure")
    _report_signin(False, f"Indeed's sign-in form answered \"{error}\" after the email step (snapshot saved)."
                   " Indeed is refusing the attempt (usually its bot check); this is not a layout change."
                   " The saved session may still be valid, and every run keeps retrying.", snapshot)


def _signin_accepted() -> None:
    """A sign-in got past the email step, or an Indeed run succeeded: an open
    refusal episode is over. Reads first, so the every-3-minutes success path
    writes nothing while no episode is open. Never raises into a good run."""
    try:
        with db.get_db() as conn:
            row = conn.execute("SELECT failing FROM scrape_health WHERE source='indeed' AND check_name=?",
                               (SIGNIN_CHECK,)).fetchone()
        if row and row["failing"]:
            _report_signin(True)
    except Exception as exc:
        logger.warning(f"[indeed-login] Could not close the sign-in refusal episode: {exc}")


def mark_blocked_page() -> None:
    """CF / WAF block page seen mid-scrape: alert once per episode, no loop."""
    if db.get_state(_BLOCK_ALERTED_KEY, "0") == "1":
        return
    db.set_state(_BLOCK_ALERTED_KEY, "1")
    notify_failure(
        "Indeed blocked page",
        "Search page came back as a Cloudflare/block page (snapshot saved)."
        " No jobs this run; will retry on the next tick.",
        hint="If it persists for hours, the IP may be flagged — check CF.",
    )


def mark_logged_out() -> None:
    """Mid-scrape logout (safety net): alert once per episode, no CF grind."""
    if db.get_state(ALERTED_KEY, "0") == "1":
        return
    db.set_state(ALERTED_KEY, "1")
    notify_failure(
        "Indeed session expired mid-scrape",
        "Redirected to the sign-in page while scraping. The next run will"
        " drive the email+code login and ask for the code here.",
    )


def _obtain_code(page, code_sel: str, requested_ms: int, reason: str) -> str:
    """The emailed code: from the mailbox relay when it is configured
    (code_relay, no person needed), else, or when it finds nothing in time,
    from the user on Telegram as before. The relay's failure reason goes into
    the Telegram prompt."""
    def field_present() -> bool:
        try:
            return page.locator(code_sel).first.count() > 0
        except Exception:
            return True  # can't tell: keep waiting, the deadline still applies

    started = time.monotonic()
    code, relay_note = code_relay.wait_for_code(requested_ms, field_present)
    if code_relay.enabled():
        timing.record("indeed", "login_code_relay", time.monotonic() - started,
                      {"found": bool(code), "reason": relay_note})
    if code:
        return code
    window, msg_id = _alert_for_code(reason, relay_note)
    return _wait_for_code(page, code_sel, window, msg_id)


def _alert_for_code(reason: str = "", relay_note: str = "") -> tuple[int, int | None]:
    """Open the code window and prompt the user. Returns (window, msg_id).
    `reason` is the redirect's `from=` value: a bot check says so instead of
    claiming the session expired. `relay_note` says why the automatic code
    (mailbox relay) did not arrive."""
    window = telegram.latest_update_id()
    db.set_state(WINDOW_KEY, window)
    db.set_state(AWAITING_KEY, "1")
    db.set_state(ALERTED_KEY, "1")

    username = telegram.get_bot_username()
    dm = f"@{username}" if username else "the bot"
    wait_min = max(1, _CODE_WAIT // 60)
    if reason == _BOT_CHECK:
        head = ("Indeed sign-in needed (bot check)\n\n"
                f"Indeed's bot check sent the search page to sign-in (from={reason});"
                " the saved session may still be valid.\n\n")
        note = ("\n\nIt has cleared without a code before, right after the"
                " internet connection dropped and reconnected.")
    else:
        head = ("Indeed session expired — re-login needed"
                + (f" (from={reason})" if reason else "") + "\n\n")
        note = ""
    msg_id = telegram.send_login_prompt(
        TELEGRAM_FAILURE_CHAT_ID,
        head
        + f"A sign-in code was emailed to {INDEED_EMAIL}. Reply HERE with"
        f" the 6-digit code (or DM it to {dm}) within ~{wait_min}"
        " minutes — I'm holding the browser open." + note
        + (f"\n\nAutomatic code: {relay_note}." if relay_note else ""),
    )
    db.set_state(ALERT_MSG_KEY, msg_id or 0)
    logger.info(f"[indeed-login] Code prompt sent (msg {msg_id}, window {window}).")
    return window, msg_id


def _wait_for_code(page, code_sel: str, window: int,
                   msg_id: int | None) -> str:
    """Hold until the user DMs the code (long-poll, ~2 req/min) or timeout."""
    deadline = time.time() + _CODE_WAIT
    while time.time() < deadline:
        try:
            if page.locator(code_sel).first.count() == 0:
                logger.warning("[indeed-login] Code field vanished — aborting wait.")
                return ""
        except Exception:
            pass
        code = telegram.poll_login_code(
            min_update_id=window, reply_to_msg_id=msg_id, timeout=30
        )
        if code:
            return code
    logger.warning("[indeed-login] No code arrived in time.")
    return ""


def _submit_code(page, sel: dict, code: str) -> bool:
    try:
        field = page.locator(sel["code_input"]).first
        field.click()
        field.fill("")
        field.type(code, delay=type_delay())
        human_wait(1, 2)
        try:
            btn = page.locator(sel["code_submit"]).first
            if btn.count() > 0 and btn.is_enabled():
                btn.click()
            else:
                field.press("Enter")
        except Exception:
            field.press("Enter")
    except Exception as e:
        logger.warning(f"[indeed-login] Code submit automation error: {e}")
        _snapshot(page, "login_failure")
        return False

    page.wait_for_timeout(8000)
    _settle(page, "post-code")

    # The code is accepted via a multi-hop OAuth dance (auth ->
    # postauthfunnel -> oauth/v2/authorize -> eg.indeed.com) that can take
    # tens of seconds. Wait until we actually LEAVE the auth page — judging
    # by the URL too early misreads a mid-flight redirect as a rejection.
    left_auth = False
    for _ in range(45):  # ~90s
        try:
            url = page.url
        except Exception:
            url = ""
        if url and not is_logged_out_url(url):
            left_auth = True
            break
        try:
            page.wait_for_timeout(2000)
        except Exception:
            time.sleep(2)
    try:
        logger.info(f"[indeed-login] After code: {page.url} / {page.title()!r}")
    except Exception:
        pass
    if not left_auth:
        logger.warning("[indeed-login] Code rejected or expired.")
        snapshot = _snapshot(page, "login_failure")
        notify_failure(
            "Indeed login code rejected",
            "The code was not accepted (wrong or expired). Cooling down —"
            f" the first run after {_next_attempt()} emails a fresh code and"
            " asks again.",
            snapshot,
        )
        return False

    # Verify with the homepage: the auth cookie must survive a fresh load.
    try:
        page.goto("https://eg.indeed.com/")
        page.wait_for_timeout(6000)
        _settle(page, "verify-homepage")
        home = page.content()
    except Exception as e:
        logger.warning(f"[indeed-login] Verify navigation failed: {e}")
        return False
    if any(m in home for m in _LOGGED_IN_MARKERS):
        logger.info("[indeed-login] SUCCESS — session active.")
        return True
    logger.warning("[indeed-login] Verify failed — login markers missing.")
    _snapshot(page, "login_failure")
    return False


def _strip_jsessionid(url: str) -> str:
    """Drop the `;jsessionid=...` matrix param Indeed's servlet appends to
    the auth redirect. The dispatcher 400s on it when the session cookie
    hasn't round-tripped yet; re-requesting the clean URL with the now-set
    cookie lands on the real sign-in page (verified live)."""
    return re.sub(r";jsessionid=[^?]*", "", url or "")


def _land_on_signin(page, selectors: dict) -> bool:
    """Navigate to the login URL and end up on a usable sign-in form.

    ONE in-browser navigation (not the engine's redirect chain): the engine
    follows the 307/302 to secure.indeed.com as a separate fetch and
    Indeed's dispatcher 400s on the cookieless `;jsessionid` URL. The
    browser's own cookie jar handles it natively — with one retry on the
    stripped URL when the dispatcher still 400s (observed flaky live).
    """
    sel = selectors["login"]
    for attempt in (1, 2, 3):
        try:
            page.goto(INDEED_LOGIN_URL)
        except Exception as e:
            logger.warning(f"[indeed-login] Login navigation failed: {e}")
            return False
        if not _settle(page, "login landing"):
            _snapshot(page, "cloudflare_challenge")
            return False
        try:
            url = page.url
        except Exception:
            url = ""
        logger.info(f"[indeed-login] Landed (try {attempt}): {url} / {page.title()!r}")

        if not is_logged_out_url(url):
            logger.info("[indeed-login] Already logged in (no auth redirect).")
            return True

        clean = _strip_jsessionid(url)
        if clean != url:
            logger.info("[indeed-login] Retrying without ;jsessionid ...")
            try:
                page.goto(clean)
            except Exception as e:
                logger.warning(f"[indeed-login] Clean-URL retry failed: {e}")
                return False
            if not _settle(page, "clean-URL retry"):
                _snapshot(page, "cloudflare_challenge")
                return False

        try:
            page.locator(sel["email"]).first.wait_for(state="visible", timeout=20_000)
            return True
        except Exception:
            logger.info("[indeed-login] Email form not ready — retrying landing...")
    logger.warning("[indeed-login] Sign-in form never appeared.")
    _snapshot(page, "login_failure")
    return False


def _do_login(page, selectors: dict, reason: str = "") -> bool:
    if not INDEED_EMAIL:
        notify_failure(
            "Indeed email missing",
            "Set INDEED_EMAIL in .env (the address Indeed emails codes to).",
        )
        return False

    sel = selectors["login"]
    if not _land_on_signin(page, selectors):
        return False

    try:
        email = page.locator(sel["email"]).first
        email.click()
        email.fill("")
        email.type(INDEED_EMAIL, delay=type_delay())
        human_wait(1, 2)
        page.locator(sel["email_submit"]).first.click()
    except Exception as e:
        logger.warning(f"[indeed-login] Email step automation error: {e}")
        _snapshot(page, "login_failure")
        return False

    _wait_text_gone(page, "Loading...")
    page.wait_for_timeout(2000)

    # This account offers Google one-tap (needs a Google session we don't
    # have) and "Sign in with a code instead" — take the code path.
    try:
        if page.locator(sel["code_fallback"]).count() == 0:
            error = signin_error(_visible_text(page), sel["signin_errors"])
            if error:
                try:
                    _signin_refused(page, error)
                except Exception as exc:
                    logger.warning(f"[indeed-login] Sign-in refused ({error!r}); recording it failed: {exc}")
                return False
            logger.warning("[indeed-login] No code-fallback link (layout change?).")
            snapshot = _snapshot(page, "login_failure")
            notify_failure(
                "Indeed login layout changed",
                "Expected 'Sign in with a code instead' is missing —"
                " selectors need updating (snapshot saved).",
                snapshot,
            )
            return False
        _signin_accepted()  # the email step went through
        logger.info("[indeed-login] Requesting emailed code...")
        requested_ms = int(time.time() * 1000)  # the relay only takes codes mailed after this
        page.locator(sel["code_fallback"]).first.click()
    except Exception as e:
        logger.warning(f"[indeed-login] Code-fallback click failed: {e}")
        _snapshot(page, "login_failure")
        return False

    try:
        page.locator(sel["code_input"]).first.wait_for(state="visible", timeout=60_000)
    except Exception:
        logger.warning("[indeed-login] Code field never appeared.")
        snapshot = _snapshot(page, "login_failure")
        notify_failure(
            "Indeed code field missing",
            "Clicked 'code instead' but no code field appeared (snapshot saved).",
            snapshot,
        )
        return False

    with board_budget.paused():  # waiting for the email or a person, not the site
        code = _obtain_code(page, sel["code_input"], requested_ms, reason)
    if not code:
        notify_failure(
            "Indeed login code missing",
            f"No code arrived within {_CODE_WAIT // 60} minutes. Cooling"
            f" down — the first run after {_next_attempt()} emails a fresh code"
            " and asks again (a code sent before then is ignored).",
        )
        _set_cooldown()
        return False

    if _submit_code(page, sel, code):
        clear_episode_flags()
        return True
    _set_cooldown()
    return False


def ensure_logged_in(page, selectors: dict) -> bool:
    """Entry point (used as page_action). Returns True if ready to scrape."""
    try:
        url = bounce_back(page)
    except Exception:
        return False

    if not is_logged_out_url(url):
        return True

    if _cooldown_active():
        logger.info("[indeed-login] In code cooldown — skipping login this run.")
        return False

    reason = redirect_reason(url)
    logger.info(f"[indeed-login] Logged out (from={reason or '?'}) — starting email+code login.")
    return _do_login(page, selectors, reason)
