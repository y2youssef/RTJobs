"""SQLite persistence: jobs, seen_ids, runs, and login state."""

import hashlib
import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from config import (DB_BUSY_TIMEOUT_SECONDS, DB_PATH, ENRICHMENT_ENABLED, ENRICHMENT_SCHEMA_VERSION,
                    NOTIFY_BATCH_SIZE, NOTIFY_PER_CHANNEL_LIMIT,
                    REPOST_MIN_GAP_HOURS, REPOST_REDELIVER_AFTER_DAYS)
from core import clock, wakeup

logger = logging.getLogger(__name__)

_active_scrape_batch = None  # Set only by this process's orchestrator.

# init_db runs its full schema step only when this file (or the enrichment
# schema version) changed since the last full run: the fingerprint of the
# code that last completed it is kept in pipeline_state under _SCHEMA_MARK.
_SCHEMA_MARK = "schema"
_FINGERPRINT = hashlib.sha256(Path(__file__).read_bytes()
                              + ENRICHMENT_SCHEMA_VERSION.encode()).hexdigest()[:16]
_LOCK_RETRY_SECONDS = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title       TEXT,
    company     TEXT,
    posted_at   TEXT,
    description TEXT,
    link        TEXT,
    extra       TEXT,
    scraped_at  TEXT,
    notified    INTEGER DEFAULT 0,
    UNIQUE(source, external_id)
);

-- Never pruned: keeps us from re-notifying jobs that fell off the buffer
CREATE TABLE IF NOT EXISTS seen_ids (
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    PRIMARY KEY (source, external_id)
);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    status      TEXT NOT NULL,
    jobs_found  INTEGER DEFAULT 0,
    error       TEXT,
    started_at  TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS login_state (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS job_enrichments (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    country TEXT NOT NULL DEFAULT 'EG',
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL DEFAULT '',
    job_family TEXT,
    specialization TEXT,
    employer_sector TEXT,
    routing_confidence TEXT,
    needs_review INTEGER,
    schema_version TEXT NOT NULL DEFAULT '',
    result_json TEXT,
    usage_json TEXT,
    input_hash TEXT,
    model TEXT,
    version TEXT,
    error TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_enrichment_pending
    ON job_enrichments(state, next_attempt_at, job_id);
CREATE TABLE IF NOT EXISTS enrichment_cache (
    input_hash TEXT PRIMARY KEY,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS enrichment_spend (
    day TEXT PRIMARY KEY,
    amount REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS scrape_health (
    source TEXT NOT NULL,
    check_name TEXT NOT NULL,
    failing INTEGER NOT NULL,
    detail TEXT NOT NULL,
    snapshot TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_alert_at TEXT,
    PRIMARY KEY (source, check_name)
);
-- Alert-rule state (core/scrape_health.py) lives in its own table, not as
-- scrape_health columns: images before Oct 10 insert into scrape_health
-- positionally, so a new column would break them after a rollback.
CREATE TABLE IF NOT EXISTS scrape_health_episodes (
    source TEXT NOT NULL,
    check_name TEXT NOT NULL,
    fail_streak INTEGER NOT NULL DEFAULT 0,
    recent_failures TEXT NOT NULL DEFAULT '[]',
    pending_note TEXT,
    PRIMARY KEY (source, check_name)
);
CREATE TABLE IF NOT EXISTS pipeline_state (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pipeline_alerts (
    check_name TEXT PRIMARY KEY,
    failing INTEGER NOT NULL,
    detail TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_alert_at TEXT,
    next_alert_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS scrape_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS enrichment_requests (
    request_id TEXT PRIMARY KEY,
    batch_id INTEGER,
    job_ids TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    state TEXT NOT NULL DEFAULT 'running',
    usage_json TEXT,
    error TEXT
);
-- Latency instrumentation: one row per measured pipeline stage
-- (chrome cold start, login, search pages, detail panels, human delays,
-- queue pickup, model requests, delivery). Written by core/timing.py.
CREATE TABLE IF NOT EXISTS latency_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    source      TEXT NOT NULL,
    stage       TEXT NOT NULL,
    seconds     REAL NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_latency_stage ON latency_events(stage, recorded_at);
-- One row per detected repost (same board job ID, fresh listing time).
-- listed_at is board-local wall time like jobs.posted_at; detected_at is UTC.
CREATE TABLE IF NOT EXISTS job_reposts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL REFERENCES jobs(id),
    listed_at   TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    redelivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_reposts_job ON job_reposts(job_id, listed_at);
"""


# Stored timestamps are UTC (core/clock.py); only jobs.posted_at is local.
now_str = clock.now_str

# PRAGMA user_version 1: operational timestamps converted from local to UTC.
_SCHEMA_VERSION = 1
_UTC_COLUMNS = {
    "jobs": ("scraped_at", "notified_at", "next_notify_at"),
    "runs": ("started_at", "finished_at"),
    "job_enrichments": ("next_attempt_at", "updated_at", "created_at"),
    "enrichment_cache": ("created_at",),
    "scrape_health": ("first_seen_at", "last_seen_at", "last_alert_at"),
    "pipeline_state": ("updated_at",),
    "pipeline_alerts": ("first_seen_at", "last_seen_at", "last_alert_at", "next_alert_at"),
    "scrape_batches": ("started_at", "finished_at"),
    "enrichment_requests": ("started_at", "finished_at"),
    "latency_events": ("recorded_at",),
}
_TIMESTAMP_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]*"


def _migrate_local_timestamps_to_utc(conn):
    """One-time conversion of local wall-time strings to UTC, in SQL.

    SQLite's 'utc' modifier applies this process's TZ rules (TZ=Africa/Cairo
    in compose), DST included. Empty deadlines ('' = due now) and NULLs stay.
    """
    for table, columns in _UTC_COLUMNS.items():
        for column in columns:
            conn.execute(f"UPDATE {table} SET {column}=datetime({column},'utc') "
                         f"WHERE {column} GLOB ?", (_TIMESTAMP_GLOB,))
    conn.execute("UPDATE pipeline_state SET value=json_set(value,'$.pause_until',"
                 "datetime(json_extract(value,'$.pause_until'),'utc')) "
                 "WHERE json_valid(value) AND json_extract(value,'$.pause_until') GLOB ?",
                 (_TIMESTAMP_GLOB,))


def is_lock_error(exc: BaseException) -> bool:
    """SQLite gave up waiting for another process's lock (busy timeout)."""
    return isinstance(exc, sqlite3.OperationalError) and (
        "locked" in str(exc) or "busy" in str(exc))


@contextmanager
def get_db(path: str = DB_PATH):
    conn = sqlite3.connect(path, timeout=DB_BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def kept_open(path: str = DB_PATH):
    """One idle connection for the life of a long-running worker.

    When the last connection to a WAL database closes, SQLite checkpoints the
    whole WAL into the main file under an EXCLUSIVE lock and deletes the WAL
    and -shm files; the next opener creates them again. Every access here opens
    and closes its own connection, so until 2026-12-06 that happened after
    nearly every quiet moment (32 times in 37 min on the PC's busy hard disk).
    While any worker holds this connection, the WAL stays and checkpoints run
    in small steps (wal_autocheckpoint). It never holds a transaction, so it
    blocks no writer and no checkpoint.
    """
    conn = sqlite3.connect(path, timeout=DB_BUSY_TIMEOUT_SECONDS)
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()  # opens the WAL
        yield conn
    finally:
        conn.close()


def _schema_current(conn=None) -> bool:
    """The full schema step already ran with this code (read-only check)."""
    if conn is None:
        try:
            with get_db() as conn:
                return _schema_current(conn)
        except sqlite3.OperationalError:  # new database: no pipeline_state yet
            return False
    row = conn.execute("SELECT value FROM pipeline_state WHERE name=?", (_SCHEMA_MARK,)).fetchone()
    try:
        return bool(row) and json.loads(row[0]).get("fingerprint") == _FINGERPRINT
    except (TypeError, ValueError, AttributeError):
        return False


def init_db(force: bool = False):
    """Create and migrate the schema; every process calls it at start.

    The full step holds the write lock (BEGIN IMMEDIATE) and scans tables, so
    it runs only when core/db.py or ENRICHMENT_SCHEMA_VERSION changed since the
    last full run (normally the first start after a deploy), or with force.
    Every other start only reads the stored fingerprint and takes no write
    lock. Until 2026-12-06 every 3-minute cycle ran it in full: on the PC's
    busy hard disk that held the lock 30-60 s and the workers crashed on
    "database is locked". A rollback image runs its own full step every start
    (older code) and leaves the fingerprint alone.
    """
    if not force and _schema_current():
        return
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
        if not force and _schema_current(conn):
            return  # another process completed it while this one waited
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
        for name, definition in {
            "notify_attempts": "INTEGER NOT NULL DEFAULT 0",
            "next_notify_at": "TEXT NOT NULL DEFAULT ''",
            "destination_chat_id": "TEXT",
            "notified_at": "TEXT",
            # Listing time of the repost being (re)delivered; NULL = original.
            "reposted_at": "TEXT",
        }.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
        enrichment_columns = {row["name"] for row in conn.execute("PRAGMA table_info(job_enrichments)")}
        for name, definition in {
            "job_family": "TEXT", "specialization": "TEXT", "employer_sector": "TEXT",
            "routing_confidence": "TEXT", "needs_review": "INTEGER",
            "schema_version": "TEXT NOT NULL DEFAULT ''",
            "created_at": "TEXT",
            "batch_id": "INTEGER",
        }.items():
            if name not in enrichment_columns:
                conn.execute(f"ALTER TABLE job_enrichments ADD COLUMN {name} {definition}")
        if 'batch_id' not in {row['name'] for row in conn.execute('PRAGMA table_info(runs)')}:
            conn.execute('ALTER TABLE runs ADD COLUMN batch_id INTEGER')
        # Keep previous results for audit; never reinterpret an industry as a
        # profession or enqueue a paid historical reclassification implicitly.
        conn.execute("UPDATE job_enrichments SET state='obsolete' "
                     "WHERE state IN ('ready','fallback') AND schema_version != ?",
                     (ENRICHMENT_SCHEMA_VERSION,))
        conn.execute("UPDATE job_enrichments SET created_at=COALESCE("
                     "(SELECT scraped_at FROM jobs WHERE jobs.id=job_id), updated_at, ?) "
                     "WHERE created_at IS NULL", (now_str(),))
        # Recover only unfinished operational fallbacks from the current
        # contract. Already delivered jobs are never resent by this migration.
        conn.execute("UPDATE jobs SET destination_chat_id=NULL WHERE notified=0 AND id IN "
                     "(SELECT job_id FROM job_enrichments WHERE state='fallback' AND schema_version=?)",
                     (ENRICHMENT_SCHEMA_VERSION,))
        conn.execute("UPDATE job_enrichments SET state='pending',next_attempt_at='' "
                     "WHERE state='fallback' AND schema_version=? AND job_id IN "
                     "(SELECT id FROM jobs WHERE notified=0)", (ENRICHMENT_SCHEMA_VERSION,))
        conn.execute("CREATE INDEX IF NOT EXISTS idx_enrichment_family_sector "
                     "ON job_enrichments(schema_version, job_family, employer_sector)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_pending_source "
                     "ON jobs(source, posted_at, id) WHERE notified = 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_pending "
                     "ON jobs(posted_at, id) WHERE notified = 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_source_id ON runs(source,id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_enrichment_batch ON job_enrichments(batch_id,state)")
        # Versioned, transactional migrations: the first process to start a
        # new release converts once; the others wait on BEGIN IMMEDIATE.
        if conn.execute("PRAGMA user_version").fetchone()[0] < _SCHEMA_VERSION:
            _migrate_local_timestamps_to_utc(conn)
            conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        conn.execute("INSERT INTO pipeline_state VALUES (?,?,?) ON CONFLICT(name) DO UPDATE "
                     "SET value=excluded.value,updated_at=excluded.updated_at",
                     (_SCHEMA_MARK, json.dumps({"fingerprint": _FINGERPRINT}), now_str()))


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


def save_jobs(jobs: list[dict], blocked: list[tuple[str, str]] | None = None,
              enqueue: bool | None = None) -> int:
    """Save raw jobs, dedupe IDs and queue entries in one atomic transaction.

    Only newly inserted jobs are queued. Repeated scrapes never reset delivery
    or enqueue historical jobs. No model/network work occurs in this transaction.
    """
    if enqueue is None:
        enqueue = ENRICHMENT_ENABLED
    inserted = 0
    with get_db() as conn:
        for job in jobs:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO jobs
                    (source, external_id, title, company, posted_at,
                     description, link, extra, scraped_at)
                VALUES
                    (:source, :external_id, :title, :company, :posted_at,
                     :description, :link, :extra, :scraped_at)
                """,
                {
                    "source": job["source"],
                    "external_id": str(job["external_id"]),
                    "title": job.get("title"),
                    "company": job.get("company"),
                    "posted_at": job.get("posted_at"),
                    "description": job.get("description"),
                    "link": job.get("link"),
                    "extra": json.dumps(job.get("extra") or {}, ensure_ascii=False),
                    "scraped_at": job.get("scraped_at") or now_str(),
                },
            )

            if cur.rowcount:
                inserted += 1
                if enqueue:
                    conn.execute("INSERT INTO job_enrichments (job_id, country, updated_at, created_at, batch_id) VALUES (?, ?, ?, ?, ?)",
                                 (cur.lastrowid, job.get("country") or "EG", now_str(), now_str(), _active_scrape_batch))
        ids = [(j["source"], str(j["external_id"])) for j in jobs]
        ids.extend(blocked or [])
        conn.executemany("INSERT OR IGNORE INTO seen_ids (source, external_id) VALUES (?, ?)", ids)
    return inserted


def seen_ids_for(source: str, external_ids) -> set[str]:
    """Check only this page's IDs using the existing composite primary key."""
    ids = list(dict.fromkeys(str(key) for key in external_ids if key))
    found = set()
    with get_db() as conn:
        for offset in range(0, len(ids), 200):
            batch = ids[offset:offset + 200]
            placeholders = ",".join("?" for _ in batch)
            found.update(row[0] for row in conn.execute(
                f"SELECT external_id FROM seen_ids WHERE source=? AND external_id IN ({placeholders})",
                [source, *batch]))
    return found


def _wall_time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def record_listings(source: str, listings: dict[str, str]) -> dict:
    """Detect reposts among already-saved jobs from their current listing times.

    `listings` maps external_id -> the board's listing time (local wall time,
    the posted_at format) for cards the board already knew. A listing at least
    REPOST_MIN_GAP_HOURS newer than the stored posted_at and the last recorded
    repost is a repost: the employer refreshed the job and it kept its ID. It
    is always recorded in job_reposts; it is re-sent only when our last
    delivery is older than REPOST_REDELIVER_AFTER_DAYS (legacy deliveries
    without notified_at count as old). Re-sending resets delivery, clears the
    frozen destination so it routes by its current family, and queues
    classification inside this scrape cycle when there is no current result.
    """
    report = {"reposts": 0, "requeued": []}
    if not listings:
        return report
    gap = timedelta(hours=REPOST_MIN_GAP_HOURS)
    fresh_after = datetime.now() - timedelta(days=2)  # wall time, like listings
    delivered_before = clock.utcnow() - timedelta(days=REPOST_REDELIVER_AFTER_DAYS)
    ids = list(dict.fromkeys(str(key) for key in listings))
    with get_db() as conn:
        rows = []
        for offset in range(0, len(ids), 200):
            batch = ids[offset:offset + 200]
            rows += conn.execute(
                "SELECT j.id, j.external_id, j.posted_at, j.notified, j.notified_at,"
                " (SELECT MAX(listed_at) FROM job_reposts r WHERE r.job_id = j.id) AS last_repost,"
                " e.job_id AS enrichment_id, e.state, e.schema_version"
                " FROM jobs j LEFT JOIN job_enrichments e ON e.job_id = j.id"
                f" WHERE j.source = ? AND j.external_id IN ({','.join('?' * len(batch))})",
                [source, *batch]).fetchall()
        for row in rows:
            listed = _wall_time(listings[row["external_id"]])
            known = [t for t in (_wall_time(row["posted_at"]), _wall_time(row["last_repost"])) if t]
            if listed is None or not known or listed < fresh_after or listed - max(known) < gap:
                continue
            report["reposts"] += 1
            last_delivery = _wall_time(row["notified_at"])
            due = bool(row["notified"]) and (last_delivery is None or last_delivery < delivered_before)
            listed_at = listed.strftime("%Y-%m-%d %H:%M")
            conn.execute("INSERT INTO job_reposts (job_id, listed_at, detected_at, redelivered) VALUES (?, ?, ?, ?)",
                         (row["id"], listed_at, now_str(), int(due)))
            if not due:
                continue
            conn.execute("UPDATE jobs SET notified = 0, next_notify_at = '', notify_attempts = 0,"
                         " destination_chat_id = NULL, reposted_at = ? WHERE id = ?", (listed_at, row["id"]))
            if ENRICHMENT_ENABLED:
                if row["state"] == "ready" and row["schema_version"] == ENRICHMENT_SCHEMA_VERSION:
                    # "Ready since now", so queue-age metrics and alerts stay honest.
                    conn.execute("UPDATE job_enrichments SET updated_at = ? WHERE job_id = ?", (now_str(), row["id"]))
                elif row["enrichment_id"] is None:
                    conn.execute("INSERT INTO job_enrichments (job_id, country, updated_at, created_at, batch_id)"
                                 " VALUES (?, 'EG', ?, ?, ?)", (row["id"], now_str(), now_str(), _active_scrape_batch))
                else:
                    conn.execute("UPDATE job_enrichments SET state = 'pending', attempts = 0, next_attempt_at = '',"
                                 " error = NULL, created_at = ?, updated_at = ?, batch_id = ? WHERE job_id = ?",
                                 (now_str(), now_str(), _active_scrape_batch, row["id"]))
            report["requeued"].append(row["id"])
    if report["requeued"]:
        wakeup.notify("delivery")
    return report


def get_unnotified(source: str | None = None, limit: int = NOTIFY_BATCH_SIZE) -> list[sqlite3.Row]:
    """Read a bounded delivery batch without loading full job descriptions."""
    with get_db() as conn:
        where = "j.notified = 0 AND j.next_notify_at <= ?"
        args = [now_str()]
        if ENRICHMENT_ENABLED:
            where += " AND (e.job_id IS NULL OR (e.state='ready' AND e.schema_version=?))"
            args.append(ENRICHMENT_SCHEMA_VERSION)
        if source:
            where += " AND j.source = ?"
            args.append(source)
        args.extend((NOTIFY_PER_CHANNEL_LIMIT, max(0, limit)))
        return conn.execute(
            "SELECT * FROM (SELECT j.id, j.source, j.title, j.company, j.posted_at, j.link, j.extra, j.reposted_at, j.scraped_at,"
            " j.destination_chat_id, e.job_family, e.employer_sector, e.country, e.needs_review, ROW_NUMBER() OVER (PARTITION BY "
            " COALESCE(j.destination_chat_id, e.job_family, 'legacy')"
            " ORDER BY j.posted_at, j.id) AS channel_rank FROM jobs j"
            " LEFT JOIN job_enrichments e ON e.job_id = j.id WHERE " + where +
            ") WHERE channel_rank <= ? ORDER BY channel_rank, posted_at, id LIMIT ?", args,
        ).fetchall()


def mark_notified(job_id: int):
    """Called right after the job's message went out: never gives up on a
    lock wait. A crash here would re-send the job after the restart."""
    while True:
        try:
            with get_db() as conn:
                conn.execute("UPDATE jobs SET notified = 1,notified_at=? WHERE id = ?", (now_str(), job_id))
            return
        except sqlite3.OperationalError as exc:
            if not is_lock_error(exc):
                raise
            logger.warning("Job %s was sent but is not marked yet (%s); retrying in %ss",
                           job_id, exc, _LOCK_RETRY_SECONDS)
            time.sleep(_LOCK_RETRY_SECONDS)


def set_destination(job_id: int, chat_id: str):
    with get_db() as conn:
        conn.execute("UPDATE jobs SET destination_chat_id = COALESCE(destination_chat_id, ?) WHERE id = ?",
                     (str(chat_id), job_id))


def defer_notification(job_id: int, minimum_delay: float = 0, count_attempt: bool = True):
    """Retry later. Failures back off exponentially and count toward the
    delivery-retries alert; a rate-limit wait (count_attempt=False) does neither."""
    with get_db() as conn:
        row = conn.execute("SELECT notify_attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row:
            seconds = (max(minimum_delay, min(3600, 60 * 2 ** min(row[0], 6))) if count_attempt
                       else max(1, minimum_delay))
            conn.execute("UPDATE jobs SET notify_attempts = notify_attempts + ?, next_notify_at = ? WHERE id = ?",
                         (int(count_attempt), clock.after(seconds), job_id))


def pending_enrichments(limit: int) -> list[sqlite3.Row]:
    with get_db() as conn:
        return conn.execute(
            "SELECT j.*, e.attempts,e.error FROM job_enrichments e JOIN jobs j ON j.id=e.job_id"
            " WHERE e.state='pending' AND e.next_attempt_at <= ? ORDER BY e.job_id LIMIT ?",
            (now_str(), limit),
        ).fetchall()


def pending_enrichment_batch() -> list[sqlite3.Row]:
    """Select every pending job from one finished cycle, with no count cap.

    Pre-migration queued rows (NULL batch_id) form one legacy queue batch. A
    retry never silently sends only the due subset of a partially deferred batch.
    """
    with get_db() as conn:
        batch = conn.execute("SELECT e.batch_id FROM job_enrichments e "
            "LEFT JOIN scrape_batches b ON b.id=e.batch_id WHERE e.state='pending' "
            "AND (e.batch_id IS NULL OR b.status!='running') GROUP BY e.batch_id "
            "HAVING MAX(e.next_attempt_at)<=? ORDER BY MIN(e.created_at),MIN(e.job_id) LIMIT 1",
            (now_str(),)).fetchone()
        if batch is None:
            return []
        return conn.execute("SELECT j.*,e.attempts,e.batch_id,e.error FROM job_enrichments e "
            "JOIN jobs j ON j.id=e.job_id WHERE e.state='pending' AND e.batch_id IS ? ORDER BY e.job_id",
            (batch[0],)).fetchall()


def active_batch() -> int | None:
    return _active_scrape_batch


def set_active_batch(batch_id: int | None):
    """Attach this process's saves/runs to a cycle started by another process
    (main.py runs each board as a child of the cycle's parent)."""
    global _active_scrape_batch
    _active_scrape_batch = batch_id


def start_scrape_batch() -> int:
    global _active_scrape_batch
    with get_db() as conn:
        # Ofelia serializes scraper processes. A previous unfinished cycle was
        # interrupted; release its already-saved jobs without mixing cycles.
        recovered = conn.execute("UPDATE scrape_batches SET status='interrupted',finished_at=? WHERE status='running'", (now_str(),)).rowcount
        row = conn.execute("INSERT INTO scrape_batches(started_at) VALUES (?)", (now_str(),))
        _active_scrape_batch = row.lastrowid
    if recovered and ENRICHMENT_ENABLED:
        wakeup.notify('enrichment')
    return _active_scrape_batch


def finish_scrape_batch(batch_id: int, interrupted: bool = False):
    global _active_scrape_batch
    with get_db() as conn:
        statuses = [row[0] for row in conn.execute('SELECT status FROM runs WHERE batch_id=?', (batch_id,))]
        status = 'interrupted' if interrupted else ('ok' if all(value == 'ok' for value in statuses) else 'degraded')
        conn.execute('UPDATE scrape_batches SET status=?,finished_at=? WHERE id=?', (status, now_str(), batch_id))
    _active_scrape_batch = None
    if ENRICHMENT_ENABLED:
        wakeup.notify('enrichment')


def start_enrichment_request(request_id: str, batch_id: int | None, job_ids: list[int]):
    with get_db() as conn:
        conn.execute('INSERT INTO enrichment_requests(request_id,batch_id,job_ids,started_at) VALUES (?,?,?,?)',
                     (request_id, batch_id, json.dumps(job_ids), now_str()))


def finish_enrichment_request(request_id: str, usage: dict, error: str = ''):
    with get_db() as conn:
        conn.execute('UPDATE enrichment_requests SET state=?,finished_at=?,usage_json=?,error=? WHERE request_id=?',
                     ('failed' if error else 'ready', now_str(), json.dumps(usage), error, request_id))


def forget_cached_enrichment(input_hash: str):
    with get_db() as conn:
        conn.execute('DELETE FROM enrichment_cache WHERE input_hash=?', (input_hash,))


def cached_enrichment(input_hash: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT result_json FROM enrichment_cache WHERE input_hash=?", (input_hash,)).fetchone()
        return json.loads(row[0]) if row else None


def finish_enrichment(job_id: int, result: dict, input_hash: str, model: str,
                      version: str, fallback: bool = False, error: str = "", usage: dict | None = None,
                      connection=None):
    if connection is None:
        with get_db() as conn:
            finish_enrichment(job_id, result, input_hash, model, version, fallback, error, usage, conn)
        if not fallback:
            wakeup.notify('delivery')
        return
    payload = json.dumps(result, ensure_ascii=False)
    classification = result["classification"]
    conn = connection
    conn.execute("UPDATE job_enrichments SET state=?, job_family=?, specialization=?, employer_sector=?,"
                 " routing_confidence=?, needs_review=?, schema_version=?, result_json=?, input_hash=?,"
                 " model=?, version=?, error=?, usage_json=?, updated_at=? WHERE job_id=?",
                 ("fallback" if fallback else "ready", classification["job_family"],
                  classification["specialization"], classification["employer_sector"],
                  classification["routing_confidence"], int(classification["needs_review"]), ENRICHMENT_SCHEMA_VERSION,
                  payload, input_hash, model, version, error, json.dumps(usage or {}), now_str(), job_id))
    if not fallback:
        conn.execute("INSERT OR REPLACE INTO enrichment_cache VALUES (?, ?, ?)",
                     (input_hash, payload, now_str()))

def finish_enrichment_batch(entries: list[dict], model: str, version: str,
                            request_id: str | None = None, usage: dict | None = None):
    """Publish a fully validated response atomically to the delivery worker."""
    with get_db() as conn:
        for entry in entries:
            finish_enrichment(entry['job_id'], entry['result'], entry['input_hash'], model,
                              version, usage=entry.get('usage'), connection=conn)
        if request_id:
            conn.execute("UPDATE enrichment_requests SET state='ready',finished_at=?,usage_json=? WHERE request_id=?",
                         (now_str(), json.dumps(usage or {}), request_id))
    if entries:
        wakeup.notify('delivery')


def retry_enrichment_batch(jobs: list[dict], error: str, retry_at: str, attempted: bool):
    """Defer a cycle atomically so restart cannot pick a partially updated batch."""
    with get_db() as conn:
        conn.executemany("UPDATE job_enrichments SET attempts=?,next_attempt_at=?,error=?,updated_at=? WHERE job_id=?",
                         [(job.get('attempts', 0) + int(attempted), retry_at, error, now_str(), job['id']) for job in jobs])


def quarantine_enrichments(entries: list[tuple[int, str]]):
    """Set aside jobs whose stored input cannot be prepared (never delivered).

    After fixing the data, requeue with:
    UPDATE job_enrichments SET state='pending', next_attempt_at='' WHERE state='input_error'
    """
    with get_db() as conn:
        conn.executemany("UPDATE job_enrichments SET state='input_error',error=?,updated_at=? "
                         "WHERE job_id=? AND state='pending'",
                         [(error, now_str(), job_id) for job_id, error in entries])


def set_pipeline_state(name: str, value: dict):
    with get_db() as conn:
        conn.execute("INSERT INTO pipeline_state VALUES (?,?,?) ON CONFLICT(name) DO UPDATE "
                     "SET value=excluded.value,updated_at=excluded.updated_at",
                     (name, json.dumps(value), now_str()))


def get_pipeline_state(name: str) -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM pipeline_state WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else {}


def touch_worker(name: str, phase: str):
    """Heartbeat for the monitor; best effort. One that cannot get the write
    lock is skipped (the next one follows within 30 s): until 2026-12-06 it
    crashed the worker."""
    try:
        set_pipeline_state("worker:" + name, {"phase": phase})
    except sqlite3.OperationalError as exc:
        if not is_lock_error(exc):
            raise
        logger.warning("Heartbeat %s/%s skipped: %s", name, phase, exc)


def record_latency(source: str, stage: str, seconds: float, detail: dict | None = None):
    """One latency measurement row (core/timing.py); detail stored as JSON."""
    with get_db() as conn:
        conn.execute("INSERT INTO latency_events(recorded_at, source, stage, seconds, detail) VALUES (?,?,?,?,?)",
                     (now_str(), source, stage, seconds,
                      json.dumps(detail, ensure_ascii=False) if detail else None))


def scrape_batch_finished_at(batch_id) -> str | None:
    """Cycle commit time — the anchor for enrichment queue-delay metrics."""
    if batch_id is None:
        return None
    with get_db() as conn:
        row = conn.execute("SELECT finished_at FROM scrape_batches WHERE id=?", (batch_id,)).fetchone()
        return row[0] if row else None


def oldest_undelivered_ready_at() -> str | None:
    """Oldest ready-but-undelivered timestamp — delivery queue-delay anchor."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT MIN(CASE WHEN e.job_id IS NULL THEN j.scraped_at ELSE e.updated_at END) AS oldest "
            "FROM jobs j LEFT JOIN job_enrichments e ON e.job_id=j.id "
            "WHERE j.notified=0 AND (e.job_id IS NULL OR (e.state='ready' AND e.schema_version=?))",
            (ENRICHMENT_SCHEMA_VERSION,)).fetchone()
        return row[0] if row else None


def reserve_enrichment_spend(day: str, amount: float, budget: float) -> bool:
    """Reserve a conservative upper bound before sending a paid request."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT OR IGNORE INTO enrichment_spend(day) VALUES (?)", (day,))
        current = conn.execute("SELECT amount FROM enrichment_spend WHERE day=?", (day,)).fetchone()[0]
        if current + amount > budget:
            return False
        conn.execute("UPDATE enrichment_spend SET amount=amount+? WHERE day=?", (amount, day))
        return True


def reconcile_enrichment_spend(day: str, reserved: float, actual: float):
    with get_db() as conn:
        conn.execute("UPDATE enrichment_spend SET amount=MAX(0,amount+?) WHERE day=?", (actual-reserved, day))


# ---------------------------------------------------------------------------
# Runs (audit)
# ---------------------------------------------------------------------------


def start_run(source: str) -> int:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO runs (source, status, started_at,batch_id) VALUES (?, 'running', ?,?)",
            (source, now_str(), _active_scrape_batch),
        )
        return cur.lastrowid


def finish_stuck_runs(batch_id: int | None, source: str, status: str, error: str) -> int:
    """Close a board's runs in this batch that its killed process left open.

    jobs_found counts the jobs the board saved before it was killed (boards
    save each job immediately), so reports see what the run delivered.
    """
    with get_db() as conn:
        return conn.execute("UPDATE runs SET status=?, error=?, finished_at=?,"
                            " jobs_found=(SELECT COUNT(*) FROM jobs j WHERE j.source=runs.source"
                            " AND j.scraped_at>=runs.started_at) WHERE batch_id IS ? AND source=?"
                            " AND status IN ('running', 'interrupted')",
                            (status, error, now_str(), batch_id, source)).rowcount


def finish_run(run_id: int, status: str, jobs_found: int = 0, error: str = ""):
    with get_db() as conn:
        conn.execute(
            "UPDATE runs SET status = ?, jobs_found = ?, error = ?,"
            " finished_at = ? WHERE id = ?",
            (status, jobs_found, error, now_str(), run_id),
        )


# ---------------------------------------------------------------------------
# Login state (key/value)
# ---------------------------------------------------------------------------


def get_state(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute(
            "SELECT value FROM login_state WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default


def set_state(key: str, value):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO login_state (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
