# AGENTS.md — RTJobs

## What this is
Headful job-board scraper. Scrapes LinkedIn (login-gated) and Wuzzuf
(Cloudflare-gated) via [scrapling](https://scrapling.readthedocs.io) stealth
browser sessions, persists jobs to SQLite, posts new jobs to one Telegram
channel and failure alerts to another. Scheduled in Docker via ofelia
(every `SCRAPE_INTERVAL_MINUTES`, default 3; ONE search page per board per run;
boards run in PARALLEL child processes inside one cycle). Chrome runs headful under Xvfb with CDP on
ports 9222/9223/9224/9225 (LinkedIn/Wuzzuf/Indeed/NaukriGulf) for
live debugging / manual 2FA solves.

## Commands
```bash
source .venv/bin/activate.fish      # shell is fish; venv is Python 3.14
python main.py                      # run all enabled boards
python main.py --reset-login        # clear LinkedIn retry/cooldown state
python -m py_compile <files...>     # compile check; with ruff + the offline tests this is the verification loop
.venv/bin/ruff check .              # lint for bugs (ruff.toml; pyflakes + bugbear, not style); deploy.sh runs it first
.venv/bin/pip install -r requirements-dev.txt  # dev tools (ruff), never in the image
scripts/deploy.sh                   # THE way to deploy main: gate in the candidate image, quiet-moment switch, auto-rollback
scripts/deploy.sh --dry-run         # build + gate only (any branch); production untouched
scripts/build_chrome_base.sh        # (re)build the pinned Chrome base image; --upgrade fetches a new Chrome on purpose
docker compose --profile enrichment up -d  # recreate after a .env change (deploy.sh does builds)
docker compose logs -f scraper
```
There is NO test framework. Verification = ad-hoc offline scripts that run
extraction/parsing functions against the fixture files in `markup/` (see
"Offline testing" below).

## Architecture
```
main.py                  orchestrator: cycle lock/batch/chaining; parallel `--board` children; --reset-login
core/board_budget.py     per-board time budget (SIGALRM; paused() around waits for a person)
config.py                ALL env config (single source of truth)
core/db.py               SQLite: raw jobs, dedupe, runs, enrichment/cache/spend, scrape_health
core/scrape_health.py    parser checks + persistent error-channel alert dedupe
core/enrichment_worker.py whole-cycle OpenRouter batches (default disabled)
core/delivery_worker.py   independent classified Telegram delivery
core/pipeline_monitor.py  local heartbeat/queue/budget alerts
core/telegram.py         notify_jobs (jobs channel) / notify_failure (alert channel)
core/markup.py           sanitized HTML snapshots -> markup/<site>/snapshots/<kind>/
core/login_state.py      LinkedIn retry counter + escalating cooldown (5m/15m/30m)
core/browser.py          patch_no_load_wait — see Gotchas #1
core/human.py            random human-like delays
boards/base.py           JobBoard run() template (RunRecord, before_browser, scrape) + persist_jobs + load_board_selectors()
boards/linkedin/         login.py (state machine) + scraper.py (Spider; jobs from LinkedIn's voyager API, Gotchas #13)
boards/wuzzuf/           scraper.py (Spider, solve_cloudflare=True)
boards/indeed/           scraper.py (Spider, solve_cloudflare=True) — see INDEED.md
boards/naukrigulf/       scraper.py (Spider, Akamai; jobs from the page's own search API response) — see NAUKRIGULF.md
markup/<site>/selectors.json   ALL CSS selectors live here, never in code
```
Job dict shape everywhere: `source, external_id, title, company, posted_at,
description, link, extra(dict), scraped_at`.

## Gotchas (hard-won — read before touching browser code)
1. **scrapling waits for the browser `load` event** on every navigation
   (`page.goto(wait_until="load")` default + `_wait_for_page_stability`).
   LinkedIn/Wuzzuf never fire `load` (hanging trackers) → every fetch times
   out. Fix: `core/browser.py:patch_no_load_wait` is passed as `page_setup`
   to every session. CONTRACT: scrapling's **async** sessions do
   `await params.page_setup(page)` and `await page.goto(...)` — the patch
   detects async pages via `inspect.iscoroutinefunction(page.goto)` and must
   return a coroutine + install `async def` wrappers. Sync sessions get sync
   wrappers and `None`. Verified in
   `.venv/lib/python3.14/site-packages/scrapling/engines/_browsers/_stealth.py`.
2. **Chrome lifecycle + CDP attach** (`core/browser.chrome_args`): the CDP
   WebSocket accepts only DevTools origins (devtools://devtools, the port's own
   frontend, chrome-devtools-frontend.appspot.com) — never `*`, and no LAN-IP
   origins (attach via localhost/SSH tunnel). `--no-sandbox`
   only in containers (`CHROME_NO_SANDBOX=auto`: the sandbox cannot start
   there). Chrome runs in its own process group; stop_chrome kills the group.
   Scrapling's stealth context options are deliberately NOT applied (we
   attach to the profile's default context): the sessions were established
   with real Chrome's own fingerprint, and changing it invites checkpoints.
   WE launch Chrome
   (`core/browser.py:launch_cdp_chrome`) with `--remote-debugging-port` —
   never let scrapling launch it: playwright forces
   `--remote-debugging-pipe`, which DISABLES the HTTP DevTools endpoint
   (localhost:9222 would serve nothing). Boards build EVERY session with
   `core.browser.cdp_session` / `async_cdp_session` = scrapling 0.5's
   `RemoteSession(cdp_url, new_context=False)`, which borrows
   `browser.contexts[0]` and applies no context options. Never
   `new_context=True`: a new context is isolated from the profile's cookies
   (would silently drop the LinkedIn session / Wuzzuf cf_clearance every
   run). (On scrapling 0.4.15, until 2026-12-11,
   `install_cdp_default_context_patch()` replaced scrapling's `start()` for
   this.) Scrapling 0.5 drives Chrome through PATCHRIGHT: `page.evaluate`
   runs in an isolated world by default (the page's own JS globals are
   invisible there; DOM, cookies and `fetch` with the page's origin work —
   LinkedIn's API calls verified on profile copies). The container needs
   `network_mode: host` because Chrome binds CDP to loopback and
   docker-proxy can't forward to a container-loopback listener.
3. **Wuzzuf data comes from the SSR blob**, not just the DOM:
   `window.Wuzzuf.initialStoreState.job.collection` (full entities: HTML
   description/requirements, exact `postedAt` `MM/DD/YYYY HH:MM:SS`,
   salary, career level…). It is parsed from `page.content()` with marker
   regex + JSONDecoder.raw_decode (`_extract_state`) — NOT `page.evaluate`
   (evaluate silently failed under stealth isolated contexts).
4. **First page only, every card** (all boards, user decision Oct 2026): the
   priority is delivery speed, and anything on page 2 is already minutes old
   at a 3-minute cadence. Do NOT reintroduce pagination or a "stop at first
   known card" rule — promoted/reposted cards would hide newer ones. Wuzzuf
   pages are `?q=&start=0` (15 jobs); job id = first hyphen-separated
   component of the slug: `/jobs/p/<id>-<slug>`. Indeed fetches the detail page
   of EVERY new card (no cap). Accepted trade-off (user, Oct 2026): after an
   outage longer than ~one page of postings, older jobs are lost for good —
   do not add catch-up pagination. EXCEPTION (user, 2026-10-24): LinkedIn
   reads its whole time-bounded recent window through the API (Gotchas #13);
   that paging ends at the window's reported total, it is not "page 2".
5. **LinkedIn login**: `page_action` runs right after DOMContentLoaded, BEFORE
   an active session's `/login -> /feed` redirect lands (scrapling's `wait`
   only starts after page_action) — `_wait_for_landing` must run before judging
   the URL, and every failure path re-checks `/feed` (`_fail`); all saved
   login_failure snapshots up to Oct 2026 were the Feed page. `wait_for_url`
   needs `wait_until="commit"` (default waits for `load`). A visible
   FIELD-level error (`login.credential_error`: wrong email/password) locks
   logins until the credentials change (salted fingerprint in login_state) or
   `--reset-login`; PAGE-level alerts (`login.error`: "unusual activity, try
   later") only cool down. Checkpoints and alerts never wipe the profile;
   other failures get at most one wipe per streak (core/login_state.py).
   `/jobs` counts as logged in only with the `li_at` session cookie.
   Runs go STRAIGHT to the search page (perf branch, Oct 2026): it proves the
   session itself (`LinkedInJobSpider._signed_out`: no login/authwall/checkpoint
   path AND the li_at cookie; unknown = signed out). Only then does the board
   run the /login check below and search again; retries reset only when the
   search page proved the session. A checkpoint on the search page goes to
   that login check (which alerts + waits), not a scrape-health alert; so does
   an API answer 401 or a fetch redirected to sign-in/checkpoint. A solve in the
   last seconds before `CHECKPOINT_WAIT_SECONDS` counts (`_handle_checkpoint`
   waits up to 10s for /feed after the deadline; Oct 23 a solve AT the deadline
   was counted as a failure + 30-min cooldown).
   The login check: fetch `https://www.linkedin.com/login`, fill with
   human-like typing (EN+AR aware), then `_verify_routing` waits
   event-based via `page.wait_for_url` for `(feed|/jobs|checkpoint|security_verification)`
   — do NOT put `login` in that pattern (current URL matches it instantly).
   Logged-in detection (`_FEED_OK`) is `/feed` ONLY — guests get redirected
   to `/jobs` too, so matching `/jobs` treats a guest session as logged in
   (this bug shipped once). Checkpoint/2FA → alert + pause up to
   `CHECKPOINT_WAIT_SECONDS` for a manual solve over CDP. Profile wipe
   (after max retries + cooldown) must happen BEFORE the browser starts
   (`LinkedInBoard.run`), never inside a page_action of a live Chrome. Same
   for stray-Chrome cleanup: `core.browser.kill_stray_chrome()` (`pkill -f chrome`)
   runs ONCE per cycle in main.py before any board starts — inside a page_action
   it killed the running browser (shipped once), and per board it would kill the
   other parallel boards' browsers.
6. **Container Chrome startup chain** (each one shipped as a bug):
   a. `docker/entrypoint.sh` starts Xvfb and `exec`s the command. Do NOT go
      back to `xvfb-run` in production: its shell sat between tini and
      Python and died on `docker stop`, so the SIGTERM handler never ran
      (Chrome not stopped cleanly, runs left `running`). Keep the screen at
      1280x1024x24 — the logged-in sessions were established with it.
   b. compose needs `init: true` (tini as PID 1 reaps orphans and forwards
      SIGTERM; `stop_grace_period: 30s` lets cleanup finish).
   c. Chrome core-dumps (SIGTRAP) at startup if the user has no writable
      HOME — `useradd -r` doesn't create one; Dockerfile sets
      `HOME=/home/scraper`.
   d. After a killed Chrome the profile keeps `Singleton*` lock files →
      next launch fails with "profile appears to be in use";
      `clean_locks` (KILL_CHROME_ON_START) removes them before each launch.
   e. Container TZ defaults to UTC; compose pins `TZ=Africa/Cairo`. Stored
      timestamps are UTC by design (core/clock.py), but TZ still drives
      `posted_at` (local), the budget day, alert rendering and the one-time
      local->UTC migration, which must run under the same TZ.
7. **ofelia**: `latest` is the 0.3.x line — cron strings NEED the leading
   seconds field (`"0 */3 * * * *"`, built from `SCRAPE_INTERVAL_MINUTES`,
   which must divide 60). `no-overlap: "true"` skips a tick while a run is
   still going (ofelia watches the container until it exits); `main.py
   --scheduled` then execs the next cycle immediately instead of idling to the
   tick after (`_missed_tick` / `_start_next_cycle_now`). `job-run` labels must be on the
   **ofelia** container itself (target-container labels only work for
   `job-exec`); with `container: rtjobs` and no image it does
   `docker start` on the exited one-shot container (same volumes/env), so
   keep `delete` false. Logs of scheduled runs go to `docker logs ofelia`.
8. **`markup.py` sanitizer**: skip-tags must not count depth for void
   elements (`meta`, `link`, …) or the first `<meta>` swallows the whole
   document (this bug shipped once and corrupted all snapshots).
9. Telegram messages are MarkdownV2 — all dynamic text through
   `escape_md`; a 400 response triggers one plain-text retry (and the
   retry must OMIT `parse_mode` from the payload, not send it as null).
10. `.env` must NEVER be committed (it was once — the old remote was
    replaced with a single fresh root commit; treat secrets as rotated).
    It is gitignored; untracked.
11. **LinkedIn: never `disable_resources=True`** (or any `page.route`):
    Playwright/Patchright sends `Network.setCacheDisabled` for every
    intercepted page, so Chrome's HTTP cache is OFF. LinkedIn's app bundle
    (`static.licdn.com/aero-v1/sc/h/...`, ~3 MB brotli, immutable) then
    downloads on every run; on a slow link (Oct 9: ~60-190 KB/s) the app
    stayed on its loading shell for hours (`Pending: static.licdn.com script`).
    Measured A/B on the same profile: routed 24-59s / never; cached ~3s and
    ~0.5 MB per page. Not QUIC: h3 on/off made no difference.
    Since the API window (Gotchas #13) the run only needs the landing page's
    document COMMIT (origin + cookies), not the app, so a slow bundle download
    no longer holds a run; `LINKEDIN_SLOW_ASSET_WAIT_SECONDS` and the DOM
    search/detail recovery were removed with the DOM path. Keep the cache on
    anyway: the page's own app still loads in the background every run.
12. **Stop Chrome with CDP `Browser.close`, never signals first**
    (`core/browser.stop_chrome` -> `_browser_close`). Chrome writes cookies to
    disk every 30s or on a clean shutdown; SIGTERM exits at once WITHOUT that
    write. Runs end in 7-40s, so until Oct 9 only runs longer than 30s saved
    cookies; changes made during shorter runs (session refreshes, Cloudflare /
    Akamai clearance) were lost. A fresh NaukriGulf profile kept none of
    Akamai's cookies after a 14s run. Verified in the image's Chrome: cookie
    set 5s before SIGTERM lost; before Browser.close saved, exit 0.1s.
    Signals stay the fallback (and the watchdog / second-signal paths).
    (Container `ls` shows UTC: compare file times with `date -u`.)

13. **LinkedIn jobs come from its voyager API, read INSIDE the signed-in page**
    (boards/linkedin/scraper.py, branch `linkedin/api-window`, 2026-10-24). Since
    2026-10-21 05:39 Cairo `/jobs/search/?sortBy=DD` redirects to an AI search
    page (`/jobs/search-results`, relevance order, randomized `lrm*` classes,
    no `voyagerJobsDashJobCards` call): the DOM path saved 0 jobs for 2.5 days.
    Each run: land on LINKEDIN_SEARCH_URL (commit only), `_signed_out` check, then
    `page.evaluate(fetch(...))` with `csrf-token` = JSESSIONID (unquoted),
    `x-restli-protocol-version: 2.0.0`, `accept: application/vnd.linkedin.normalized+json+2.1`
    — real Chrome's TLS/cookies, NEVER Playwright's `context.request` (Node
    network stack = different fingerprint).
    a. Window: `voyagerJobsDashJobCards` decoration `JobSearchCardsCollection-221`
       (the old search page's own; has footerItems LISTED_DATE + JobPosting
       `repostedJob`), filters sortBy DD + `timePostedRange` r3600 + geo/distance
       parsed from LINKEDIN_SEARCH_URL, count 25, paged until collected >= the
       FIRST page's `paging.total`. r3600 is HOUR-BUCKETED: it covers since the
       start of the previous clock hour (60-120 min), measured 73 jobs at 19:55
       -> 34 at 20:00. DD is only roughly sorted (page 2 can start newer than
       page 1's tail) — never assume "page 1 = newest".
       `paging.total` can run AHEAD of the list (2026-10-24): a new job is counted
       minutes before its card is served, and one job counted for 2 h was never
       served. A list that ended (short page) with no repeats and <= 5 short
       (`_COUNT_AHEAD_MAX`) is that: one page in relevance order (`sortBy:List(R)`,
       derived from cards_url) looks for the missing jobs (found ones are read as
       usual), logged, no alert. Repeats or bigger gaps still fail window_complete.
       The limit was 3 until 2026-10-26: 930 windows Oct 24-26 were short by 1-4,
       never 5+, and every 4 (busy hours, healed next run) alerted. A per-run
       verdict deferred until later runs show the counted jobs (listed_ms) was
       considered and declined for now (state across runs; user, 2026-10-26).
       Since 2026-11-20 the list can also carry LinkedIn's own message card: a
       JobCard whose `jobCardUnion` is `inlineResultCard` (InlineResultCard, a
       description text only, no URN, nothing included), and `paging.total`
       counts it. It is a `notice`, not a job: the window is complete at
       total - notices (before 2026-11-28 it failed `card_ids` in 832 of 1987 runs and
       cost an empty page 2 + a relevance probe per run). Any other entry
       without a job ID still fails `card_ids` and is logged as a text-free
       outline (`_outline`): read its shape from scraper-linkedin.log.
    b. Record per NEW id: `/voyager/api/jobs/jobPostings/<id>?decorationId=
       com.linkedin.voyager.deco.jobs.web.shared.WebFullJobPosting-65`: title,
       description.text, listedAt/originalListedAt, jobState, formattedLocation,
       formattedEmploymentStatus, workplaceTypes -> included WorkplaceType, and
       companyDetails -> included `organization.Company` (name, industries,
       description) or `companyName` (no company page). Hiring team members
       were empty in every sample: hiring_manager_* are gone (not a classifier
       field). Deleted job = 404; SUSPENDED/CLOSED jobState = skipped, unmarked.
    c. LinkedIn answers HTTP 200 even for an unknown decoration (a bogus
       `...Lite-1` returned elements with a default shape), so status proves
       nothing: `_parse_cards` / `_job_from_posting` validate shape and identity
       (record id == requested id). Bad CSRF = 403 "CSRF check failed." (re-read
       the cookie once). 401/redirect -> login check; 403/429 -> stop calls this
       run, never retry; 5xx/network -> one retry.
    d. A record that keeps failing is saved from its CARD (title/company/
       location, `detail_status: fetch_failed`, empty description) once the job
       was listed >= 45 min ago (it stays >= 60 min in the window, appears 2-7
       min after listedAt); an unusable record (shape) is saved from its card at
       once. Records are fetched oldest-listing first, LINKEDIN_MAX_DETAILS_PER_RUN
       (40) per run.
    e. Templates live in `markup/linkedin/selectors.json` "api" (bind-mounted:
       a new decoration version is a file edit). Live evidence (profile COPY,
       2026-10-23/24): 10 rounds x 3 min collected == total, 0 dups, ~2 calls
       and ~2s per window; new jobs visible 1.7-6.9 min after listedAt; 9/9
       live guest-search last-hour jobs inside our window. The guest endpoint
       (`/jobs-guest/...`) ignores DD, is stale and 429s fast: not usable.

## Env vars (see config.py / README for defaults)
Required: `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_TEST_ID`
(failure channel; override: `TELEGRAM_FAILURE_CHAT_ID`),
`LINKEDIN_EMAIL`, `LINKEDIN_PASSWORD`.
Notable: `LINKEDIN_ENABLED` (`True` in `.env`; it was `False` 2026-10-23 19:36 to
2026-10-24 08:12 during the AI-search outage), `INDEED_ENABLED`
(now `True` in `.env` — re-enabled Oct 2026 with Telegram-assisted login:
anonymous sessions 403-redirect to `/account/login?...&from=bot-detection-anonymous`,
so the board signs in by email code — run drives the form, user replies/DMs
the 6-digit code to the bot, getUpdates long-poll consumes it; session
persists in the `indeed_profile` volume, re-login only on expiry with a
30-min cooldown. See INDEED.md "Login". Since 2026-12 the code is read first
from the mailbox through an Apps Script relay, `INDEED_CODE_RELAY_URL` +
`INDEED_CODE_RELAY_SECRET` (both private, .env only; Telegram is the fallback;
INDEED.md "Automatic sign-in code")), `HEADLESS`,
`DATA_DIR`, `MARKUP_DIR`, `CHROME_DEBUG_PORT=9222`,
`CHECKPOINT_WAIT_SECONDS`, `MAX_LOGIN_RETRIES`, `WUZZUF_SEARCH_URL`,
`*_PROFILE_DIR`, `TZ` (compose: `${TZ:-Africa/Cairo}`), `NAUKRIGULF_ENABLED`
(default false until a supervised live run), `NAUKRIGULF_SEARCH_URL`.

## Current state / how things were last verified
- Runtime pins updated 2026-12-11: Scrapling 0.5.3 (Patchright 1.64.4 drives
  Chrome; Playwright 1.66.0 is only scrapling's dependency), Chrome 159, Python
  3.14.11, every package at its newest release (requirements.lock). Each board ran
  once on profile copies with the candidate before the deploy (docs/DEPLOYMENT.md).
  Earlier: 2026-10-04 Scrapling 0.4.15, Playwright/Patchright 1.63.0.
  Scrapling now reuses tabs: keep page setup idempotent and diagnostics bounded.
  Sync/async CDP default-context cookies and live samples from all three boards
  passed upgrade checks. Upstream caps repeated Cloudflare solve attempts at
  three; this is not an overall deadline for every wait in the solver.
- Production host since 2026-11-28 17:30 Cairo: a Windows PC running the whole
  stack inside WSL2 Ubuntu (see "Production host" below): ofelia fires every
  3 min → one-shot `rtjobs` container → 4 boards in parallel → SQLite +
  Telegram. Until 2026-11-25 it ran on the development laptop, which is now
  dev-only: never start the production compose on a second machine (double
  Telegram posts, two LinkedIn sessions from different hosts).
- Job-family classification and delivery enabled 2026-10-04 at 16:42 Cairo.
  First production batch: 13/13 new jobs classified and delivered to 11 families;
  all three boards completed `ok`. Worker service is `enrichment`, separate from
  Chrome; both enable flags are true in private `.env`. See docs/DEPLOYMENT.md.
- CDP live attach verified: while a run is in progress,
  `curl http://localhost:9222/json/version` on the host returns Chrome's
  DevTools info (open localhost:9222 / chrome://inspect to drive it —
  this is how checkpoints/2FA get solved manually). Endpoint is only up
  while a run is active. From another machine: `ssh -L 9222:localhost:9222`
  to the production host over Tailscale, then localhost:9222 locally.
- Wuzzuf: 15 jobs/page, enriched from SSR state, deduped, saved, notified.
- Indeed: single sort=date search page (~15 jobs, no pagination — login-gated),
  JSON blobs only (no CSS selectors): `window.mosaic.providerData["mosaic-provider-jobcards"]`
  for cards + follow-up `/viewjob?jk=` fetch per NEW jobkey for the description
  (since 2026-12 JSON-LD, the page's own URL naming the job; Oct 2026
  `window._rootProps.preloadedVJData`; older
  `window._initialData` -> `hostQueryExecutionResult.data.jobData.results[0].job` —
  NOTE the search page's two-pane blob uses the `autoOpenTwoPaneViewjobResponse.body.`
  prefix instead; ld+json is the fallback). `pubDate` is normalized to midnight —
  always prefer `createDate`. Verified live: logged-in scraping works (email-code
  login via Telegram assist, session in `indeed_profile` volume), CF solved via
  profile clearance, full detail page for every new card (the old 10/run cap
  was removed with the first-page-only change). Login flow details in INDEED.md "Login" (esp. the `;jsessionid`
  400 trap and the post-submit OAuth wait).
- LinkedIn: API window (Gotchas #13) live since 2026-10-24 08:12 (staging on
  copies first, 10/10 cycles ok); `posted_at` = listedAt in host local time.
- Docker: python:3.14-slim + real Chrome (base image, `scripts/build_chrome_base.sh`) + Xvfb, `init: true`,
  `network_mode: host` on the scraper; volumes `chrome_profile`,
  `wuzzuf_profile`, `scraper_data`; `./markup` bind-mounted to
  `/data/markup`.

## Offline testing (do this after ANY parsing/selector change)
Run `.venv/bin/python scripts/verify_offline.py` for the complete offline checks.
The scripts copy `markup/` (minus snapshots) into their temp dir: the real
`markup/` is production's bind-mounted snapshot store, so tests must never
write evidence there.
It uses temporary SQLite files, dummy credentials and mocked HTTP; intentional
broken-markup cases must alert for all three boards without sending real messages.

Timing (2026-12-11): tests wait on EVENTS, not on the clock. The real-time
checks (`Slow` budget, `verify_person_wait`, wakeup IPC) failed the gate on the
PC's busy HDD with no bug (2026-12-06, twice; a SIGTERM timer fired before the
Indeed child had started). Now: a stuck step's stop is timed inside the step,
the person-wait child holds its pause until the test releases it, signals go
out once the child is seen waiting, and upper bounds are generous (an event
that should arrive at once gets 20-30 s; a passing run is no slower). The gate
runs the suite with `/tmp` on tmpfs (`deploy.sh`, `exec` needed: a test runs a
fake chrome from there): the gate tests the code, not the disk. Keep new tests
that way: never assert "finished within N s" where N is close to the work.

Fixtures, current and old: `markup/<site>/current_*` (+ markup/current_fixtures.json,
the capture date) come from today's pages via `scripts/capture_fixtures.sh` on
the production host (each spider once, on profile COPIES, no sign-in, no
Telegram, raw pages kept private) and `scripts/capture_fixtures.py build|check`
(trimmed to the keys each parser names, values exact; `check` proves the trimmed
files parse exactly like the raw pages). `verify_current_fixtures` parses them.
The older fixtures stay as regression cases for formats the parsers still
accept. Refresh every few months, or when a board's health check fires on a
page change (the new capture then shows exactly what changed).

```python
# fixtures: markup/wuzzuf/wazzuf_guide.txt (public card DOM and SSR fields),
#           markup/linkedin/manual_login_{en,ar}.html (sanitized login pages),
#           markup/linkedin/api_{cards,posting}_sample.json (SYNTHETIC API
#           responses with the real shape; "LISTED_1" placeholders become epoch ms
#           via verify_offline.linkedin_fixture)
raw = open("markup/wuzzuf/wazzuf_guide.txt", encoding="utf-8").read()
html = raw[raw.find("<!DOCTYPE"):]
from boards.wuzzuf.scraper import _extract_state, _extract_jobs
from boards.base import load_board_selectors
entities = _extract_state(html)              # expect 15
jobs, dup = _extract_jobs(html, load_board_selectors("wuzzuf"), set(), entities)
# expect: 15 jobs, non-empty description, extra.career_level, posted_at like '2026-08-09 16:48'
```

```python
# fixtures: markup/indeed/first_page.html (search page capture),
#           markup/indeed/newjob_sample.html (one viewjob page capture)
from boards.indeed.scraper import _extract_jobs, _extract_detail
search = open("markup/indeed/first_page.html", encoding="utf-8").read()
jobs, seen, missing = _extract_jobs(search, set())
# expect: 15 jobs, missing=False, posted_at from createDate (pubDate is midnight-normalized)
view = open("markup/indeed/newjob_sample.html", encoding="utf-8").read()
desc, extra = _extract_detail(view)
# expect: non-empty desc, extra['latitude']/['longitude']
```
Set dummy env before importing config in test scripts:
`TELEGRAM_TOKEN=x TELEGRAM_CHAT_ID=1 TELEGRAM_TEST_ID=2 DATA_DIR=<tmp> MARKUP_DIR=<repo>/markup`.

## Conventions
- Selectors: ALWAYS in `markup/<site>/selectors.json`, loaded via
  `load_board_selectors(site)`; missing file = fail loudly at startup.
- Reposts (core/db.record_listings): employers refresh old listings and they keep
  their board job ID, so ID dedupe alone hides them. Boards report the current
  listing time of KNOWN cards (LinkedIn: footerItems LISTED_DATE timeAt of the
  window's cards, Gotchas #13 — no extra request; a known job showing up in
  the recent window is by definition freshly (re)listed; Wuzzuf SSR postedAt,
  Indeed createDate). >= REPOST_MIN_GAP_HOURS (24) newer than stored
  = repost, always recorded in `job_reposts`; re-sent with a 🔁 tag only when
  the last delivery is > REPOST_REDELIVER_AFTER_DAYS (7) old (classified in the
  cycle first if it has no current result). Latency reports exclude reposts.
- Company blocklist: `markup/blocked_companies.json` (bind-mounted, so
  live-editable without rebuild). Keyed by source + `"*"` for all sources;
  case-insensitive substring match (`core/blocklist.py`). Blocked jobs go into
  `seen_ids` (`db.save_jobs(accepted, blocked)`: never re-scraped) but are never
  saved/notified.
- Snapshots via `markup.save_snapshot(site, kind, html)` on every
  suspicious page (login failure, checkpoint, empty results, redirects).
- Failures -> `telegram.notify_failure(subject, detail, snapshot, hint)`;
  never crash silently.
- Boards: subclass `JobBoard`, set `name/title/enabled/profile_dir`, implement
  `scrape(cdp, record)` (and `before_browser()` for checks that must run
  before Chrome starts). `run()` owns the run row, Chrome and error handling;
  finish via `record.finish(...)` / `self.finish_scrape(record, health, items)`.
- Spiders: scrapling `Spider` subclass, `configure_sessions` + `manager.add`
  + `sid=` routing, per-request `page_action` for in-page work, `parse`
  yields job dicts and follow-up `Request`s.
- Docstrings/comments are used throughout — keep that style when editing.
- DB timestamps are UTC strings `YYYY-MM-DD HH:MM:SS` via `core/clock.py`
  (`clock.now_str/after/age_seconds`; `to_local` for anything shown to the
  user). The ONE exception is `jobs.posted_at`: local wall time, because it is
  displayed and analytics bucket it by local hour. Never use `datetime.now()`
  for a stored/compared timestamp: Cairo DST repeats an hour each October.
  Existing local rows were converted once (`PRAGMA user_version` 1).
  `scraped_at` now always has seconds (`HH:MM:SS`); older rows had `HH:MM`
  and gained `:00` in the migration — parse with `datetime.fromisoformat`.

## Parallel cycle, time budget (2026-10-09)
- `BOARDS_PARALLEL=true`: main.py spawns `main.py --board <name> --batch-id N` per
  enabled board; each has its own Chrome/profile and CDP port
  (CHROME_DEBUG_PORT + port_offset). The parent owns the lock, the scrape batch
  (ONE classifier request per cycle) and overrun chaining, forwards SIGTERM, and
  closes the cycle when the slowest child exits. Child logs: `scraper-<board>.log`
  (one writer per rotating file). Tests force BOARDS_PARALLEL=false so they can
  never spawn real boards (that once launched real Chrome against live sites).
- `BOARD_TIME_BUDGET_SECONDS=300` (core/board_budget.py): BoardTimeout is a
  BaseException so browser code's `except Exception` cannot swallow it; wrap
  every wait for a PERSON in `board_budget.paused()` (LinkedIn checkpoint,
  Indeed emailed code). Timeouts and board crashes alert once per episode
  (run-health checks `time_budget` / `board_run`), not every run.
  The child's budget state file (`<db>.<board>.budget`, polled by the parent)
  is replaced in one step (temp file + `os.replace`, 2026-10-24): a truncating
  write let the parent read `{}` at the end of a person wait, count the whole
  wait as active time and kill the board right after the solve.
- Chrome gets `CHROME_START_TIMEOUT_SECONDS` (60, was 30 until 2026-12-11) to open
  its DevTools endpoint, BEFORE the budget starts; past it the run fails "Chrome
  CDP endpoint never came up". On the PC's shared HDD a third of cycles start
  Chrome slowly (all boards at once, many 20-30 s); with 30 s, 22 runs failed on
  2026-12-11. The parent's outside kill limit (`main._child_limit`) is budget +
  start limit + 60 s grace, so a slow start never eats the grace.
- A wait for a PERSON never holds the cycle (branch `reliability/person-wait`,
  2026-10-10, live 2026-10-24; the night of Oct 9-10 twelve 10-min Indeed code waits froze every
  board for 130 min). The parent sees `paused_since` in the child's budget file
  (`board_budget.waiting_for_person`), DETACHES it (`main._detached`) and closes
  the cycle; the child keeps waiting with its Chrome. While one is detached the
  parent stays up and runs the next cycles itself on the grid (`_wait_for_tick`;
  ofelia skips ticks while the container runs), skipping that board and sparing
  its Chrome group in `kill_stray_chrome(keep_ports=...)`. After the wait the
  board ends its run `signed_in` WITHOUT scraping (`JobBoard.finish_after_person_wait`:
  its saves would land in a closed cycle); the next cycle scrapes it. When no
  board is detached any more the process exits and ofelia takes over. Signals
  stop detached children too; the budget still applies after the wait.
  deploy.sh waits while a board waits, and treats a board already stuck on a
  login before the switch as "unverified" (not a rollback).
- Telegram's shared session drops pooled sockets after 60s idle: Telegram closes
  idle keep-alives, and reuse failed the first send after every quiet spell.

## Cycle latency work (2026-10-09, deployed 22:54)
Reliability is priority no.1 (never miss a job), latency no.2. Measured against
the main baseline with `scripts/report_window.py --since/--until` (same metrics
for any window); staging runs use a COPY of a profile + DB, Telegram on a dead
port and logins disabled — never the production profile directly.
- Every finished job is saved at once (`JobBoard.save_now`, spiders' `on_job`):
  a run stopped by budget/signal/crash keeps its work; finish_scrape counts
  once; killed runs report what they saved. Safe for whole-cycle
  classification (enrichment waits for the batch to finish).
- LinkedIn and Indeed skip their separate login check: the spider's search
  page proves the session; the login check runs only after a signed-out
  landing, then the spider again (LinkedIn -3.3s, Indeed ~-10s per run).
- `install_cloudflare_fast_path()`: scrapling's solver waited up to 5s for
  networkidle BEFORE looking for a challenge on every solve_cloudflare fetch;
  now two looks (0s, 1s) with the solver's own detector, the real solver only
  for a challenge or unreadable page.
- (2026-10-24, branch `latency/indeed-turnstile-cap`) After clicking the
  Turnstile box the solver waited for networkidle with NO timeout = the page
  default (Indeed: 120s); Indeed never went idle, so 321 of 361 Indeed solves
  Oct 9-22 took 115-125s and held the whole cycle (it stopped on Indeed's side
  Oct 22 14:57 Cairo, solves 3-8s since; the cap guards a return). The real solver now runs
  against `core.browser._SolverView`, which caps that wait at
  `_CF_CLICK_IDLE_MS` (10s); the solver's own 10s clear-poll and retry follow
  unchanged. Still uncapped in scrapling 0.5.3 although upstream #524 was closed
  (the interactive click path calls `_wait_for_networkidle(page)`): keep the cap.
- (Superseded 2026-10-24 by the API window, Gotchas #13:) LinkedIn scrolled
  once to start the list load and read listing times from the page's own
  job-cards API response. Indeed polls for its jobcards blob instead of a
  fixed 2.5s.

## Deploy gate, pinning, alert rules (2026-10-10)
- Deploy only with `scripts/deploy.sh` (clean main == origin/main). It builds
  `rtjobs-scraper:candidate-<sha>`, runs the full offline suite + the scrapling
  contract check + a Chrome version check INSIDE the candidate (`--init`,
  networking off), switches only when no cycle runs and the next tick is >=20s
  away, then watches 2 cycles and rolls back (`rollback-<stamp>` tag) if a
  board is never ok, a run hits the contract/config error, a worker is down or
  cycles stall. User decision 2026-10-10: this gate instead of CI for now.
- Reproducible image: Chrome comes from the local base `rtjobs-chrome-base:<version>`
  (docker/chrome-base.Dockerfile, Python pinned by digest; Dockerfile
  `ARG CHROME_BASE`), Python packages from `requirements.lock` (pip freeze of the
  production image, used as constraints). Google only serves the current
  Chrome: a fresh machine must build the base, and gets today's Chrome.
- `core.browser.verify_scrapling_contract()` runs before our patches install:
  scrapling must be `SCRAPLING_VERSION` and every replaced/called internal
  must exist. Upgrading scrapling = re-verify the patches, bump the constant.
- Monitor alerts (core/pipeline_monitor.py, 2026-10-24): a lasting failure is
  re-sent every PIPELINE_ALERT_REMIND_SECONDS (3 h; "Pipeline: still failing —
  <check>", except classifier_budget) — Oct 21-23 LinkedIn was down 2.5 days
  after ONE alert. `scrape_result_<board>` now includes the run's error text, and
  (branch `reliability/monitor-confirm-twice`, 2026-10-24) follows the board checks'
  confirm rule: it fails only when the last CONFIRM_STREAK (2) completed runs are not
  ok, or FLAP_FAILURES (3) runs within the hour were, and the latest is still bad.
  Before, ONE degraded run alerted whenever the monitor polled before the next run
  finished (10:51 LinkedIn window_complete 27 of 28, healed at 10:54, nothing lost).
  (2026-10-26) When the board's own health alert already went out for a check that
  failed in its latest run (`_board_alerted`: scrape_health failing, last_alert_at
  set, last_seen_at >= that run's start), the monitor counts it as the episode's
  alert without sending: every LinkedIn episode used to arrive twice. Reminders
  still follow every 3 h; a board alert from an older run covers nothing.
  Every `notify_failure` logs `[alert] Sent: <subject>` / `[alert] NOT delivered:`
  in its process log (until 2026-10-26 a delivered alert left no trace).
  `board_quiet_<board>` (LinkedIn only, LINKEDIN_QUIET_ALERT_HOURS=6): runs ok
  (>= half the expected count) but no new job saved for 6 h — catches a search
  that silently returns nothing new (longest normal gap Sep 25-Oct 20: 3.2 h).
- Alerts (core/scrape_health.py): an episode alerts when a check fails
  `CONFIRM_STREAK` (2) times in a row or `FLAP_FAILURES` (3) times within an
  hour; single blips that recover stay silent. A confirmed episode that
  recovers before any alert got through sends one "failed and recovered"
  note (`pending_note`, retried until delivered). Recovered rows clear
  `last_alert_at`, so past alerts are not queryable there. The rule's state
  (streak, recent failures, note) is in `scrape_health_episodes`, NOT new
  `scrape_health` columns: older images INSERT into scrape_health positionally.
- A rollback never reverts `markup/` (prompt, selectors, blocklist): it is
  bind-mounted from the main checkout, so a merged prompt goes live at ANY
  worker restart, a rollback included (2026-10-24 14:54: the rolled-back image
  classified with the new prompt). Revert the file on main to undo it.
- The gate's "boards never ok" also fires for a board that was already
  degraded before the switch (2026-10-24: LinkedIn window_complete); only boards
  stuck on a login count as unverified. Re-run once that board has an ok run.
- Schema changes must keep the rollback image working: add tables, or add
  columns only to tables whose every writer (in the PREVIOUS image too) names
  its columns. Removing or renaming a column needs two deploys.
- `--preview` in the enrichment worker makes a REAL paid call; its spend is
  correctly booked against the daily budget (not a bug).
- Tests that check "process group gone" via `os.killpg(pid, 0)` need an init
  process to reap zombies: run the suite in a container with `--init`.

## Production host: Windows PC + WSL2 (2026-11-28)
- Why it moved: the laptop's NVMe started failing reads 2026-11-25 09:02 Cairo.
  At 09:45 `rtjobs.db` had 3 unreadable pages and the scraper, enrichment and
  monitor crash-looped on "database disk image is malformed". NOTHING alerted:
  the monitor needs the same database (backlog). Down until 2026-11-28 17:30
  Cairo (cycle 18880); jobs posted meanwhile are lost (Gotchas #4 trade-off).
- Recovery (docs/DEPLOYMENT.md has the details): every readable table copied into
  a fresh file; `scrape_batches` (unreadable root page) rebuilt from a raw copy
  with `sqlite3 .recover`. An empty `scrape_batches` would have hung enrichment
  for good (`b.status!='running'` on a missing row is NULL, so the batch is
  skipped forever). GNU tar zero-fills a damaged file from its first bad block:
  never rescue a damaged file with tar. A WAL database is read from a `:ro`
  mount only with `immutable=1` (plain mode=ro cannot create the -shm file).
- Docker Engine INSIDE WSL Ubuntu (get.docker.com), NOT Docker Desktop: Desktop
  runs containers in its own VM, its `network_mode: host` is opt-in and behaves
  differently (CDP on loopback, Gotchas #2), and it starts only after a Windows
  login. Docker Desktop's WSL integration stays off; `/etc/wsl.conf` has
  `[boot] systemd=true` (Docker starts with WSL) and
  `[interop] appendWindowsPath=false` (keeps Windows binaries off the PATH).
- Repo, venv and volumes live in the WSL filesystem: `~/RTJobs`, cloned with
  Ubuntu's git. Never `/mnt/c` (slow, wrong permissions for uid 1000) and never
  Git for Windows (CRLF breaks `docker/entrypoint.sh`). The folder must be named
  `RTJobs`: compose derives the `rtjobs_*` volume names from it.
- WSL must stay up: `.wslconfig` `[general] instanceIdleTimeout=-1` and
  `[wsl2] vmIdleTimeout=-1`, plus a Task Scheduler task at startup ("run whether
  user is logged on or not", the 3-day stop limit UNCHECKED) running
  `wsl.exe -d <distro> --exec sleep infinity`. Windows sleep/hibernate are off.
- `.wslconfig` also needs `[experimental] autoMemoryReclaim=disabled` (2026-12-19): WSL's
  default `dropCache` emptied the Linux page cache every ~15 min (`/proc/vmstat drop_pagecache`
  124 in 31.5 h, `pgsteal_kswapd` 0), so every container re-read its DBs, Chrome and profiles
  from the HDD (io "full" 52-71%). Changing `.wslconfig` needs `wsl --shutdown` AT THE PC
  (Tailscale runs inside WSL); stop Docker first so containers stop cleanly.
- Remote access: Tailscale runs INSIDE WSL (`tailscale up --ssh`). Deploy from
  anywhere: ssh in, `cd ~/RTJobs && git pull && scripts/deploy.sh`. CDP only
  through `ssh -L` (never expose 9222 on the tailnet). At the PC itself,
  Windows Chrome reaches localhost:9222 through WSL's localhost forwarding
  (default NAT networking; it is ignored in mirrored mode). Start Claude Code
  in `~/RTJobs` on the PC so it reads this file.
- The WSL disk is on an HDD by the user's choice (SSD space and wear, 2026-11-29);
  do not move it without asking. Measured cost vs the laptop (Nov 18-25):
  board_run p50 12s vs 4s, cycle p90 58s vs 22s, chrome_cold_start p90 12s vs
  0.4s; WSL io pressure "full" ~17% over 5 min, cpu pressure 0; network stages
  (job_list, search_page) unchanged. No cycle missed (max 102s of 180s), no job
  lost. WSL writes ~2.7 GB/h.
- Piped scripts need `docker exec -i`:
  `ssh <host> 'docker exec -i rtjobs-monitor-1 python -' < query.py`.

## Backlog (open items; history in docs/archive/IMPROVEMENTS-2026-08-to-10.md)
- An alert path that does not need the SQLite database: on 2026-11-25 the
  monitor crashed on the same unreadable DB, and the outage went unnoticed for
  ~10.5 h until the user saw it.
- Indeed job pages sent to sign-in (13% of Indeed jobs Dec 6-10 saved with only
  their snippet): FIXED 2026-12-11, branch `indeed/job-page-signin` (INDEED.md
  "Job pages sent to sign-in"): the board signs in from such a page and reads
  them. Watch `detail_status: unavailable` per day after the deploy.
- After `2c4a132` single small commits still hold the write lock up to ~6 s
  (boards) and 25 s (monitor, once) while the disk flushes (synchronous=FULL:
  one fsync per commit). The monitor commits each of its ~20 checks separately
  every minute (`report_checks`), even unchanged ones: one transaction per
  round would cut ~20 fsyncs/min. `synchronous=NORMAL` (no fsync per commit in
  WAL; the last commits can roll back on power loss, no corruption) is the
  user's call.
- The PC's disk is shared with the user's other projects (upwork-scraper read
  95 GB, fbscraper-telegram 49 GB by 2026-12-06; io pressure "full" 35-75%).
  Everything on the PC runs slower for it. Moving `rtjobs.db` to the SSD or
  limiting the other projects' IO is the user's call (asked 2026-12-06).
- pytest suite (+ CI later if more agents/people push): promote scripts/verify_*.py into `tests/`.
- DECIDED (user, 2026-10-09): no page 2 / saturation catch-up. More than 25
  new LinkedIn jobs inside one 3-minute interval is not expected (steady state:
  median 1, p99 4, max 10 per run); Gotchas #4 stands. Reliability work goes
  into not losing runs (immediate saves, fewer failure points) instead.
  (2026-10-24: LinkedIn now reads its whole recent window anyway, Gotchas #13.)
- DECIDED (user, 2026-10-24): no catch-up of the LinkedIn jobs missed during the
  Oct 21-24 outage; accepted loss.
- Retention for latency_events / runs / scrape_batches / enrichment_requests.
- LinkedIn `window_complete` gaps (2026-10-24): 13:03-14:57 Cairo every run served
  1-2 fewer distinct IDs than `paging.total` (each gap run needed an extra, empty
  page). The busy 14:00 hour's gaps were jobs served late (gone at 15:00, 40 of 40);
  ONE job counted since 13:03 was never served until it left the window = possibly
  missed. Logs could not tell a repeat across pages from a hidden job; branch
  `reliability/linkedin-window-diagnostics` adds per-page card counts and repeated
  IDs (no extra request) to the window_complete detail and the `job_list` latency
  row (`served`, `repeated`), live 2026-10-24 15:35. Repeats = pages shift (fix: overlapping pages); none and
  served < total = LinkedIn counts a job it does not list (needs another query).
  ANSWER (15:42-15:45, first gap after the deploy): `served [25,25,4,0]` /
  `[25,25,5,0]`, 0 repeated, total one higher = LinkedIn counts a job it does not
  list. Our paging cannot reach it; finding it needs a second query (another sort).
  DONE (`a89c078`, live 2026-10-24 16:44; Gotchas #13a): such gaps no longer
  alert, and one relevance-order page looks for the job. Check its `probe` field in the
  job_list latency rows: `found` non-empty = jobs the date order hid, now saved.
- Host Chrome vs container Chrome (159 since 2026-12-11): the hosted DevTools frontend can
  mismatch; use the URL printed by scripts/inspect_chrome.py.

## Enrichment and parser alerts (2026-10-03)
- Save raw data first with `boards.base.persist_jobs`; queued AI work is a row in
  `job_enrichments` in the same SQLite database. Never overwrite raw descriptions
  with AI output. Schema migration does not enqueue historical jobs.
- `ENRICHMENT_ENABLED=false` preserves single-channel delivery in `main.py` after
  Chrome closes. The worker owns classified delivery; both `ENRICHMENT_ENABLED` and the separate
  `CLASSIFIED_DELIVERY_ENABLED` flag must be true before posting classified jobs.
- Model/key: `CLASSIFIER_MODEL=openai/gpt-6-luna`; `OPENROUTER_API_KEY` accepts
  the existing `OPENROUTER_API` alias. Prompt/schema/taxonomy live in
  `markup/enrichment/`; channel IDs live only in `TELEGRAM_CHANNELS_JSON` in `.env`.
  API endpoints are configured by `OPENROUTER_BASE_URL` and `TELEGRAM_API_BASE_URL`.
  The job_family_v2 specification in EXPAND supersedes all old
  department/industry/Gulf/DeepSeek routing plans. No keyword-only classifier bypasses extraction.
- Cache keys include full relevant source content, model and prompt/schema
  version. Input caching is provider-managed and measured via usage details.
  Never cache fallback as successful classification. Reserve spend before calls.
- All spiders use `ScrapeHealth`: record checks during parsing, report once after
  the spider finishes. Errors alert TELEGRAM_FAILURE_CHAT_ID (TELEGRAM_TEST_ID
  alias). Repeated unresolved issues are suppressed across restarts; failed
  alert delivery is retried next observation. A later good card cannot erase an
  earlier failure in the same run. An unobserved check is not a recovery.
- Boards pass their `ScrapeHealth` instance into `scrape` and finish the run with
  `health.status`/`health.error`. Failed parser checks mean `degraded`, not `ok`,
  while valid partial jobs are still saved. LinkedIn's checks are API-based
  (Gotchas #13): shape (`search_structure`, `detail_content`), `window_complete`,
  `window_filter` (cards older than 3 h = time filter ignored), `listing_times`.
- LinkedIn keeps pre-navigation diagnostics for its landing page. Keep
  `page_setup` async/awaitable. Do not retry login/checkpoint or HTTP
  401/403/429 responses. A posting record must carry the requested job's ID
  (the API-era version of "require the requested job's title link").
- Routing rules (user, 2026-10-24; prompt.txt): AI-training gigs follow the
  expertise they require (only no-profession annotation -> content/ai_data_annotation);
  selling titles -> Sales and call-center/customer-service titles -> Customer Service
  whatever the duties lean to; office cashier -> Finance/treasury, point-of-sale ->
  Retail; drivers/couriers -> Logistics; junk, unrelated-description and "Owner"
  self-listing posts -> other (they had filled General Management). Short/empty/
  boilerplate descriptions are NOT junk. Results in docs/classifier-validation.md.
- Review-driven rules (user OK 2026-12-19, prompt `619d0282c222b1ee`, live 07:26): Claude reviewed all
  3,812 uncertain jobs; spam (status titles like Owner/Member/Voluntee, another company's
  vacancy under an unrelated school/government/brand page, profiles, franchise/partner
  schemes) -> other, never founder_owner; LinkedIn's generated or unfilled template text
  under a professional title routes by the title; a CLOSE CALLS block (agency account
  managers -> Marketing, scripted contact-center support/QA -> Customer Service, selling
  titles stay Sales at BPOs, "TA" = talent acquisition, reservations -> Hospitality, homes
  for gap jobs). No new family (each needs a channel); 3 specializations: science_research
  agriculture_agronomy, education_training sports_fitness, software_engineering
  hardware_chip_design, in taxonomy.json AND schema.json (schema_version stays
  job_family_v2). A/B on luna vs the old prompt RE-RUN (744 jobs): 471 vs 303 right.
- User direction 2026-10-04: after staging tests, clean/push and enable production
  classification AND channel delivery. There are 25 named families plus `other`.
  Route only by job_family; employer_sector is analytics-only. All 26 channel
  IDs and bot posting permissions passed the read-only audit on 2026-10-04.
  Never enable delivery based only on bot permissions.
- `.env.example` contains blank credentials/channel values and safe defaults.
  Never add deployment IDs, credentials, exports or authenticated captures to Git.
  Parser fixtures contain only public job fields; runtime snapshots remain ignored.
- The user removed legacy `dataanalysis/` to start fresh. Current analytics use
  `core/analytics.py` and `scripts/report_enrichment.py`; do not recreate old
  department-based extraction, backfills or charts. Raw production jobs remain.
- Preserve explicit title seniority: validation must not recalculate it from
  experience. Require valid family/specialization pairs and Low/Other review flags.
  Old industry rows become obsolete, not reinterpreted or automatically requeued.
- Check required structures and source text, not optional salary/recruiter fields.
  All-seen pages are healthy. Indeed detail-cap snippets are deliberate partial
  data, not proof of a structural failure. Preserve cards after failed requests.
- Snapshots strip script tags, but hidden `<code>` elements can retain embedded
  account JSON. Keep them local; never paste account state into Telegram or
  commit authenticated page captures. Use minimal fixtures for offline checks.

## Whole-cycle batching and local monitoring (2026-10-04)
- User requires every uncached job from one completed scrape cycle in ONE
  completion request, with no 25-job cap. `scrape_batches` links all boards;
  `main.py` owns the cycle boundary and scraper lock. Never classify mid-cycle.
- `enrichment_requests` records shared usage once. Validate exact output IDs and
  cardinality before atomic publication. No automatic single-job splitting.
- Network, provider, schema and budget failures stay pending; never fabricate
  Other. Retry indefinitely with bounded delay; reserve cost before each call.
- `delivery` is separate from `enrichment`; both flags still gate posting.
  Each worker owns its process lock. `monitor` independently sends deduplicated
  local alerts; external outage monitoring is explicitly deferred by the user.
- Run `scripts/verify_pipeline.py` (also included in verify_offline.py) for the
  >25-job single-request test, cycle boundaries, failures, cost accounting,
  concurrent delivery and alert deduplication. See docs/PIPELINE.md.

- Whole-cycle update deployed at 23:06 Cairo (application `771d456`). First live
  cycle: 8 jobs in one completion request, 8 correctly delivered, all boards ok,
  monitor healthy. Image `rtjobs-scraper:production-whole-batch-20261004`; prior
  `production-family-v2` is retained. See docs/DEPLOYMENT.md for exact timings.

- 2026-10-08 18:33 Cairo: deployed `d6fae84` (UTC clock + migration, LinkedIn
  login safety, classifier limits, first-page-only 3-min schedule, entrypoint
  SIGTERM fix, CDP hardening). Image `production-utc-speed-20261008`; DB backup
  `/data/backups/rtjobs-pre-utc-20261008-1832.db`. See docs/DEPLOYMENT.md.

- 2026-10-09 16:50 Cairo: parallel boards + reposts + LinkedIn cache/scroll fixes
  live (`962dbf0`, image `production-linkedin-scroll-20261009`); quiet cycles
  ~25s. See docs/DEPLOYMENT.md.
- 2026-10-09 22:46 Cairo: HOTFIX clean Chrome quit (cookies persist) on top of
  `962dbf0`: tag `deploy/hotfix-clean-quit-20261009`, image
  `hotfix-clean-quit-20261009`.
- 2026-10-09 22:54 Cairo: main `726a07e` deployed (image
  `production-main-726a07e-20261009`): cycle-latency work + NaukriGulf; NaukriGulf
  enabled 22:56 (profile seeded from the supervised staging profile). First 2.5 h:
  cycle p50 12s (was 31s), all 71 new jobs delivered. See docs/DEPLOYMENT.md.

- 2026-10-10 18:30 Cairo: main `cf7db61` deployed with scripts/deploy.sh (image
  `production-cf7db61-20261010-1828`, rollback `rollback-20261010-1828`): deploy
  gate, pinned Chrome/deps, scrapling contract, confirm-twice alerts. See docs/DEPLOYMENT.md.
- 2026-10-24 08:12 Cairo: main `c7a706b` deployed with scripts/deploy.sh (image
  `production-c7a706b-20261024-0810`, rollback `rollback-20261024-0810` = cf7db61,
  whose LinkedIn cannot read the AI page: set LINKEDIN_ENABLED=False with it):
  person-wait + LinkedIn API window + monitor reminders. See docs/DEPLOYMENT.md.
- 2026-10-24 10:35 Cairo: main `0b8347a` deployed (image
  `production-0b8347a-20261024-1033`, rollback `rollback-20261024-1033` = c7a706b):
  atomic budget file (F3), reservation release rule (F1), Indeed Turnstile
  post-click cap, Mindrift blocked. See docs/DEPLOYMENT.md.
- 2026-10-24 15:05 Cairo: main `4b43f80` deployed (image
  `production-4b43f80-20261024-1503`, rollback `rollback-20261024-1503` = 0b8347a):
  monitor scrape_result confirm rule, classifier routing rules (prompt
  `471001db34d1b320`, live from 14:57: see the rollback note in Deploy gate).
  First attempt rolled back on a pre-existing LinkedIn window_complete gap.
- 2026-10-24 15:35 Cairo: main `65113da` deployed (image
  `production-65113da-20261024-1533`, rollback `rollback-20261024-1533` = 4b43f80):
  LinkedIn window diagnostics (`served`/`repeated` per window).
- 2026-10-24 15:50: images older than c7a706b deleted (oldest rollback target now
  `rollback-20261024-1033` = c7a706b); see docs/DEPLOYMENT.md.
- 2026-10-24 16:44 Cairo: main `a89c078` deployed (image
  `production-a89c078-20261024-1639`, rollback `rollback-20261024-1639` = 65113da):
  LinkedIn count-ahead (no alert for <= 3 short, relevance probe), NaukriGulf
  ERR_NETWORK_CHANGED retry, dead-code cleanup, ruff in deploy.sh.
- 2026-10-26 18:39 Cairo: main `afc7341` deployed (image
  `production-afc7341-20261026-1837`, rollback `rollback-20261026-1837` = a89c078;
  the USER ran deploy.sh: auto mode blocks Claude from production deploys):
  LinkedIn count-ahead limit 5, monitor no longer repeats a board's alert
  (reminders kept), `[alert] Sent:` log lines, Indeed bot-check prompt wording +
  next-attempt time, no ForceReply attempt in channels.
- 2026-11-28 Cairo, first day on the PC host ("Production host" above): 17:30
  production restarted from the restored data on the moved `afc7341` image.
  ~19:14 `54b57d8` (log the shape of ID-less job-list entries) was switched in
  and rolled back by the gate after two cycles (LinkedIn still failed `card_ids`
  in both: the known already-degraded case). ~19:25 `aaa4e1c` deployed (image
  `production-aaa4e1c-20261128-1922`, rollback `rollback-20261128-1922` =
  afc7341): LinkedIn's inline message card is a notice, not a job (Gotchas #13a);
  LinkedIn ok since.

- 2026-12-06 03:57 Cairo: main `ec823a7` deployed (image
  `production-ec823a7-20261206-0352`, rollback `rollback-20261206-0352` = aaa4e1c):
  Indeed's emailed code is read from the mailbox through the Apps Script relay
  (INDEED.md "Automatic sign-in code"); first automatic sign-in 04:23 (35 s, no
  prompt). Two earlier gate runs failed on timing tests on the busy HDD. See
  docs/DEPLOYMENT.md.
- 2026-12-06 13:47 Cairo: main `2c4a132` deployed (image
  `production-2c4a132-20261206-1341`, rollback `rollback-20261206-1341` = ec823a7):
  database lock waits never crash a worker (section below). Gate and both
  watched cycles passed on the first run.
- 2026-12-11 03:58 Cairo: main `314fe99` deployed (image
  `production-314fe99-20261211-0356`, rollback `rollback-20261211-0356` = 2c4a132):
  tests wait on events + gate on tmpfs ("Offline testing"), fresh `current_*`
  fixtures, Indeed sign-in refusal as a run-health check (PR #3, INDEED.md). Gate
  (51 checks, 2 min on the HDD) and both watched cycles passed on the first run.
- 2026-12-11 14:46 Cairo: main `b439261` deployed (image
  `production-b439261-20261211-1441`, rollback `rollback-20261211-1441` = 314fe99):
  Indeed job pages sent to sign-in are read after signing in; job-page identity
  from the page's own URL (INDEED.md). Gate and both watched cycles passed first run.
- 2026-12-11 16:27 Cairo: main `a3e9708` deployed (image
  `production-a3e9708-20261211-1623`, rollback `rollback-20261211-1623` = b439261):
  Chrome 151 -> 159.0.8154.58, Python 3.13 -> 3.14.11 (= the dev venv),
  scrapling[fetchers] (68 -> 26 packages). Tested first on profile copies (all four
  boards, live sites). A rollback to Chrome 151 must restore the profiles from
  `~/rtjobs-profile-backup-chrome151-20261211-1622` (docs/DEPLOYMENT.md).
- 2026-12-11 20:37 Cairo: main `8fa4842` deployed (image
  `production-8fa4842-20261211-2035`, rollback `rollback-20261211-2035` = a3e9708, same
  Chrome 159: no profile restore): scrapling 0.5.3 (patchright 1.64.4; RemoteSession
  default context replaces our start() patch, Gotchas #2), newest packages, Chrome
  start limit 30 -> 60 s. Tested first on profile copies (all four boards, live sites).
- 2026-12-19 07:26 Cairo: main `e32ff3f` deployed (image
  `production-e32ff3f-20261219-0723`, rollback `rollback-20261219-0723` = 8fa4842; Claude ran
  deploy.sh at the user's request): review-driven classifier rules, prompt `619d0282c222b1ee`
  (Enrichment section). Same morning the PC's `.wslconfig` got `[experimental]
  autoMemoryReclaim=disabled` (Production host).

## Database lock waits (2026-12-06, `6153060`, live 13:47 Cairo)
- Symptom: workers crashed on `sqlite3.OperationalError: database is locked` and
  Docker restarted them (17/17/9 delivery/enrichment/monitor 2026-11-28 to 12-06,
  then 10/8/2 in the 9 h after the 03:57 deploy). Every crash was the heartbeat
  (`touch_worker`) giving up after the 30 s busy timeout. Not the internet: no
  network-error run within 10 min of any of 15 crashes.
- Cause, measured with a read-only `/proc/locks` watcher on the PC (who holds
  SQLite's WAL write lock, byte 120 of `rtjobs.db-shm`): `main.py --scheduled`
  held it 41.6 s in `db.init_db`, which every 3-min cycle ran in full under
  BEGIN IMMEDIATE, scanning `job_enrichments` (114 MB; 0.04 s warm, tens of
  seconds cold on the busy HDD). 9 of 15 crashes came 1-3 s after a cycle's
  `process_start` (logged right after init_db).
- Fix: `init_db` runs its full step only when the fingerprint of `core/db.py`
  (+ ENRICHMENT_SCHEMA_VERSION) differs from the one stored in pipeline_state
  `schema` (first start after a deploy that touched db.py, or `force=True`);
  otherwise one read, no write lock. Tests that re-run migrations pass
  `force=True`. Busy timeout 30 -> 300 s (`DB_BUSY_TIMEOUT_SECONDS`). A lock
  error that still gets through: heartbeat skipped, `mark_notified` retries
  forever (it runs after the Telegram send: a crash there = duplicate post),
  worker loops log and retry next round; other database errors still raise.
- The monitor's LinkedIn quiet check read `MAX(scraped_at)` over every LinkedIn
  row each minute (`scraped_at` sits after the description, in overflow pages:
  8.6 GB read in 9 h); it now takes MAX(id) from the covering source index and
  reads that one row (6 ms). `ORDER BY id DESC LIMIT 1` is NOT enough: SQLite
  sorts after reading every row (42.8 s cold).
- The WAL and -shm files were deleted and recreated whenever the last
  connection closed (no process kept one open: 32 times in 37 min), each time a
  full checkpoint under an EXCLUSIVE lock (~1 s holds seen). Each long-running
  worker now holds one idle connection (`db.kept_open()`, never a transaction),
  so the WAL stays and checkpoints run in small steps (wal_autocheckpoint).

## Immediate queue notifications
- After committing a complete scrape cycle, notify `enrichment`; after committing
  validated results, notify `delivery` via `core/wakeup.py`. Notifications must
  never precede commits or block producers. SQLite remains the durable queue.
- Workers bind the Unix socket in the shared data volume under their existing
  process lock, before the startup scan. Clear hints BEFORE scanning SQLite to
  avoid losing a commit between an empty scan and the wait. Keep bounded recovery
  polling, retry deadlines and whole-cycle batching; never send jobs in a hint.
- `scripts/verify_wakeup.py` tests real IPC between processes, commit visibility,
  immediate delivery, missed notifications, restart, backoff and shutdown. It is
  included in the full offline suite and needs permission for local Unix sockets.

- Immediate notifications deployed at 23:21 Cairo (`d1d8fb2`), image
  `production-immediate-dispatch-20261004`. First live verification: cycle
  completed and its 4-job request started in the same recorded second; results
  saved 14 seconds later and all 4 delivered by the following second.

## Latency, travel and budget lessons (2026-10-08)
- Travel (laptop suspend/disconnect, Oct 7-8) stranded dead keep-alive sockets
  in the enrichment worker's long-lived `requests.Session`: every cycle's
  first classify attempt failed `ConnectionError`, the 2-min retry succeeded.
  `Enricher` now discards pooled connections after any ConnectionError
  (`_discard_pooled_connections`); timeouts keep their budget reservation (may
  still be billed), connection-level failures release it. Previously every
  failed attempt kept its ~$0.02 reservation and ~45 flaky attempts leaked
  ~$0.95 of the $1 daily budget, deferring 200 jobs to midnight.
  2026-10-24 (code review F1): the release rule is "the provider provably did
  not bill": nothing sent (`classify.RequestNotSent`, e.g. no API key; a
  connection failure; the request's audit row failed to write) or an HTTP
  error status. Timeouts, broken bodies and 2xx answers that fail validation
  keep the reservation. A kept reservation is never lost money, but enough of
  them pause classification until midnight (`daily_budget_exhausted`).
- Latency instrumentation is mandatory infrastructure, not optional logging:
  `core/timing.py` (`stage`/`timed`/`record`) writes one `latency_events` row
  + one parseable `LATENCY source=.. stage=.. seconds=..` INFO line per stage
  (chrome cold start, login/checkpoint, search pages, detail panels, human
  delays, persist, enrichment/delivery queue pickup, classify request,
  publish, delivery batch). Recording is best-effort and must never raise
  into the pipeline. Aggregate with `scripts/report_latency.py` (stage
  stats, saved->delivered per job via `jobs.notified_at`, scheduler-grid
  boot delay); it has offline coverage in `scripts/verify_pipeline.py`.
- Scraper logs persist in the volume now (`LOG_FILE=/data/logs/scraper.log`
  on the one-shot service) so run history survives `docker start` cycles.
