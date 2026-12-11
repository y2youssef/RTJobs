# INDEED.md — Indeed board scraping notes

Strategy: poll a single search URL (sorted by date), no pagination.
Login-gated: keep the persistent-profile session alive, re-login by email
code when it expires (see "Login" below). Dedupe via `jobkey` against
`seen_ids`; fetch `/viewjob?jk=` only for NEW jobs.

## Search URL (single source of truth)
https://eg.indeed.com/jobs?q=&l=مصر&radius=100&sort=date&vjk=992741b34fe51afd

- The current anonymous flow is login-gated even on page 1; use the saved session.
  This board still polls only one page.
- First page holds ~15 jobs (newest first). `sort=date` keeps new jobs at top.

## Gating
- Plain curl with CF cookies → 403 "Security Check" (Cloudflare captcha).
- Must use scrapling stealth session with `solve_cloudflare=True`, persistent
  profile (cf_clearance), CDP pattern like the other boards.
- Turnstile solves used to take exactly ~2 min (321 of 361, Oct 9-22): the
  solver's post-click networkidle wait had no timeout, so it ran to the 120s
  page default. The last one was Oct 22 14:57 Cairo; since then Indeed's page
  goes idle and solves take 3-8s even without the fix. Capped at 10s since
  2026-10-24 (`core.browser._SolverView`, AGENTS.md "Cycle latency work") in
  case the never-idle page returns. A solve still >60s = look at the solver.
- Since ~Oct 2026 Indeed is LOGIN-GATED for anonymous sessions: even after a
  solved turnstile it 403-redirects to
  `/account/login?branding=login-required&from=bot-detection-anonymous`.
  Scraping requires the logged-in profile session (see "Login").

## Login (Telegram-assisted email codes)
- Flow (boards/indeed/login.py, verified live Oct 2026): search page ->
  302 to `secure.indeed.com/auth` -> fill `INDEED_EMAIL` -> Continue ->
  click "Sign in with a code instead" (`a#auth-page-google-otp-fallback`)
  -> type the emailed 6-digit code -> verify via homepage
  (`"isLoggedIn":true` / logout link). One-time per session; cookies persist
  in the `indeed_profile` volume like LinkedIn.
- When it runs: the spider loads the search page first; the login check
  (`IndeedBoard._login_check`, the same search URL + `ensure_logged_in`) runs
  only after the spider landed logged out, then the spider runs again. A
  logged-in run loads the search page once (it used to load it twice).
- Code round-trip: the run prompts the failure channel (plain text; ForceReply
  only where `getChat` says the chat is not a channel — channels reject it
  with "inline keyboard expected") and long-polls Bot `getUpdates`
  (`timeout=30`, `allowed_updates=[message, channel_post]`) up to
  `INDEED_CODE_WAIT_SECONDS`. Reply in the channel or DM the bot — a reply
  to the prompt is matched first, any 6-digit message is fallback. Offset is
  persisted (`telegram_update_offset`); the window opens at alert time so
  stale codes are never consumed. A missed code cools down 30 min, then the
  next run starts a fresh episode (fresh code + fresh prompt): one prompt
  about every 42 min until a code arrives. The "code missing" alert names the
  time of the next attempt; a code sent before then is ignored.
- Every logout logged since Oct 10 was `from=bot-detection-anonymous` (6
  episodes). The first five ended only with a code; the Oct 25-26 one
  (23:33-01:24, no reply) cleared WITHOUT a code right after the host's WiFi
  dropped and reconnected (01:17-01:22, probably a new public IP), on the same
  profile. So it is not necessarily an expired session: the prompt says
  "Indeed sign-in needed (bot check)" for that reason (`login.redirect_reason`)
  and mentions the reconnect; other reasons keep "session expired".
- The wait does not hold the other boards: the cycle closes without Indeed
  and the next cycles run LinkedIn/Wuzzuf/NaukriGulf on schedule while Indeed
  keeps its Chrome and waits. After the code the run ends `signed_in` (no
  scrape); the next cycle scrapes Indeed (main.py `_detached`).
- Gotchas:
  - Navigate with ONE in-browser `page.goto` (page_action), NOT the
    engine's redirect chain: the engine follows the 307/302 to
    `secure.indeed.com` as a separate fetch and the dispatcher 400s on the
    cookieless `;jsessionid` URL. If a landing still carries `;jsessionid`,
    re-request the stripped URL (session cookie now set) — this flips
    400 -> 200 (verified live).
  - A VALID session can also be bounced by the bot check (Cloudflare
    "verify" click) to `secure.indeed.com/auth;jsessionid=...&from=bot-detection-anonymous`,
    which answers HTTP 400. Going BACK returns to the requested page with the
    fresh cookies (user finding, Oct 2026): `login.bounce_back` (login check)
    and `scraper._bounce_back` (search/detail pages) do that before judging
    the URL, so this never starts the emailed-code login or a logged_out stop.
    Only a page that is STILL on the auth servlet after Back counts as logged out.
  - After code submit, wait until the URL LEAVES the auth page (OAuth dance
    via postauthfunnel, up to ~90s) before judging — an early check misreads
    a mid-flight redirect as a rejection.
  - `secure.indeed.com/auth` challenge pages are titled "Security Check"
    (not "Just a moment") — the settle helper watches for both.
  - Spider safety net: auth-redirect/block-page mid-scrape sets flags
    (`logged_out`/`blocked`) instead of grinding turnstiles; the board
    alerts once per episode (see `mark_logged_out` / `mark_blocked_page`).
  - Indeed can refuse the email step itself: 2026-12-11 00:03 (right after a
    bot-check redirect) the form answered "Something went wrong. Refresh the
    page and try again." so the code link never showed, and the run alerted
    "Indeed login layout changed". The 00:06 run found the session still valid
    and scraped normally. Now a visible error after the email step (texts in
    selectors.json `login.signin_errors`, matched in the rendered text only, so
    a hidden template never counts) logs a warning, saves a snapshot and fails
    the run-health check `signin_refused` (core/scrape_health): "Indeed
    sign-in error" goes out on the 2nd refusal in a row or the 3rd within an
    hour, a failed send is retried at the next refusal, and a sign-in that gets
    past the email step or any good Indeed run closes the episode. The
    monitor's own "2 failed runs" alert counts that alert instead of sending a
    second one (`_board_alerted`). A missing code link WITHOUT such a message
    still alerts "layout changed" at once.

## Automatic sign-in code (mailbox relay, 2026-12)
- Why: every logout needed a person to read the email and reply on Telegram.
  Oct 10-26 there were 6 episodes; the night ones lasted 7-9 h (one prompt
  every ~42 min, Indeed down meanwhile). The night of 2026-12-05/06 sent codes
  at 01:32, 02:17 and 02:59 Cairo with nobody awake.
- How: `scripts/indeed_code_relay/` is a Google Apps Script web app that runs
  inside the Gmail account receiving the codes. `boards/indeed/code_relay.py`
  POSTs `{"secret", "since"}` (since = the moment the run clicked "Sign in with
  a code instead") every 5 s for up to `INDEED_CODE_RELAY_WAIT_SECONDS` (120);
  the relay answers ONLY the 6-digit code of the newest genuine sign-in email
  received after `since`. The run types it in; no Telegram prompt. When the
  relay is unset, refuses, errors 3 times or finds nothing in time, the
  Telegram prompt goes out as before and says why ("Automatic code: ...").
  Each relay wait is a `login_code_relay` latency row (`found`, `reason`). The
  wait sits inside `board_budget.paused()` like the Telegram wait, so the cycle
  closes without Indeed and the next cycle scrapes it (person-wait rules).
- The email (seen 2026-12-06): From `Indeed <login@indeed.com>`, Subject
  `Sign in to Indeed with code: 123456`, body `Your Indeed code is 123456.`,
  DKIM selector `otp`, sent via SendGrid (em724.indeed.com).
- Relay rules (Code.gs; offline checks in scripts/verify_offline.py
  `verify_indeed_code_relay`): read-only Gmail scope (appsscript.json); only
  `login@indeed.com` with DMARC pass for indeed.com in the TOP
  Authentication-Results header (Gmail's own; forged copies below are
  ignored); only Indeed's exact subject/body wording (job alerts carry 6-digit
  salaries); only mail received after `since` - 2 min (clock skew) and at most
  15 min old; secret in Script Properties, compared in constant time; POST
  only; wrong secret = `{"ok": false}` with no detail; nothing logged.
- Setup (owner, at script.google.com in the receiving Gmail): new project;
  Project Settings -> show appsscript.json; paste Code.gs + appsscript.json;
  run `setup` (grants read-only Gmail, prints the secret ONCE: never paste it
  anywhere but .env); `debugLatest` shows the newest sign-in emails with every
  digit and address masked; Deploy -> New deployment -> Web app, Execute as Me,
  access Anyone. Put the Web app URL and the secret in the production `.env`.
  After editing Code.gs: Deploy -> Manage deployments -> edit -> New version
  (the URL stays). `scripts/check_code_relay.py [minutes]` tests it without
  printing the URL, secret or code (and checks a wrong secret is refused).
- Kill switches: change `RELAY_SECRET` in Script Properties, archive the
  deployment, or revoke the script under Google Account -> Security ->
  Third-party access. Any of them = codes via Telegram again.
- Risk accepted (user, 2026-12-06): whoever holds the URL + secret can read
  Indeed sign-in codes (= the Indeed account, not the mailbox). Both live only
  in `.env` on the production host, which already holds the signed-in Indeed
  profile.

## Data sources in HTML

### 1. Search page — job cards blob
Marker: `window.mosaic.providerData["mosaic-provider-jobcards"] = {...};`
Path: `metaData.mosaicProviderJobCardsModel.results` (array)
Fields per job:
- `jobkey` (Indeed unique id → external_id)
- `displayTitle` / `normTitle` (title)
- `company`
- `formattedLocation` / `jobLocationCity` (location)
- `extractedSalary` → {max, min, type} e.g. {"max":50000,"min":18000,"type":"MONTHLY"}
  - CAVEAT: some jobs have `{"currency":"","salaryTextFormatted":false}` → None
- `jobTypes` (array, e.g. ["Full-time"])
- `pubDate` / `createDate` (unix ms → posted_at)
- `snippet` (short HTML summary)
- `viewJobLink` (relative URL)
- NOTE: this blob only covers the visible page (~15 jobs); requires page 2+ for more

### 2. View job page `/viewjob?jk={JOB_KEY}` — full description
Fetch only for new keys (dedupe first). Three supported embedded sources.
Current pages (capture of 2026-12-11, `markup/indeed/current_detail_*`):
`_rootProps.preloadedVJData` is null and the job sits in `window.__APOLLO_STATE__`
(not parsed); the description, location, job types and expiry come from the
JSON-LD below. Which job a page shows is then named only by `_rootProps`
`normalizedViewJobUrl` / `url` (`jk=`): a page for another job is not used.
Where `_rootProps` exists, `_initialData` is JavaScript and is not parsed (it
logged "Could not parse embedded JSON" on every job page until 2026-12).
- `window._rootProps.preloadedVJData` (verified live October 2026):
  `jobInfoWrapperModel.jobInfoModel.sanitizedJobDescription`, header location,
  `salaryInfoModel`, and `jobKey`. In this layout `_initialData` is JavaScript
  referring to `_rootProps`, not strict JSON. Parse `_rootProps` directly.
- `window._initialData = {...};`
  Path (VERIFIED on real viewjob capture, Aug 2026):
  `hostQueryExecutionResult.data.jobData.results[0].job`
  - `description.text` — clean plain-text description (PRIMARY)
  - `description.html` — HTML variant
  - `location.latitude` / `location.longitude` / `city` / `formatted`
  - `url` (canonical), `jobTypes` [{label}], `sourceEmployerName`,
    `datePublished` (unix ms, matches search `createDate`)
  - NOTE: the older `autoOpenTwoPaneViewjobResponse.body.` prefix exists on
    the SEARCH page's two-pane blob; the viewjob page uses the bare
    `hostQueryExecutionResult...` shape. Parser tries both.
- `<script type="application/ld+json">` (Schema.org JobPosting)
  - `title`, `hiringOrganization.name`, `jobLocation`, `description` (HTML),
    `baseSalary.value.{minValue,maxValue,currency}`, `datePosted` (ISO) — good
    fallback for description and a supplement for salary, employment types,
    location/country, remote work and expiry even when another source supplied
    the description. Require `@type=JobPosting` and reject conflicting job keys.
- Job pages sent to sign-in (2026-12-11): sometimes the viewjob request is
  redirected to `secure.indeed.com/auth?...&from=bot-detection-anonymous`
  ("Sign In | Indeed Accounts") while the search page still loads. It is the
  first sign of a dropped session: in 90 of 92 such runs (logs Nov 13-Dec 11)
  every job page of the run went to sign-in, and since Dec 5 the search page
  itself followed 0-2 minutes later (then the normal sign-in, automatic with
  the code relay). Until 2026-12-11 those jobs were saved at once with only
  their search snippet (`detail_status: unavailable`): 4.6% of new jobs in
  November, 13% Dec 6-10, 31% Dec 1-10 before the relay. Now the spider holds
  such a card (`scan_detail_page` -> `signin_jobs`, not saved, not a parse
  failure) and the board signs in starting from that job page
  (`_login_check(cdp, signin_url)` -> `ensure_logged_in`: a page that now loads
  normally needs no sign-in), then runs the spider again, which reads the
  held jobs (still new). A failed sign-in keeps the cards with their snippets
  (the run is degraded); in a code cooldown or without INDEED_EMAIL the spider
  keeps them itself (`keep_signin_cards`, a failed `detail_description` check,
  as before). After a wait for a person the run saves nothing (the cycle
  closed); the cards are still new next cycle. Signed-in search cards carry an
  empty snippet: a card kept this way can have an empty description.

## Extraction approach
- Marker regex + `json.JSONDecoder().raw_decode(html, start)` — NOT
  non-greedy `({.*?});` regexes: nested braces break them.
- `re.search(r'window\.mosaic\.providerData\["mosaic-provider-jobcards"\]\s*=\s*', html)`
  then let the JSON decoder identify the object boundary, including nested braces.
- Use `page.content()` (stealth isolated contexts kill `evaluate`, learned on Wuzzuf).

## Poll frequency / "never miss" math
- Miss condition: >15 new jobs posted within one poll interval.
- Nominal capacity = 15 jobs/interval = 7,200 jobs/day at 3-min polling.
  This assumes every run completes on schedule and all slots are new listings;
  it is not a guarantee of coverage.
- Caveats: sponsored jobs occupy top-15 slots (smaller capacity); bursts
  (batch postings) could exceed 15/interval. Mitigation candidates: tighter
  polling (CF burn/rate-limit risk), or accept edge case.
- Health signal: log newest `pubDate` per run; deltas between runs should stay
  small — if not, margin erodes.

## Job dict mapping
source="indeed", external_id=jobkey, title=displayTitle, company=company,
posted_at=createDate (ms→local `YYYY-MM-DD HH:MM`, TZ=Africa/Cairo; NOTE:
`pubDate` is normalized to midnight — always prefer `createDate`),
description=viewjob description.text (fallback ld+json / search snippet),
link=https://eg.indeed.com/viewjob?jk={key} (canonical — drop the token-laden
`viewJobLink` query string), extra={location, salary min/max/type, jobTypes,
snippet, latitude/longitude}, scraped_at. `description_truncated` remains true
until a full detail description is parsed; `description_source` is either
`search_snippet` or `detail`. `detail_status` identifies `unavailable` or
`fetch_failed`. Failed detail requests retain the raw search card. Every new
card on the page gets a detail fetch (the former ten-detail cap was removed);
failed details are not retried later because those job keys are saved.

## To verify (implementation phase)
- Offline fixtures in `markup/indeed/`: search page capture + 1 viewjob capture
- `_extract_jobs(search_html)` → 15 jobs, non-empty fields
- `_extract_detail(viewjob_html, expected_key)` → full text + metadata
- Confirm sponsored count in top-15 on real capture.

`scripts/verify_offline.py` covers both the older `newjob_sample.html` and
current `standalone_job_sample.html` fixtures, including salary, employment
types, mismatched job identity and failed-request card retention. Live validation
on 2026-10-03 parsed 15 search cards and three current detail pages per audit;
this sample verifies the parser paths, not site-wide completeness.
