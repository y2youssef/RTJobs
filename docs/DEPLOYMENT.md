# Production deployment — 2026-10-04

Classification and job-family delivery were enabled at 16:42 Cairo time after
the user authorized cleanup, push and production activation. Application code
commit: `7c912f0`. Image tag: `rtjobs-scraper:production-family-v2`.

## Active configuration

- `ENRICHMENT_ENABLED=true`
- `CLASSIFIED_DELIVERY_ENABLED=true`
- `CLASSIFIER_MODEL=openai/gpt-6-luna`
- `CLASSIFIER_DAILY_BUDGET_USD=1`
- All 26 unique family destinations configured in private `TELEGRAM_CHANNELS_JSON`.
- API credentials, channel IDs and configurable API base URLs live in `.env`.
- `ofelia` starts the one-shot scraper every six minutes. The separate
  `enrichment` service classifies whole completed scrape cycles in one request.
  `delivery` posts saved results independently; `monitor` checks local pipeline
  health and alerts. All three services run without Chrome.

Public `.env.example` keeps activation disabled and credentials/IDs blank.
Historical jobs are not automatically queued or reclassified.

## Verified rollout

The scheduler was paused between scrape runs. A consistent SQLite backup and
environment backups were saved outside the repository under
`~/.local/state/rtjobs/backups/`. The migration preserved all **38,794** existing
raw jobs, 92,077,418 description characters and 38,794 delivery acknowledgements.
The historical enrichment queue remained empty; SQLite quick_check passed.

The first production run completed all three boards with `ok` status:

| Source | Newly saved jobs | Outcome |
|---|---:|---|
| LinkedIn | 8 | Parsed and saved |
| Wuzzuf | 5 | Parsed and saved |
| Indeed | 0 | Cloudflare challenge solved; 15 cards already seen |

The worker classified and delivered all **13/13** new postings across **11 job
families**. Each SQLite delivery acknowledgement was checked against the expected
family destination. All results were ready, with no model-failure fallbacks.
Provider-reported cost was **$0.00602995** and cached input tokens totalled **81,480**.
These figures describe the first batch, not all subsequent scheduled runs.

The one-shot scraper exited successfully; the worker and scheduler remained
running without restarts. Live permissions checks passed for every channel.
Local Python 3.14 and container Python 3.13 regression checks passed, as did
dependency validation and the repository credential/ID check.

## Operations

```bash
docker compose logs --tail 50 enrichment delivery monitor
docker logs --tail 50 ofelia
```

Run `scripts/check_channels.py` to verify current channel identity/permissions
without sending test messages. Its output includes private IDs: keep exported
reports outside Git. Run `scripts/check_repository.py` before pushing changes.

See [ANALYTICS.md](ANALYTICS.md) for read-only statistics and coverage interpretation.

## Rollback

The previous working image is retained as
`rtjobs-scraper:before-family-production-20261004`.
Pause `ofelia`, let an active scrape finish, and stop the enrichment service.
Set both activation flags false in `.env`, tag the retained image as
`rtjobs-scraper:latest`, and recreate only the scraper with `--no-build --no-deps`.
Then restart `ofelia`.

Keep the current database during a code rollback; the migration is additive.
The backup is available for deliberate database recovery, which must account
for jobs saved since that backup. Do not reset notified flags or remove volumes.


## Whole-cycle pipeline update — 2026-10-04

The batching update sends all uncached jobs from one completed scrape cycle in
one completion request, with no 25-job cap. Provider/budget failures stay pending
and local monitoring alerts independently. See [PIPELINE.md](PIPELINE.md).

Pre-deployment validation passed on Python 3.14 and container Python 3.13. The
offline 37-job test verified a single completion request across multiple boards,
exact/reordered IDs, incomplete-response rejection, shared billing, persistent
retry and simultaneous delivery. All 19 live evaluation fixtures passed together
in one completion request for $0.002573325. All 26 channel identities and bot
posting permissions passed the read-only audit again.

With production writers stopped, a read-only snapshot was saved under the
gitignored `artifacts/whole-batch-20261004/` directory. Migration on a copy
preserved all **39,084 raw jobs and delivery acknowledgements**, including an
exact fingerprint of every original job field and notification flag. All 290
existing enrichments remained ready; no historical rows were queued. SQLite
quick_check passed.

For this update, the previous production image remains
`rtjobs-scraper:production-family-v2`. A rollback to that image requires stopping
`delivery` and `monitor` as well as `enrichment` first: the previous classifier
also sends messages itself. Keep the current SQLite database and delivery flags.


The update went live at **23:06 Cairo**, application commit `771d456`, image
`rtjobs-scraper:production-whole-batch-20261004`. The scheduler resumed normally.
The first cycle saved 7 LinkedIn and 1 Indeed job; Wuzzuf had no new jobs. All
three source runs were `ok`. Exactly **one completion request classified all
8 jobs**, then all 8 were delivered with zero destination mismatches.

Measured timings for that cycle: 93 seconds scraping; 28 seconds before the
classifier started its request (30-second idle polling interval); 26 seconds
classification; mean 3 and maximum 4 seconds from classification to delivery.
Total scrape-start to last acknowledgement was 151 seconds, excluding time
waiting for the six-minute schedule. These are observed timings, not an SLA.
Request cost was $0.00274745, with 6,790 cached input tokens. No pipeline checks
were failing and no queue backlog remained at verification.


## Immediate dispatch update — 2026-10-04

Deployed at **23:21 Cairo**, application commit `d1d8fb2`, image
`rtjobs-scraper:production-immediate-dispatch-20261004`. The previous
`production-whole-batch-20261004` image remains available for rollback.
This update changes no database schema and does not reset saved work.

After SQLite commits a completed cycle, a local notification wakes enrichment;
after validated results commit, another wakes delivery. Startup scans and timeout
scans remain recovery fallbacks, respecting retry deadlines and acknowledgements.

The first live cycle after this update finished at **23:22:16**. The worker
received its notification, selected all **4 new jobs**, and started their single
completion request in that same recorded second. Classification finished at
23:22:30; delivery received its notification then and acknowledged all 4 jobs by
23:22:31. All three source runs were healthy, destinations matched their families,
and local monitoring reported no failing checks. Timestamps have one-second
resolution; timings describe this observed cycle, not a latency guarantee.

The complete offline suite passed on Python 3.14 and container Python 3.13.
Additional real IPC checks verified cross-process and cross-container wakeups,
commit visibility, immediate delivery, missed notifications, restart, backoff,
full/duplicate notifications, shutdown and rollback without a premature wakeup.

## UTC clock, login safety, cycle limits and speed — deployed 2026-10-08

Deployed at **18:33 Cairo** (application `d6fae84`), image
`rtjobs-scraper:production-utc-speed-20261008` (`4d092309d4b6`); the previous
`production-latency-budget-20261008` image remains for rollback, and a
pre-migration SQLite backup is at `/data/backups/rtjobs-pre-utc-20261008-1832.db`
(integrity ok, 42,374 jobs). Verified live: migration to `user_version` 1 (18:30
Cairo rows read 15:30 UTC); ofelia registered `0 */3 * * * *`; the first cycles
took 50s and 37s with every board `ok`; LinkedIn login_check fell from ~8s to
3.5s and Indeed's from 8.2s to 6.1s; both classifier requests succeeded first
time; scraped -> delivered was 25-50s (median before: ~3 min); the monitor
reported 0 of 16 checks failing. `up --build` hit a parallel-build tag race
(four services building one image); only the scraper builds it now.


Changes: stored timestamps move to UTC (`core/clock.py`; only `posted_at`
stays local), LinkedIn rejected-credential lock / late-redirect fix, free
hold-back of cycles that can never fit one classifier request, classifier
`Connection: close` (no stale keep-alive sockets), first search page only on
every board with a 3-minute ofelia schedule (`SCRAPE_INTERVAL_MINUTES`,
no-overlap, immediate catch-up cycle after an overrun), and no idle 5s wait
after the LinkedIn/Indeed login checks. The scraper `command` and ofelia
labels change, so the containers must be recreated (the commands below do).
`jobs.scraped_at` changes shape from `HH:MM` local to `HH:MM:SS` UTC; anything
reading the DB directly should parse it with `datetime.fromisoformat`.
The scraper now starts through `docker/entrypoint.sh` (Xvfb + exec, so
`docker stop` reaches Python), which only exists in a rebuilt image: always
deploy with `--build`. Manual CDP attach is unchanged (chrome://inspect or
`scripts/inspect_chrome.py`); other web origins are now refused.
To change the cadence later, set `SCRAPE_INTERVAL_MINUTES` in `.env` and run
`docker compose up -d` (it recreates both the scraper and the scheduler).

The first process on the new image converts existing local timestamps once
(`PRAGMA user_version` 0 -> 1). An old-image process still running afterwards
would keep writing local times, so restart everything together:

```bash
docker compose --profile enrichment stop          # scraper, workers, monitor
docker compose --profile enrichment up -d --build # all services on the new image
```

Rollback to an older image: stop every service, then convert back before
starting it (see the script's docstring):

```bash
docker compose --profile enrichment stop
docker compose run --rm -e TZ=Africa/Cairo scraper python scripts/revert_utc_timestamps.py --yes
```

## Parallel boards, reposts, LinkedIn cache — deployed 2026-10-09

Deployed in steps on 2026-10-09 (Cairo), each with
`docker compose --profile enrichment up -d --build`; no migration (the
`job_reposts` table and `jobs.reposted_at` column are created on startup).

| Time  | Commit    | Image tag                                   | Change |
|-------|-----------|---------------------------------------------|--------|
| 15:30 | `7c036e9` | `production-parallel-20261009`              | Repost detection, Telegram idle reconnect, parallel boards (CDP 9222/9223/9224), per-board time budget, one alert per failure episode |
| 15:55 | `de3bf20` | `production-watchdog-20261009`              | Parent kills a board past budget + 60s (Playwright swallowed the in-board timeout) |
| 16:00 | `2f5c198` | `production-indeed-back-20261009`           | Indeed: go Back from the `;jsessionid` auth 400 |
| 16:25 | `43af5ba` | `production-linkedin-cache-20261009`        | LinkedIn without request interception (HTTP cache on) |
| 16:34 | `32b2d26` | `production-linkedin-slow-asset-20261009`   | One same-page wait while the app bundle downloads |
| 16:50 | `962dbf0` | `production-linkedin-scroll-20261009`       | Scroll the real list scroller; settle while data loads |

Verified live after 16:50: three consecutive cycles `ok` on all boards
(83s with 10 new LinkedIn jobs, then 25s and 25s), 25 of 25 LinkedIn cards
per page, one classifier request per cycle, every new job delivered, no
failing scrape-health checks. The watchdog stopped stuck Indeed (Cloudflare
Turnstile loop) and LinkedIn (slow detail panels) runs at ~360s.
Rollback: retag `production-card-list-20261008` as `rtjobs-scraper:latest`
and `docker compose --profile enrichment up -d` (no schema change to undo;
the extra table/column are ignored by older code).

## Hotfix: clean Chrome quit — deployed 2026-10-09 22:46

Production code `962dbf0` plus the cookie fix only (tag
`deploy/hotfix-clean-quit-20261009`, commit `81406a4`; the image was built
from `2c6df88`, identical code, only the AGENTS.md wording was corrected
afterwards). Image `rtjobs-scraper:hotfix-clean-quit-20261009`
(`fe666088d997`), deployed with `docker compose --profile enrichment up -d`
(no build) between cycles. First cycle (22:46:24-22:46:48): all three boards
`ok`, and all three profiles' Cookies files were written at the end of a
24s run (before, only runs longer than 30s saved cookies).
Rollback: retag `production-linkedin-scroll-20261009` as latest and
`docker compose --profile enrichment up -d`.

Not deployed yet: main also contains the cycle-latency work (immediate
saves, LinkedIn direct search and job/cards API data, Indeed single load,
Cloudflare fast path) and the NaukriGulf board (`NAUKRIGULF_ENABLED=false`).
Deploy with `--build` (the Dockerfile gains the naukrigulf profile mount
point and compose a `naukrigulf_profile` volume).

## main 726a07e (cycle latency + NaukriGulf) — deployed 2026-10-09 22:54

`docker compose --profile enrichment up -d --build` from the main checkout;
image `rtjobs-scraper:production-main-726a07e-20261009` (`3987ea6ab93c`). The
build took ~40s after the idle check, so the recreate interrupted the 22:54:00
cycle (cycle row `interrupted`; its LinkedIn run row stayed `running`, nothing
lost). Next time: build first, then wait for idle right before `up -d`.

NaukriGulf: the `naukrigulf_profile` volume was seeded from the supervised
staging profile (Akamai cookies + cached app, 23 MB, owner `scraper`), then
`NAUKRIGULF_ENABLED=true` was added to the private `.env` and the services were
recreated (22:56:13). Its very first run failed with `ERR_NETWORK_CHANGED`
during that recreate (one navigation per run, no retry); the next run read
30/30 jobs and all were classified and delivered.

First 2.5 hours (22:56-01:21, `scripts/report_window.py`): 49 cycles, 44 ok and
5 degraded; cycle p50 12s (baseline 31s), p90 127s. Quiet runs p50: LinkedIn 7s
(was 17s), Indeed 5.5s (was 21s), Wuzzuf 5.5s (was 8s), NaukriGulf 5s. LinkedIn
detail p50 1.6s (was 3.1s), scraped->delivered p50 17s (was 30s). 71 new jobs,
71 delivered, no coverage gaps, no saturated first page (except NaukriGulf's
first load). The degraded runs were simultaneous navigation failures across
boards at 23:57, 00:12 and 01:18 (Telegram itself unreachable at 23:57): host
network drops; every board recovered on the next run; one Indeed run was
stopped by the 360s watchdog at 00:12.
Rollback: retag `hotfix-clean-quit-20261009` (or `production-linkedin-scroll-20261009`)
as latest, set `NAUKRIGULF_ENABLED=false`, `docker compose --profile enrichment up -d`.

## 2026-10-10 18:30 Cairo: deploy gate + pinning + alert rules (`cf7db61`)

First deploy through `scripts/deploy.sh` (run by the user). Build + gate in the
candidate: 42 offline checks, scrapling contract ok, Chrome 151.0.7922.108
(18:28:31-18:30:30). No cycle was running and the next tick was 150s away, so
it switched at once (18:30:30); the 2 LinkedIn jobs the 18:30:00 cycle found
were delivered at 18:30:32 while the workers restarted. Watched cycles: 18:30:32
(NaukriGulf `degraded`, `ERR_NETWORK_CHANGED` while the containers were being
recreated, same as at the 22:56 switch on Oct 9; Wuzzuf retried past it) and
18:33:00 (all four boards ok). Verdict 18:33:06. No alert for the NaukriGulf
blip (new confirm-twice rule; `scrape_health_episodes` holds its one failure).
Image `rtjobs-scraper:production-cf7db61-20261010-1828`; rollback target
`rtjobs-scraper:rollback-20261010-1828` (= `production-main-726a07e-20261009`,
safe: scrape_health keeps its 8 columns). Rollback: retag it as latest,
`docker compose --profile enrichment up -d`.

## 2026-10-24 08:12 Cairo: LinkedIn API window + person-wait (`c7a706b`)

LinkedIn had saved 0 jobs since 2026-10-21 05:39 (its search page now redirects
to an AI search page; see AGENTS.md Gotchas #13) and was disabled in `.env` on
Oct 23 19:36 so it would stop triggering checkpoints. This deploy ships:
- `reliability/person-wait` (`d989ce3`, merged as `1071afb`): a board waiting
  for a person no longer holds the cycle.
- `linkedin/api-window` (`c7a706b`): LinkedIn reads its whole recent window
  through LinkedIn's job API from inside the signed-in page, with shape,
  completeness, time-filter and identity guardrails; checkpoint solved at the
  deadline counts; monitor reminders every 3 h; `board_quiet_linkedin`.

Before: staging on copies (profile + DB, CDP 9361, dead Telegram, logins off),
10 cycles 07:43-08:07, all `ok`: 13 new jobs saved with full records (0 record
failures), listing-to-saved 2.5-4.6 min, the 08:00 window rollover dropped the
06:xx jobs (11 -> 7) as predicted. The session cookies (li_at, JSESSIONID) were
unchanged by staging. `LINKEDIN_ENABLED=True` was set in `.env` right before the
deploy so the gate verified LinkedIn too.

`scripts/deploy.sh` (08:10:30-08:15:12): gate 45 checks, scrapling contract ok,
Chrome 151.0.7922.108; switched 08:12:36; verified indeed/linkedin/naukrigulf/
wuzzuf ok/ok. First LinkedIn run (08:12:38): window 8, 8 new, all saved with
descriptions, classified and delivered; 08:15 run: 8 known, 0 new. No failing
checks, no monitor alerts. Image `rtjobs-scraper:production-c7a706b-20261024-0810`;
rollback target `rtjobs-scraper:rollback-20261024-0810` (= cf7db61; its LinkedIn
code cannot read the AI page, so set `LINKEDIN_ENABLED=False` when rolling back).
Schema unchanged (monitor reminders reuse `pipeline_alerts.last_alert_at`).

## 2026-10-24 10:35 Cairo: code-review fixes + Indeed Turnstile cap (`0b8347a`)

Three branches from the code review triage, each tested on its own, then merged
(the merged tree was identical to the tested `integration/2026-10-24` run):
- `reliability/budget-file-atomic` (`ab6fbec`): the time-budget state file is
  replaced in one step; a torn read at the end of a person wait could make the
  parent kill the board right after the solve (review F3).
- `reliability/reservation-release` (`d06910f`): a classifier reservation is
  released whenever the provider provably did not bill (nothing sent, or an
  HTTP error status); timeouts and 2xx answers keep it (review F1).
- `latency/indeed-turnstile-cap` (`00b51f8`): the Cloudflare solver's post-click
  network-idle wait is capped at 10s (was the 120s page default: 321 of 361
  Indeed solves Oct 9-22 took 115-125s and held the cycle). Indeed's
  never-idle page stopped on its own Oct 22 14:57 (solves 3-8s since), so
  production had no 2-minute solve to cut after the deploy; the offline test
  drives scrapling's real solver through the capped wait.
Also on main: Mindrift blocked on every board (`4d3ab97`, live via the bind
mount since 10:10, before this deploy).

`scripts/deploy.sh` (10:33:32-10:36:10): gate 46 checks, scrapling contract ok,
Chrome 151.0.7922.108; switched 10:35:38; verified indeed/linkedin/wuzzuf ok/ok,
naukrigulf degraded/ok (first run `ERR_NETWORK_CHANGED` during the container
switch, as at the last two switches; next run ok, no alert). Image
`rtjobs-scraper:production-0b8347a-20261024-1033`; rollback target
`rtjobs-scraper:rollback-20261024-1033` (= c7a706b). Schema unchanged.

## 2026-10-24 15:05 Cairo: monitor confirm rule + classifier routing rules (`4b43f80`)

Two branches, each tested on its own, then merged (offline suite passed on the
merged tree):
- `reliability/monitor-confirm-twice` (`50d036c`): the monitor's
  `scrape_result_<board>` alert follows the board checks' confirm rule (last 2
  completed runs bad, or 3 bad runs in the hour, latest still bad). 10:51 one
  degraded LinkedIn run (window_complete 27 of 28) alerted although the next
  run healed it.
- `classify/prompt-rules` (`5192758`, prompt version `471001db34d1b320`, was
  `fc50eb290846c12b`): the user's routing rules (AI-training gigs by expertise,
  selling titles -> Sales, call-center/CS titles -> Customer Service, cashiers,
  drivers, junk posts -> other/Low). Paid eval: 92/94 hand-judged real jobs (old
  prompt 82/94), 12/12 new synthetic cases. See docs/classifier-validation.md.

First attempt (14:50-14:54) ROLLED BACK: "boards never ok: linkedin
degraded/degraded". Not caused by the change: production LinkedIn had been
`degraded` on every run since 13:03 (window_complete: LinkedIn's total ran 1-2
ahead of the distinct IDs its pages served; alerted 13:06). It healed at the
15:00 hour boundary (40 of 40). The gate treats only boards stuck on a login
before the switch as "unverified", so a board already degraded before the
switch blocks a deploy until it has an ok run again.

The rollback restart (14:54) put the NEW prompt live 11 minutes before the
deploy: the rollback image reads `markup/` from the bind-mounted main checkout,
which already held the merge. A rollback never reverts `markup/` (prompt,
selectors, blocklist): revert the file on main for that.

Second attempt `scripts/deploy.sh` (15:03:35-15:06:17): gate 46 checks,
scrapling contract ok, Chrome 151.0.7922.108; switched 15:05:35; verified
indeed/linkedin/wuzzuf ok/ok, naukrigulf degraded/ok (`ERR_NETWORK_CHANGED` at
the switch, as at the last three). Image
`rtjobs-scraper:production-4b43f80-20261024-1503`; rollback target
`rtjobs-scraper:rollback-20261024-1503` (= 0b8347a). Schema unchanged.

## 2026-10-24 15:35 Cairo: LinkedIn window diagnostics (`65113da`)

`reliability/linkedin-window-diagnostics` (`f24cc21`): the window_complete
detail and the `job_list` latency row carry the cards each page served and the
IDs repeated from an earlier page (`served`, `repeated`), to tell shifting pages
from a job LinkedIn counts but does not list (13:03-14:57 gaps, see AGENTS
backlog). No extra requests. First rows: `served [25, 25, 3], repeated 0`.

`scripts/deploy.sh` (15:33:01-15:36:13): gate 46 checks, scrapling contract ok,
Chrome 151.0.7922.108; switched 15:35:10; verified, naukrigulf degraded/ok
(`ERR_NETWORK_CHANGED` at the switch). That was NaukriGulf's 4th switch failure
within an hour (14:52, 14:54, 15:05, 15:35): one `search_fetch` alert, deployed
before 16:06 on the user's call. Image
`rtjobs-scraper:production-65113da-20261024-1533`; rollback target
`rtjobs-scraper:rollback-20261024-1533` (= 4b43f80). Schema unchanged.

## 2026-10-24 15:50 Cairo: old images and local leftovers removed

Kept: `production-65113da-20261024-1533` (live), rollback targets
`rollback-20261024-1533` (= 4b43f80), `rollback-20261024-1503` (= 0b8347a),
`rollback-20261024-1033` (= c7a706b), `rtjobs-chrome-base:151.0.7922.108` and
its `python:3.13-slim` base. Every older RTJobs image (Oct 3-10; none can read
LinkedIn's AI search page) was deleted, so the rollback tags named in the
records above, older than c7a706b, no longer exist. Images 14.3 GB -> 2.1 GB.
Also deleted from the checkout (all git-ignored, unused by production, which
mounts named volumes): `chromeprofile/` and `wuzzufprofile/` (pre-Docker
profiles, Sep 4), `artifacts/` (Oct 4 pre-deploy DB copy + staging),
`exports/jobs.json` (Sep 25 dump). `jobnetworkminiapp/` stays (user).

## 2026-10-24 16:44 Cairo: LinkedIn count-ahead, NaukriGulf network retry, cleanup + ruff (`a89c078`)

- `reliability/linkedin-count-ahead` (`8827a67`): a list that ended with no
  repeats and at most 3 short of `paging.total` is LinkedIn counting jobs it
  does not list yet: one relevance-order page looks for them and the window
  counts as complete (no alert). Live at once: 64 of 65 and 65 of 66 ok,
  probe served 25, found none.
- `reliability/naukrigulf-network-retry` (`9047240`): one more visit after
  `ERR_NETWORK_CHANGED` only. This switch did not hit the error (first run
  ok), so the retry is verified offline only so far.
- Also first deployed here: dead-code cleanup and ruff (`8c2d5b6`; no runtime
  change). deploy.sh's new lint step ran clean.

`scripts/deploy.sh` (16:39:58-16:45:26): gate 46 checks, scrapling contract
ok, Chrome 151.0.7922.108; switched 16:44:32; verified all four boards ok/ok.
Image `rtjobs-scraper:production-a89c078-20261024-1639`; rollback target
`rtjobs-scraper:rollback-20261024-1639` (= 65113da). Schema unchanged.

## 2026-10-26 18:39 Cairo: quieter, clearer alerts (`afc7341`)

`reliability/alert-noise` (`b54486d`), after the Oct 25-26 alert review:
- LinkedIn count-ahead limit 3 -> 5. 930 windows Oct 24-26 were short by 1-4,
  never 5+; the 12 that were 4 short all alerted (Oct 26 13:09-16:12: about 5
  board + 5 monitor messages) and each healed on the next run.
- The monitor's `scrape_result_<board>` no longer repeats an alert the board
  already sent for a check that failed in its latest run; the 3-hourly
  reminders still follow.
- Every `notify_failure` logs `[alert] Sent: <subject>` or `NOT delivered`.
- Indeed: the code prompt names the `from=` reason ("sign-in needed (bot
  check)" for bot-detection-anonymous: on Oct 26 01:24 such an episode cleared
  without a code after the host's WiFi reconnected); missed/rejected-code
  alerts name the next attempt time; ForceReply is skipped in channels.

The user ran `scripts/deploy.sh` (18:37:19-18:42:29; auto mode blocks Claude
from production deploys): gate 46 checks, scrapling contract ok, Chrome
151.0.7922.108; switched 18:39:19; verified all four boards ok/ok. Image
`rtjobs-scraper:production-afc7341-20261026-1837`; rollback target
`rtjobs-scraper:rollback-20261026-1837` (= a89c078). Schema unchanged.

## 2026-11-25 to 11-28: laptop disk failure; production moved to a Windows PC (WSL2)

- 2026-11-25 09:02 Cairo the laptop's NVMe began returning unrecovered read
  errors (about 10 sectors). At 09:45 `rtjobs.db` (661 MB) had 3 unreadable
  pages: the root page of `scrape_batches`, `sqlite_autoindex_seen_ids_1` and
  `idx_latency_stage`. Every data table still read in full. The scraper,
  enrichment and monitor crash-looped on "database disk image is malformed";
  no alert went out because the monitor reads the same database. The user
  noticed about 10.5 hours later.
- Backup 2026-11-25 20:48-20:56: every readable table copied into a fresh file
  (indexes rebuilt, `sqlite_sequence` and `user_version` kept), a raw `dd`
  copy with only the 3 bad pages zeroed, and a tar of each volume. tar
  zero-fills a damaged file from its first bad block, so only the separately
  rescued database was trusted; the other damaged files were Chrome caches,
  metrics and the LinkedIn profile's History. Cookies and logins read fine.
- 2026-11-28: all 18,879 `scrape_batches` rows recovered from the raw copy with
  `sqlite3 .recover` (lost_and_found, ids 1..18879, no gaps) into the database
  that was restored. Without them enrichment would have skipped every batch.
- New host: Windows PC, WSL2 Ubuntu, Docker Engine inside WSL (setup rules in
  AGENTS.md "Production host"). Images moved with `docker save | docker load`
  (same Chrome 151.0.7922.108 base and `afc7341` image), volumes restored from
  the tars into compose-created volumes, damaged files deleted (Chrome rebuilt
  them), database replaced by the recovered one, `.env` copied over SSH.
- 17:30 first cycle on the PC (18880): it marked cycle 18879 `interrupted`, and
  that cycle's 3 pending LinkedIn jobs were delivered at 17:30:36-38, about 3
  days late. All four boards worked with their restored sessions from the first
  run (no login, no Indeed code); LinkedIn was `degraded` only by the
  `card_ids` message card until `aaa4e1c` (next section).
  Outage: 2026-11-25 09:45 to 2026-11-28 17:30 Cairo; jobs posted meanwhile are
  lost (first-page rule), except LinkedIn's window, which reaches back 1-2 hours.
- First evening (to 2026-11-29 00:44): 81/81 cycles, no gaps, all new jobs
  delivered. The WSL disk is on an HDD by choice, so runs are slower than on
  the laptop (board_run p50 12s vs 4s, cycle p90 58s vs 22s) but no cycle or
  job was lost.

## 2026-11-28 19:25 Cairo: LinkedIn message card is not a job (`aaa4e1c`)

PRs #1 (`6f0eb99`: log a text-free outline of job-list entries without a job
ID) and #2 (`5fc9da6`: LinkedIn's `inlineResultCard` message card, counted in
`paging.total` since about 2026-11-20, is a notice, not a job; the window is
complete at total minus notices). Before, it failed `card_ids` in 832 of 1987
runs and cost an empty page 2 plus a relevance probe per run.

`scripts/deploy.sh` on the PC: `54b57d8` (PR #1 alone) switched in about 19:14
and was rolled back by the gate at 19:15 after two cycles, because LinkedIn
still failed `card_ids` in both (the known "already degraded" case). `aaa4e1c`
(both PRs): gate passed (all offline checks, scrapling contract, Chrome
151.0.7922.108), switched about 19:25, LinkedIn ok from the first cycle. Image
`rtjobs-scraper:production-aaa4e1c-20261128-1922`; rollback target
`rtjobs-scraper:rollback-20261128-1922` (= afc7341). Schema unchanged.

## 2026-12-06 03:57 Cairo: Indeed sign-in code read from the mailbox (`ec823a7`)

`57e7bb8` (branch `indeed/code-relay`): when Indeed asks for a code, the run
reads it from the receiving Gmail through an Apps Script relay
(`scripts/indeed_code_relay/`, INDEED.md "Automatic sign-in code"); Telegram
stays the fallback. `ec823a7` on top: the offline suite's stuck-board timing
check allows a slow disk.

Why that night: Indeed was logged out by its bot check from 01:32 (codes at
01:32, 02:17, 02:59, 03:39 Cairo, nobody awake). The relay was deployed by the
user at 03:3x and returned production's own 03:39 code 13 s after it arrived.
`INDEED_CODE_RELAY_URL` / `INDEED_CODE_RELAY_SECRET` were copied from the
laptop's `.env` to the PC's over SSH (values never printed) BEFORE the deploy:
the containers read `.env` only when they are created.

`scripts/deploy.sh` on the PC, three runs:
- 03:45 `57e7bb8`: gate failed `assert Slow(None).run() == 0 and elapsed < 1.8`
  (the stuck-board budget test; the run's own SQLite writes took over 0.8 s on
  the HDD). Production untouched. Fixed in `ec823a7` (sleep 5 s, stopped < 4 s).
- 03:50 `ec823a7`: gate failed `verify_person_wait` (`names.count("indeed") == 2`:
  real child processes on a 2 s grid; the waiting board finished just after a
  tick on the busy disk and started again). Timing only, untouched by this
  change. Production untouched.
- 03:52 `ec823a7`: gate passed (47 checks, scrapling contract, Chrome
  151.0.7922.108), switched 03:55:42, verified 03:57:37 (LinkedIn, NaukriGulf,
  Wuzzuf ok/ok; Indeed unverified: its login cooldown was already running).
  Image `rtjobs-scraper:production-ec823a7-20261206-0352`; rollback target
  `rtjobs-scraper:rollback-20261206-0352` (= aaa4e1c). Schema unchanged.

First automatic sign-in: 04:23:05 logged out (`bot-detection-anonymous`),
04:23:13 code requested, 04:23:22 code from the relay (9 s), 04:23:40 session
active; no Telegram prompt. Indeed `ok` every cycle after.

Seen the same night (not caused by this deploy): the PC's disk was far busier
than on 2026-11-28 (WSL io pressure "full" ~33% over 5 min vs ~17%; another
project's five containers have run there since 2026-12-04), the gate's timing
tests got flaky, and the workers crash-restart on `sqlite3.OperationalError:
database is locked` in small state writes (lock held > the 30 s timeout): the
old containers had 17 (delivery), 17 (enrichment), 9 (monitor) restarts since
2026-11-28; the new ones 2, 1, 0 in their first 22 minutes. Docker restarts
them in ~10 s and the queue is in SQLite, so no job should be lost; which
writer holds the lock that long is not known yet (AGENTS.md Backlog).

## 2026-12-06 13:47 Cairo: database lock waits never crash a worker (`2c4a132`)

`6153060` (branch `reliability/db-lock-waits`; AGENTS.md "Database lock waits").
Why: after the 03:57 deploy the workers had crashed on `sqlite3.OperationalError:
database is locked` 20 times in 9 hours (delivery 11, enrichment 9 by 13:01).
A read-only `/proc/locks` watcher on the PC showed the cause: every 3-minute
cycle's `init_db` held SQLite's write lock 12-44 s (41.6 s at 12:45, 43.5 s at
13:00) on the busy hard disk, past the heartbeat's 30 s busy timeout. Not the
internet: no network-error run within 10 minutes of any crash.

`scripts/deploy.sh` on the PC, first run: gate passed (49 checks, scrapling
contract, Chrome 151.0.7922.108), switched 13:47:12, verified 13:48:28 (all
four boards ok/ok). Image `rtjobs-scraper:production-2c4a132-20261206-1341`;
rollback target `rtjobs-scraper:rollback-20261206-1341` (= ec823a7). Schema
unchanged (one new `pipeline_state` row, `schema`, which older images ignore).
The full schema step ran once at 13:47:24 as the new containers started and
stored the code's fingerprint; the 13:48 cycle started in the same second as
its tick.

Verified with the same lock watcher, 62 min before vs 18 min after the switch:
the cycle start's longest write-lock hold 43.5 s -> 1.3 s; the write-ahead log
kept one index file (`rtjobs.db-shm` inode 90150) the whole time instead of
being recreated 32 times in 37 min; 0 worker restarts, 0 lock errors. Board
writes still hold the lock up to ~6 s and the monitor once 24.9 s (11:51Z):
single small commits waiting on the disk's flush, harmless now (300 s wait).
The monitor writes each of its ~20 checks in its own transaction every minute
(AGENTS.md Backlog).

## 2026-12-11 03:58 Cairo: event-based tests, fresh fixtures, Indeed sign-in refusal (`314fe99`)
Merges `tests/timing-and-fixtures` (`1faf19b`) and PR #3 `indeed/signin-error-alert`
(`fafa864`, `69e05b6`). Why: the gate failed twice on 2026-12-06 on timing tests
with no bug (the PC's busy HDD); the parser fixtures dated from Oct 2026.

- Tests wait on events, not the clock; the gate runs the suite with `/tmp` on
  tmpfs (AGENTS.md "Offline testing").
- `markup/*/current_*`: today's pages from `scripts/capture_fixtures.sh` (run on
  the PC at 03:38 on profile copies, no sign-in, no Telegram; raw captures
  deleted after `capture_fixtures.py check` passed). What the capture showed:
  Indeed job pages now carry an empty `preloadedVJData` (the job sits in
  `window.__APOLLO_STATE__`); descriptions still come from the JSON-LD fallback,
  but the job-key identity check no longer runs there. Signed-in Indeed search
  cards carry an empty snippet.
- Indeed's own "Something went wrong" after the e-mail step is a run-health
  check (`signin_refused`), one alert per episode, not a layout-change alert.

`scripts/deploy.sh` on the PC, first run: gate passed (51 checks in 2 min,
scrapling contract, Chrome 151.0.7922.108), switched 03:58:51, verified
04:00:20 (all four boards ok/ok). Image
`rtjobs-scraper:production-314fe99-20261211-0356`; rollback target
`rtjobs-scraper:rollback-20261211-0356` (= 2c4a132). Schema unchanged.

## 2026-12-11 14:46 Cairo: Indeed job pages sent to sign-in (`b439261`)
Merges `indeed/job-page-signin` (`2422a3f`). Why: Indeed jobs whose job page went
to `secure.indeed.com/auth` (from=bot-detection-anonymous) while the search page
still loaded were saved with only their search snippet: 13% of Indeed jobs
Dec 6-10, 31% Dec 1-10. The board now signs in from such a page and reads them
(INDEED.md "Job pages sent to sign-in"). Also: the job-page identity check uses
the page's own URL (preloadedVJData has been null since 2026-12), and
`_initialData` is no longer parsed where `_rootProps` exists (a warning on every
job page).

`scripts/deploy.sh` on the PC, first run: gate passed (51 checks, scrapling
contract, Chrome 151.0.7922.108), switched 14:46:46, verified 14:48:34 (all four
boards ok/ok). Image `rtjobs-scraper:production-b439261-20261211-1441`; rollback
target `rtjobs-scraper:rollback-20261211-1441` (= 314fe99). Schema unchanged.
Check after a few days: Indeed `detail_status: unavailable` per day.

## 2026-12-11 16:27 Cairo: Chrome 159, Python 3.14, scrapling[fetchers] (`a3e9708`)
Merges `deps/chrome-159-fetchers`. Why: production's Chrome 151 was built Aug 6,
eight releases (four months of security fixes) behind stable 159, and showed sites
an outdated browser; Python 3.13 was at the end of its bug-fix period while the dev
venv runs 3.14; `scrapling[all]` installed an MCP server and IPython stack nothing
imports. Every other package version is unchanged (scrapling 0.4.15, Playwright and
Patchright 1.63; the scrapling 0.5 migration is a separate branch).

- Base `rtjobs-chrome-base:159.0.8154.58` (`scripts/build_chrome_base.sh --upgrade`,
  10 min on the PC) on `python:3.14.11-slim@sha256:4f5e968f...`.
- `requirements.lock` = pip freeze of the new image: 68 -> 26 packages,
  site-packages 459 -> 360 MB (image 2.06 -> 2.02 GB: Chrome 159 is bigger).
- Before production: `deploy.sh --dry-run` in a worktree (51 checks on Python 3.14,
  contract ok, Chrome 159), then each board's spider once on profile COPIES with the
  candidate (`scripts/capture_fixtures.sh rtjobs-scraper:candidate-b08b326`): Wuzzuf
  15 jobs, NaukriGulf 30, Indeed 2 real job pages, LinkedIn signed in with 2
  postings; no warnings. Raw captures deleted.
- Profiles backed up right before the switch (Chrome 159 rewrites the profiles; Chrome
  151 may refuse or partly reset a profile written by a newer Chrome):
  `~/rtjobs-profile-backup-chrome151-20261211-1622/<volume>.tar` (caches excluded,
  1.4 GB, mode 700). After a rollback to Chrome 151, with no cycle running, restore
  each volume:
  `docker run --rm -v rtjobs_<volume>:/dst -v <backup>:/src:ro --entrypoint sh rtjobs-scraper -c 'find /dst -mindepth 1 -delete && tar -C /dst -xf /src/<volume>.tar'`
  (sessions fall back to 16:22; LinkedIn/Indeed may then need one sign-in). Delete
  the backup once Chrome 159 has run for a few days.

`scripts/deploy.sh` on the PC, first run: gate passed (51 checks, scrapling contract,
Chrome 159.0.8154.58), switched 16:27:33, verified 16:30:21 (all four boards ok/ok).
Image `rtjobs-scraper:production-a3e9708-20261211-1623`; rollback target
`rtjobs-scraper:rollback-20261211-1623` (= b439261, Chrome 151). Workers, monitor and
scraper all run Python 3.14.11; no worker errors after the switch. Schema unchanged.

## 2026-12-11 20:37 Cairo: scrapling 0.5.3, Chrome start limit 60 s (`8fa4842`)
Merges `deps/scrapling-0.5`. Why: scrapling 0.4.x gets no more releases, and our biggest
patch replaced scrapling's own `start()` to attach to the profile's default context.
0.5.1 made that an option (`RemoteSession(cdp_url, new_context=False)`, borrows
`browser.contexts[0]`, applies no context options): `core.browser.cdp_session` /
`async_cdp_session` build every board session with it, and the patch is gone. Scrapling
0.5 drives Chrome through patchright 1.64.4 (`page.evaluate` in an isolated world by
default; LinkedIn's in-page API fetch works there). Kept: the Cloudflare fast path
(0.5.3 still polls up to 5 s for a challenge on every page) and the 10 s post-click
idle cap (still untimed in 0.5.3 although upstream #524 was closed).
`requirements.lock`: newest release of everything (29 packages; new: playwright-blocker,
netaddr, frostwork via w3lib 2.6).

Also: Chrome may take `CHROME_START_TIMEOUT_SECONDS` (60, was 30) to open its DevTools
endpoint. On the PC's shared HDD a third of cycles start Chrome slowly (all boards at
once, many 20-30 s, since the move); 22 runs failed "Chrome CDP endpoint never came up"
on 2026-12-11, 10 of them 17:00-18:00 just before a power cut. The parent's outside kill
limit is now budget + start limit + 60 s grace (`main._child_limit`).

Before production: local suite and `deploy.sh --dry-run` on the PC (51 checks, contract,
Chrome 159), image `pip freeze` == lock, each board's spider once on profile COPIES
(`scripts/capture_fixtures.sh rtjobs-scraper:candidate-c47f93b`): Wuzzuf 15, NaukriGulf 30,
Indeed 2 job pages, LinkedIn signed in + 2 postings, no warnings (one Indeed run took 80 s,
a rerun 16 s). Raw captures deleted.

The first deploy attempt stopped before the build: the PC could not reach github.com for
~2 min (`git pull`); production untouched. `scripts/deploy.sh` second run: gate passed
(51 checks, scrapling contract, Chrome 159.0.8154.58), switched 20:37:50, verified 20:39:23
(all four boards ok/ok). Image `rtjobs-scraper:production-8fa4842-20261211-2035`; rollback
target `rtjobs-scraper:rollback-20261211-2035` (= a3e9708, scrapling 0.4.15, same Chrome
159: no profile restore needed). Schema unchanged.

Same day: power cut ~18:00-19:20 Cairo (PC off; journal ends 18:00:03 without a shutdown).
Database `quick_check` ok; containers and the schedule came back by themselves (first
cycle 19:22). Nothing lost: LinkedIn's first run read back to 18:00 (23 jobs); the other
boards found 0-3 new cards on their first page. Two runs stay `running` (cut mid-run).


## 2026-12-19 Cairo: WSL keeps the file cache; review-driven classifier rules (`e32ff3f`)
**07:14, WSL setting (not a deploy).** RTJobs boards had slowed down 6-8 s each since the
Dec 14-18 outages (cycle p50 39 s vs 27 s on Dec 12-13), with the PC's HDD 52-71% "full" io
pressure. Cause: WSL 3.0.5's default `[experimental] autoMemoryReclaim=dropCache` threw the
whole Linux page cache away whenever the VM idled: `/proc/vmstat drop_pagecache` = 124 in
31.5 h, while `pgsteal_kswapd` = 0 (never real memory pressure). Every container re-read its
databases, Chrome and profiles from the HDD (31 h: fbscraper-telegram 37.5 GB, upwork-scraper
19.5, fbscraper-dubizzle 13.5, fbscraper-facebook 10.3, all RTJobs ~7). `C:\Users\Youssef\.wslconfig`
gained `[experimental]` `autoMemoryReclaim=disabled` (backup `.wslconfig.bak-20261219`); the
user stopped Docker, ran `wsl --shutdown` at the PC and started WSL again. Every container came
back by itself; the first cycle after boot was ok on all four boards.
Measured 36 min after the restart: `drop_pagecache` 0 (was ~2 per 30 min), page cache 4.7 GB,
io pressure "full" avg300 6.9% (was 52-71%); RTJobs 52/52 runs ok, chrome_cold_start p90 0.3 s
(was 25-30 s), board_run p50 17 s / p90 27.5 s (was 30 / 104 s that morning, 20 / 95 s on
Dec 12-13). fbscraper-telegram read 429 MB once, then from RAM (was ~1.2 GB/h).
(fbscraper-telegram also full-scans its 314 MB listings table every 5 min; an index fixes it,
left to the user: not an RTJobs change.)

**07:26, `e32ff3f` deployed** (`classifier/review-2026-12-19`, docs/classifier-validation.md):
prompt `619d0282c222b1ee` (was `471001db34d1b320`): spam and close-call rules from Claude's
review of all 3,812 uncertain jobs; 3 new specializations (taxonomy.json + schema.json;
schema_version unchanged, so nothing is re-queued and no channel changes). Tested on luna
against the old prompt re-run on the same 744 jobs: 471 vs 303 right; 39/39 evaluation cases.
Claude ran `scripts/deploy.sh` at the user's request: gate passed (51 checks, scrapling
contract, Chrome 159.0.8154.58), switched 07:26:04, verified 07:27:31 (all four boards ok/ok).
Image `rtjobs-scraper:production-e32ff3f-20261219-0723`; rollback target
`rtjobs-scraper:rollback-20261219-0723` (= 8fa4842). The enrichment worker reports prompt
`619d0282c222b1ee`. A rollback does NOT revert the prompt (markup/ is bind-mounted from the
main checkout): revert `markup/enrichment/` on main for that.
