"""Fresh parser fixtures from today's pages (run every few months).

Why: the offline tests parse saved pages. Those copies age: if a site changes
its page, the tests keep passing on the old copy (production's health checks
still catch it live). The old fixtures stay as regression cases for the older
formats the parsers still accept; this adds `current_*` fixtures beside them.
Saved snapshots cannot be used: the sanitizer strips every <script>, and the
job data lives in scripts.

Three steps:

1. capture (on the production host, INSIDE a one-off container of the
   production image, on COPIES of the browser profiles; scripts/capture_fixtures.sh
   does the copying and the docker run): each board's own spider runs once and
   the exact input of each parser is saved raw. No sign-in is attempted (the
   spiders never sign in; boards do), nothing reaches Telegram, LinkedIn reads
   at most 2 postings and Indeed at most 2 detail pages. The raw files hold
   whatever the page held: keep them private, never commit them.

2. build RAW_DIR: trims each raw input to the keys the parser module itself
   names (every identifier-like string literal in its source) plus the keys of
   the old fixture, recursively. Values are kept exactly. Strings that look like
   account data (profile/member URNs, e-mail addresses) are dropped. Writes
   markup/<site>/current_*.

3. check: parses the current_* fixtures with the production parsers and
   compares them to the raw capture's result (same jobs, same fields), so the
   trimming provably removed nothing a parser reads. Run it after build, with
   the raw folder: `python scripts/capture_fixtures.py check RAW_DIR`.

Before committing, grep the new files for the account e-mails and names
(scripts/capture_fixtures.sh prints the command).
"""
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BOARDS = ("wuzzuf", "naukrigulf", "indeed", "linkedin")
HEADER = ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body>\n"
          "<!-- Public job fields only; captured {date} by scripts/capture_fixtures.py "
          "(keys the parser reads, values exact; session, account and tracking data removed). -->\n")
_ACCOUNT = re.compile(r"fsd_profile|fs_miniProfile|urn:li:member|urn:li:person|[\w.+-]+@[\w-]+\.[\w.]+")


# --- 1. capture (inside the container) ---------------------------------------

def capture(out: Path):
    """Run each board's spider once and save each parser's raw input."""
    out.mkdir(parents=True, exist_ok=True)
    from core import browser, db, telegram
    from boards.base import load_board_selectors
    from core.log import setup_logging
    from core.scrape_health import ScrapeHealth
    import config

    setup_logging()  # LATENCY lines and board warnings in the capture's output

    # Belt and braces: nothing may reach Telegram from a capture.
    telegram.notify_failure = lambda *a, **k: False
    telegram._send = lambda *a, **k: False
    db.init_db()
    browser.install_cloudflare_fast_path()
    saved: dict[str, list[str]] = {}

    def keep(board: str, name: str, value, limit: int = 1):
        """Save the first `limit` inputs of one parser function as <name>-<n>."""
        names = saved.setdefault(board, [])
        count = sum(bool(re.fullmatch(re.escape(name) + r"-\d+\.\w+", n)) for n in names)
        if count >= limit:
            return
        fname = f"{name}-{count + 1}"
        if isinstance(value, str):
            (out / board / f"{fname}.html").write_text(value, encoding="utf-8")
            names.append(fname + ".html")
        else:
            (out / board / f"{fname}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            names.append(fname + ".json")

    def wrap(module, attr, board, name, limit=1, key=None):
        """Save the input (first argument) of module.attr; `key` = (position, keyword)
        of the job ID argument, saved beside it as <name>-key-<n>.json."""
        real = getattr(module, attr)
        def wrapper(*args, **kwargs):
            try:
                if key is not None:
                    value = args[key[0]] if len(args) > key[0] else kwargs.get(key[1], "")
                    keep(board, f"{name}-key", {"key": value}, limit)
                keep(board, name, args[0], limit)
            except Exception as exc:  # a capture problem must not break the spider
                print(f"[capture] {board}/{name}: {exc}", flush=True)
            return real(*args, **kwargs)
        setattr(module, attr, wrapper)

    from boards.wuzzuf import scraper as wu
    from boards.naukrigulf import scraper as ng
    from boards.indeed import scraper as ind
    from boards.linkedin import scraper as li
    wrap(wu, "_extract_state", "wuzzuf", "search")
    wrap(ng, "_extract_jobs", "naukrigulf", "search_api")
    wrap(ind, "_extract_jobs", "indeed", "search")
    wrap(ind, "_extract_detail", "indeed", "detail", limit=2, key=(1, "expected_key"))
    wrap(li, "_parse_cards", "linkedin", "cards")
    wrap(li, "_job_from_posting", "linkedin", "posting", limit=2, key=(1, "job_id"))

    # Indeed fetches the detail page of every new card: two are enough here.
    real_parse = ind.IndeedJobSpider.parse
    async def two_details(self, response):
        self._page_jobs = list(self._page_jobs)[:2]
        async for item in real_parse(self, response):
            yield item
    ind.IndeedJobSpider.parse = two_details

    runs = {"wuzzuf": (wu, config.WUZZUF_PROFILE_DIR, 1), "naukrigulf": (ng, config.NAUKRIGULF_PROFILE_DIR, 3),
            "indeed": (ind, config.INDEED_PROFILE_DIR, 2), "linkedin": (li, config.LINKEDIN_PROFILE_DIR, 0)}
    report = {"captured_at_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), "boards": {}}
    for board in (sys.argv[3].split(",") if len(sys.argv) > 3 else BOARDS):
        module, profile, offset = runs[board]
        (out / board).mkdir(exist_ok=True)
        started = time.time()
        try:
            with browser.chrome_session(profile, config.CHROME_DEBUG_PORT + offset, headless=config.HEADLESS,
                                        timeout=config.CHROME_START_TIMEOUT_SECONDS, clean_locks=True) as cdp:
                result = module.scrape(load_board_selectors(board), cdp_url=cdp, health=ScrapeHealth(board))
            flags = {k: v for k, v in result.items() if isinstance(v, bool) and v}
            report["boards"][board] = {"items": len(result.get("items") or []), "flags": flags,
                                       "files": saved.get(board, []), "seconds": round(time.time() - started, 1)}
        except Exception as exc:
            report["boards"][board] = {"error": f"{type(exc).__name__}: {exc}"[:300], "files": saved.get(board, [])}
        print(f"[capture] {board}: {report['boards'][board]}", flush=True)
    (out / "report.json").write_text(json.dumps(report, indent=1))


# --- 2. build (anywhere) -----------------------------------------------------

def _literals(module_path: Path) -> set[str]:
    """Every identifier-like string literal in a parser module: the keys it reads."""
    return set(re.findall(r"[\"']([A-Za-z_$*][\w$*.:-]{0,60})[\"']", module_path.read_text()))


def _keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def _prune(value, allowed: set[str]):
    """Keep only allowed keys (recursively), values exact; drop account-like strings."""
    if isinstance(value, dict):
        return {k: _prune(v, allowed) for k, v in value.items()
                if k in allowed and not (isinstance(v, str) and _ACCOUNT.search(v))}
    if isinstance(value, list):
        return [_prune(v, allowed) for v in value if not (isinstance(v, str) and _ACCOUNT.search(v))]
    return value


def _blob(html: str, marker: re.Pattern):
    from boards.indeed.scraper import _extract_balanced_json
    return _extract_balanced_json(html, marker)


def build(raw: Path):
    date = json.loads((raw / "report.json").read_text())["captured_at_utc"][:10]
    head = HEADER.format(date=date)
    written = []

    # Wuzzuf: card DOM (job_card elements) + the SSR job collection.
    src = raw / "wuzzuf" / "search-1.html"
    if src.exists():
        from lxml import html as lhtml
        from boards.wuzzuf import scraper as wu
        page = src.read_text(encoding="utf-8")
        sel = json.loads((ROOT / "markup/wuzzuf/selectors.json").read_text())["search"]
        cards = [lhtml.tostring(c, encoding="unicode") for c in lhtml.fromstring(page).cssselect(sel["job_card"])
                 if c.cssselect(sel["title_link"])]
        old = (ROOT / "markup/wuzzuf/wazzuf_guide.txt").read_text()
        allowed = _literals(ROOT / "boards/wuzzuf/scraper.py") | _keys(wu._extract_state(old[old.find("<!DOCTYPE"):]))
        state = {k: _prune(v, allowed) for k, v in wu._extract_state(page).items()}
        script = ("<script>window.Wuzzuf = " + json.dumps({"initialStoreState": {"job": {"collection": state}}},
                                                         ensure_ascii=False) + ";</script>\n")
        dest = ROOT / "markup/wuzzuf/current_search.html"
        dest.write_text(head + "\n".join(cards) + "\n" + script + "</body></html>\n", encoding="utf-8")
        written.append(dest)

    # NaukriGulf: the search API response the page receives.
    src = raw / "naukrigulf" / "search_api-1.json"
    if src.exists():
        allowed = _literals(ROOT / "boards/naukrigulf/scraper.py") | _keys(
            json.loads((ROOT / "markup/naukrigulf/search_sample.json").read_text()))
        dest = ROOT / "markup/naukrigulf/current_search.json"
        dest.write_text(json.dumps(_prune(json.loads(src.read_text()), allowed), ensure_ascii=False, indent=1))
        written.append(dest)

    # Indeed: the jobcards blob of the search page, and each detail page's blobs.
    from boards.indeed import scraper as ind
    allowed = _literals(ROOT / "boards/indeed/scraper.py")
    src = raw / "indeed" / "search-1.html"
    if src.exists():
        old = _blob((ROOT / "markup/indeed/first_page.html").read_text(), ind._CARDS_MARKER)
        data = _prune(_blob(src.read_text(encoding="utf-8"), ind._CARDS_MARKER), allowed | _keys(old))
        dest = ROOT / "markup/indeed/current_search.html"
        dest.write_text(head + '<script>window.mosaic.providerData["mosaic-provider-jobcards"]='
                        + json.dumps(data, ensure_ascii=False) + ";</script>\n</body></html>\n", encoding="utf-8")
        written.append(dest)
    for n in (1, 2):
        src = raw / "indeed" / f"detail-{n}.html"
        if not src.exists():
            continue
        page = src.read_text(encoding="utf-8")
        parts = []
        for marker, name in ((ind._ROOTPROPS_MARKER, "window._rootProps"), (ind._VIEWJOB_MARKER, "window._initialData")):
            data = _blob(page, marker)
            if data:
                parts.append(f"<script>{name}=" + json.dumps(_prune(data, allowed), ensure_ascii=False) + ";</script>")
        for obj in ind._ldjson_objects(page):
            if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
                parts.append('<script type="application/ld+json">' + json.dumps(_prune(obj, allowed | _keys(obj)
                             - {"hiringOrganizationUrl"}), ensure_ascii=False) + "</script>")
        key = json.loads((raw / "indeed" / f"detail-key-{n}.json").read_text())["key"] \
            if (raw / "indeed" / f"detail-key-{n}.json").exists() else ""
        dest = ROOT / f"markup/indeed/current_detail_{n}.html"
        dest.write_text(head.replace("-->", f"key {key} -->") + "\n".join(parts) + "\n</body></html>\n",
                        encoding="utf-8")
        written.append(dest)

    # LinkedIn: one job-cards page and the posting records (voyager API).
    allowed = _literals(ROOT / "boards/linkedin/scraper.py") | _keys(
        json.loads((ROOT / "markup/linkedin/api_cards_sample.json").read_text())) | _keys(
        json.loads((ROOT / "markup/linkedin/api_posting_sample.json").read_text()))
    for src, dest in ((raw / "linkedin" / "cards-1.json", ROOT / "markup/linkedin/current_cards.json"),
                      (raw / "linkedin" / "posting-1.json", ROOT / "markup/linkedin/current_posting_1.json"),
                      (raw / "linkedin" / "posting-2.json", ROOT / "markup/linkedin/current_posting_2.json")):
        if src.exists():
            dest.write_text(json.dumps(_prune(json.loads(src.read_text()), allowed), ensure_ascii=False, indent=1))
            written.append(dest)
    for n in (1, 2):
        src = raw / "linkedin" / f"posting-key-{n}.json"
        if src.exists():
            dest = ROOT / f"markup/linkedin/current_posting_{n}.key.json"
            dest.write_text(src.read_text())
            written.append(dest)
    (ROOT / "markup/current_fixtures.json").write_text(json.dumps(
        {"captured_at_utc": json.loads((raw / "report.json").read_text())["captured_at_utc"],
         "files": sorted(str(p.relative_to(ROOT)) for p in written)}, indent=1) + "\n")
    for path in written:
        print(f"{path.relative_to(ROOT)}: {path.stat().st_size // 1024} KB")


# --- 3. check (anywhere) -----------------------------------------------------

def _strip_runtime(job: dict) -> dict:
    return {k: v for k, v in job.items() if k != "scraped_at"}


def check(raw: Path):
    """The trimmed fixtures parse exactly like the raw captures."""
    os.environ.setdefault("MARKUP_DIR", str(ROOT / "markup"))
    from boards.base import load_board_selectors
    from boards.wuzzuf import scraper as wu
    from boards.naukrigulf import scraper as ng
    from boards.indeed import scraper as ind
    from boards.linkedin import scraper as li
    problems = []

    def same(label, a, b):
        if a != b:
            problems.append(label)
            print(f"DIFF {label}")
        else:
            print(f"same {label}")

    if (raw / "wuzzuf/search-1.html").exists():
        sel = load_board_selectors("wuzzuf")
        def wjobs(html):
            return [_strip_runtime(j) for j in wu._extract_jobs(html, sel, set(), wu._extract_state(html))[0]]
        same("wuzzuf jobs", wjobs((raw / "wuzzuf/search-1.html").read_text(encoding="utf-8")),
             wjobs((ROOT / "markup/wuzzuf/current_search.html").read_text(encoding="utf-8")))
    if (raw / "naukrigulf/search_api-1.json").exists():
        base = load_board_selectors("naukrigulf")["search"]["job_link_base"]
        def njobs(body):
            return [_strip_runtime(j) for j in ng._extract_jobs(body, set(), base)[0]]
        same("naukrigulf jobs", njobs(json.loads((raw / "naukrigulf/search_api-1.json").read_text())),
             njobs(json.loads((ROOT / "markup/naukrigulf/current_search.json").read_text())))
    if (raw / "indeed/search-1.html").exists():
        def ijobs(html):
            return [_strip_runtime(j) for j in ind._extract_jobs(html, set())[0]]
        same("indeed search jobs", ijobs((raw / "indeed/search-1.html").read_text(encoding="utf-8")),
             ijobs((ROOT / "markup/indeed/current_search.html").read_text(encoding="utf-8")))
    for n in (1, 2):
        if (raw / f"indeed/detail-{n}.html").exists():
            key = json.loads((raw / f"indeed/detail-key-{n}.json").read_text())["key"]
            same(f"indeed detail {n}", ind._extract_detail((raw / f"indeed/detail-{n}.html").read_text(encoding="utf-8"), key),
                 ind._extract_detail((ROOT / f"markup/indeed/current_detail_{n}.html").read_text(encoding="utf-8"), key))
    if (raw / "linkedin/cards-1.json").exists():
        same("linkedin cards", li._parse_cards(json.loads((raw / "linkedin/cards-1.json").read_text())),
             li._parse_cards(json.loads((ROOT / "markup/linkedin/current_cards.json").read_text())))
    for n in (1, 2):
        if (raw / f"linkedin/posting-{n}.json").exists():
            key = json.loads((raw / f"linkedin/posting-key-{n}.json").read_text())["key"]
            def ljob(body, key=key):
                job, reason = li._job_from_posting(body, key, {})
                return (_strip_runtime(job) if job else None), reason
            same(f"linkedin posting {n}", ljob(json.loads((raw / f"linkedin/posting-{n}.json").read_text())),
                 ljob(json.loads((ROOT / f"markup/linkedin/current_posting_{n}.json").read_text())))
    print("CHECK", "FAILED: " + ", ".join(problems) if problems else "ok: trimmed fixtures parse like the raw pages")
    return not problems


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "capture":
        capture(Path(sys.argv[2]))
    elif step == "build":
        build(Path(sys.argv[2]))
    elif step == "check":
        sys.exit(0 if check(Path(sys.argv[2])) else 1)
    else:
        sys.exit(__doc__)
