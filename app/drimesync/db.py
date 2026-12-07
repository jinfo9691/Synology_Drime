"""SQLite state store.

Two responsibilities:

* the **job catalog** (which local folder is backed up to which Drime folder,
  with which filters and schedule);
* the **manifest** - a per-job record of every file that has been uploaded,
  storing size + mtime. This is what makes incremental sync reliable on
  Drime: the cloud does not expose modification times or content hashes, so
  rclone alone can only compare file sizes and would miss a file that changed
  without changing its length.
"""

import sqlite3
import threading
import time

from . import paths

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    name                    TEXT    NOT NULL,
    enabled                 INTEGER NOT NULL DEFAULT 1,
    mode                    TEXT    NOT NULL DEFAULT 'copy',
    local_path              TEXT    NOT NULL,
    remote_workspace_id     TEXT    NOT NULL DEFAULT '0',
    remote_path             TEXT    NOT NULL DEFAULT '',
    include_patterns        TEXT    NOT NULL DEFAULT '',
    exclude_patterns        TEXT    NOT NULL DEFAULT '',
    max_size_mb             INTEGER NOT NULL DEFAULT 0,
    min_size_kb             INTEGER NOT NULL DEFAULT 0,
    follow_symlinks         INTEGER NOT NULL DEFAULT 0,
    duplicate_policy        TEXT    NOT NULL DEFAULT 'replace',
    schedule_enabled        INTEGER NOT NULL DEFAULT 0,
    schedule_interval_min   INTEGER NOT NULL DEFAULT 360,
    run_on_start            INTEGER NOT NULL DEFAULT 0,
    last_run_at             REAL,
    next_run_at             REAL,
    created_at              REAL    NOT NULL,
    updated_at              REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    job_id          INTEGER NOT NULL,
    rel_path        TEXT    NOT NULL,
    remote_path     TEXT    NOT NULL DEFAULT '',
    size            INTEGER NOT NULL,
    mtime           REAL    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'uploaded',
    drime_hash      TEXT,
    last_synced_at  REAL,
    PRIMARY KEY (job_id, rel_path)
);

CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER NOT NULL,
    action          TEXT    NOT NULL DEFAULT 'backup',
    trigger         TEXT    NOT NULL DEFAULT 'manual',
    status          TEXT    NOT NULL DEFAULT 'running',
    started_at      REAL    NOT NULL,
    finished_at     REAL,
    total_files     INTEGER NOT NULL DEFAULT 0,
    uploaded_files  INTEGER NOT NULL DEFAULT 0,
    skipped_files   INTEGER NOT NULL DEFAULT 0,
    failed_files    INTEGER NOT NULL DEFAULT 0,
    deleted_files   INTEGER NOT NULL DEFAULT 0,
    bytes_uploaded  INTEGER NOT NULL DEFAULT 0,
    message         TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS run_logs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id   INTEGER NOT NULL,
    ts       REAL    NOT NULL,
    level    TEXT    NOT NULL,
    message  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_run_logs_run ON run_logs(run_id);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id, started_at DESC);
"""

JOB_FIELDS = (
    "name",
    "enabled",
    "mode",
    "local_path",
    "remote_workspace_id",
    "remote_path",
    "include_patterns",
    "exclude_patterns",
    "max_size_mb",
    "min_size_kb",
    "follow_symlinks",
    "duplicate_policy",
    "schedule_enabled",
    "schedule_interval_min",
    "run_on_start",
)

_LOCAL = threading.local()

#: Runs that were deleted while they were still going on. Their late log
#: lines are dropped instead of being stored without a run record.
_deleted_runs = set()


def _connect():
    conn = sqlite3.connect(str(paths.database_file()), timeout=30)
    conn.row_factory = sqlite3.Row
    # The busy handler makes a writer wait for the lock instead of failing
    # with "database is locked" right away. This is what keeps two parallel
    # jobs from breaking each other.
    conn.execute("PRAGMA busy_timeout=30000")
    # WAL is persistent: it is switched on once (see init) and must not be
    # set on every connection, because that needs a lock of its own and
    # would fail while another connection is writing.
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _write(operation, attempts=6):
    """Run a write transaction and retry when the database was locked.

    Two jobs that run at the same time write to the same database. SQLite
    serialises the writers and the busy handler makes the loser wait, but
    if that wait is not enough the write would fail with "database is
    locked". A few retries turn that hard failure into a short wait.
    """
    delay = 0.1
    for attempt in range(attempts):
        try:
            conn = connection()
            with conn:
                return operation(conn)
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if "locked" not in message and "busy" not in message:
                raise
            if attempt >= attempts - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 2.0)
    return None


def connection():
    """Return a per-thread SQLite connection."""
    conn = getattr(_LOCAL, "conn", None)
    if conn is None:
        conn = _connect()
        _LOCAL.conn = conn
    return conn


def init():
    """Create the schema and bind the connection to the current home.

    The connection is cached per thread. When the state directory changes -
    the test harness moves it, or DSM hands over a new one after the package
    was reinstalled - the cached connection would still point at the old
    file, so it is dropped here and opened again.
    """
    cached = getattr(_LOCAL, "conn", None)
    if cached is not None:
        try:
            cached.close()
        except sqlite3.Error:
            pass
        _LOCAL.conn = None
    conn = connection()
    # The write-ahead log is switched on once and stays on for every
    # connection - it lets the readers work while a job is writing.
    conn.execute("PRAGMA journal_mode=WAL")
    with conn:
        conn.executescript(_SCHEMA)


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------

def create_job(payload):
    now = time.time()
    data = {key: payload.get(key) for key in JOB_FIELDS if key in payload}
    data.setdefault("name", "New job")
    data.setdefault("enabled", 1)
    data.setdefault("mode", "copy")
    data.setdefault("local_path", "")
    data.setdefault("remote_workspace_id", "0")
    data.setdefault("remote_path", "")
    data.setdefault("include_patterns", "")
    data.setdefault("exclude_patterns", "")
    data.setdefault("max_size_mb", 0)
    data.setdefault("min_size_kb", 0)
    data.setdefault("follow_symlinks", 0)
    data.setdefault("duplicate_policy", "replace")
    data.setdefault("schedule_enabled", 0)
    data.setdefault("schedule_interval_min", 360)
    data.setdefault("run_on_start", 0)
    cols = ",".join(JOB_FIELDS)
    marks = ",".join("?" for _ in JOB_FIELDS)
    conn = connection()
    with conn:
        cur = conn.execute(
            "INSERT INTO jobs (%s, created_at, updated_at) VALUES (%s, ?, ?)"
            % (cols, marks),
            tuple(data[key] for key in JOB_FIELDS) + (now, now),
        )
    return get_job(cur.lastrowid)


def update_job(job_id, patch):
    data = {key: patch[key] for key in JOB_FIELDS if key in patch}
    if not data:
        return get_job(job_id)
    data["updated_at"] = time.time()
    assignments = ",".join("%s=?" % key for key in data)
    conn = connection()
    with conn:
        conn.execute(
            "UPDATE jobs SET %s WHERE id=?" % assignments,
            tuple(data.values()) + (job_id,),
        )
    return get_job(job_id)


def delete_job(job_id):
    conn = connection()
    with conn:
        conn.execute("DELETE FROM files WHERE job_id=?", (job_id,))
        conn.execute("DELETE FROM runs WHERE job_id=?", (job_id,))
        conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))


def get_job(job_id):
    conn = connection()
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs():
    conn = connection()
    rows = conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def jobs_due(now=None):
    now = time.time() if now is None else now
    conn = connection()
    rows = conn.execute(
        "SELECT * FROM jobs WHERE enabled=1 AND schedule_enabled=1 "
        "AND next_run_at IS NOT NULL AND next_run_at<=?",
        (now,),
    ).fetchall()
    return [dict(row) for row in rows]


def set_next_run(job_id, when):
    conn = connection()
    with conn:
        conn.execute("UPDATE jobs SET next_run_at=? WHERE id=?", (when, job_id))


def touch_last_run(job_id, when=None):
    when = time.time() if when is None else when
    conn = connection()
    with conn:
        conn.execute("UPDATE jobs SET last_run_at=? WHERE id=?", (when, job_id))


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------

def manifest_for(job_id):
    conn = connection()
    rows = conn.execute(
        "SELECT rel_path, remote_path, size, mtime, status, drime_hash, last_synced_at "
        "FROM files WHERE job_id=?",
        (job_id,),
    ).fetchall()
    return {row["rel_path"]: dict(row) for row in rows}


def manifest_entry(job_id, rel_path):
    conn = connection()
    row = conn.execute(
        "SELECT * FROM files WHERE job_id=? AND rel_path=?", (job_id, rel_path)
    ).fetchone()
    return dict(row) if row else None


_UPSERT_FILE = (
    "INSERT INTO files (job_id, rel_path, remote_path, size, mtime, status, "
    "drime_hash, last_synced_at) VALUES (?,?,?,?,?,?,?,?) "
    "ON CONFLICT(job_id, rel_path) DO UPDATE SET size=excluded.size, "
    "mtime=excluded.mtime, status=excluded.status, "
    "remote_path=excluded.remote_path, "
    "drime_hash=COALESCE(excluded.drime_hash, files.drime_hash), "
    "last_synced_at=excluded.last_synced_at"
)


def record_file(job_id, rel_path, size, mtime, status="uploaded",
               drime_hash=None, remote_path=None):
    remote_path = remote_path or rel_path
    _write(lambda conn: conn.execute(
        _UPSERT_FILE,
        (job_id, rel_path, remote_path, size, mtime, status, drime_hash,
         time.time()),
    ))


def record_files(job_id, items):
    """Store many manifest entries with a single transaction.

    One transaction per file would mean one commit (and one fsync) per
    file - with tens of thousands of files that is slow, and it keeps the
    write lock of the database busy, which is what makes a second job fail
    with "database is locked". Every entry is a dict with the keys
    ``rel_path``, ``size``, ``mtime`` and optionally ``remote_path`` and
    ``status``.
    """
    now = time.time()
    rows = []
    for item in items:
        rel_path = item["rel_path"]
        rows.append((
            job_id,
            rel_path,
            item.get("remote_path") or rel_path,
            int(item.get("size") or 0),
            float(item.get("mtime") or 0),
            item.get("status") or "uploaded",
            item.get("drime_hash"),
            now,
        ))
    if not rows:
        return 0
    _write(lambda conn: conn.executemany(_UPSERT_FILE, rows))
    return len(rows)


def forget_file(job_id, rel_path):
    conn = connection()
    with conn:
        conn.execute("DELETE FROM files WHERE job_id=? AND rel_path=?", (job_id, rel_path))


# --------------------------------------------------------------------------
# Runs and logs
# --------------------------------------------------------------------------

def start_run(job_id, trigger="manual", action="backup", status="running"):
    def insert(conn):
        cur = conn.execute(
            "INSERT INTO runs (job_id, action, trigger, status, started_at) "
            "VALUES (?,?,?,?,?)",
            (job_id, action, trigger, status, time.time()),
        )
        return cur.lastrowid

    return _write(insert)


def finish_run(run_id, status, message="", counters=None):
    counters = counters or {}

    def update(conn):
        conn.execute(
            "UPDATE runs SET status=?, finished_at=?, message=?, "
            "total_files=?, uploaded_files=?, skipped_files=?, failed_files=?, "
            "deleted_files=?, bytes_uploaded=? WHERE id=?",
            (
                status,
                time.time(),
                message,
                int(counters.get("total", 0)),
                int(counters.get("uploaded", 0)),
                int(counters.get("skipped", 0)),
                int(counters.get("failed", 0)),
                int(counters.get("deleted", 0)),
                int(counters.get("bytes", 0)),
                run_id,
            ),
        )

    _write(update)


def append_log(run_id, level, message):
    if run_id in _deleted_runs:
        return
    _write(lambda conn: conn.execute(
        "INSERT INTO run_logs (run_id, ts, level, message) VALUES (?,?,?,?)",
        (run_id, time.time(), level, message),
    ))


def append_logs(run_id, entries):
    """Insert several log lines with one transaction.

    The transfer writes one line per file, so they are collected and written
    in batches - that keeps the database from doing a fsync per file.
    """
    if not entries or run_id in _deleted_runs:
        return
    now = time.time()
    rows = [(run_id, now, level, message) for level, message in entries]
    _write(lambda conn: conn.executemany(
        "INSERT INTO run_logs (run_id, ts, level, message) VALUES (?,?,?,?)", rows
    ))


def set_run_status(run_id, status, message=None):
    """Change the status of a run without ending it.

    Used while a stop request is being processed: the record has to show
    that the transfer is being cancelled right away, long before the
    worker has finished cleaning up.
    """
    if message is None:
        _write(lambda conn: conn.execute(
            "UPDATE runs SET status=? WHERE id=?", (status, run_id)))
    else:
        _write(lambda conn: conn.execute(
            "UPDATE runs SET status=?, message=? WHERE id=?",
            (status, message, run_id)))


def recover_stale_runs():
    """Close the runs that were left behind by an earlier session.

    The service has just been started, so nothing can still be running.
    Records that still say "running" come from a session that was killed
    (a restart of the package, a reboot of the NAS); without this they
    would stay "running" forever and could not be stopped any more.
    """
    def close(conn):
        cur = conn.execute(
            "UPDATE runs SET status='failed', finished_at=?, message=? "
            "WHERE status IN ('running','stopping','queued')",
            (time.time(), "服務已重新啟動，該次執行未完成"),
        )
        return cur.rowcount

    return _write(close) or 0


def delete_run(run_id):
    """Delete a run record together with its log lines.

    A run that is still going on keeps writing into its log for a moment
    after the cancellation, so the id is remembered and late log lines are
    dropped instead of piling up as orphans.
    """
    def remove(conn):
        conn.execute("DELETE FROM run_logs WHERE run_id=?", (run_id,))
        conn.execute("DELETE FROM runs WHERE id=?", (run_id,))

    _write(remove)
    _deleted_runs.add(run_id)
    return True


def run_logs(run_id, limit=500):
    """Return the most recent log lines of a run, oldest first.

    The tail is what matters while a job is running, so the newest lines are
    returned instead of the first ones.
    """
    conn = connection()
    rows = conn.execute(
        "SELECT ts, level, message FROM ("
        "  SELECT id, ts, level, message FROM run_logs WHERE run_id=? "
        "  ORDER BY id DESC LIMIT ?"
        ") ORDER BY id",
        (run_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def get_run(run_id):
    conn = connection()
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def list_runs(job_id=None, limit=100):
    conn = connection()
    if job_id is None:
        rows = conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM runs WHERE job_id=? ORDER BY id DESC LIMIT ?",
            (job_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def running_run_for_job(job_id):
    conn = connection()
    row = conn.execute(
        "SELECT * FROM runs WHERE job_id=? AND status='running' ORDER BY id DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    return dict(row) if row else None
