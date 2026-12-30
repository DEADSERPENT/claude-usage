"""
scanner.py - Scans Claude Code JSONL transcript files and stores data in SQLite.

Includes schema migration support for adding new features (user_id, anomalies,
etc.) to existing databases without data loss.
"""

import json
import os
import glob
import sqlite3
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone

from config import DB_PATH, PROJECTS_DIR, ACTIVE_USER

# Prevents concurrent scans from racing within the same process (e.g. daemon
# timer firing at the same time as a file-watcher callback).
_SCAN_LOCK = threading.Lock()


def get_db(db_path=DB_PATH):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _column_exists(conn, table: str, column: str) -> bool:
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(c["name"] == column for c in cols)


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) as cnt FROM sqlite_master WHERE type='table' AND name=?",
        (table,)
    ).fetchone()
    return row["cnt"] > 0


def _get_schema_version(conn) -> int:
    """Get current schema version from migrations tracking table."""
    try:
        row = conn.execute("SELECT MAX(version) as v FROM applied_migrations").fetchone()
        return row["v"] or 0 if row else 0
    except Exception:
        return 0


def _apply_migrations(conn):
    """Apply pending schema migrations."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS applied_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT,
            applied_at TEXT DEFAULT (datetime('now'))
        )
    """)

    current = _get_schema_version(conn)

    migrations = [
        (1, "add_tags_table", """
            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                tag_name TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now')),
                UNIQUE(session_id, tag_name)
            );
            CREATE INDEX IF NOT EXISTS idx_tags_session ON tags(session_id);
            CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(tag_name);
        """),
        (2, "add_rollup_table", """
            CREATE TABLE IF NOT EXISTS daily_rollups (
                day TEXT NOT NULL,
                model TEXT,
                project_name TEXT,
                total_input_tokens INTEGER DEFAULT 0,
                total_output_tokens INTEGER DEFAULT 0,
                total_cache_read INTEGER DEFAULT 0,
                total_cache_creation INTEGER DEFAULT 0,
                turn_count INTEGER DEFAULT 0,
                session_count INTEGER DEFAULT 0,
                est_cost_usd REAL DEFAULT 0,
                rolled_up_at TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (day, model, project_name)
            );
        """),
        (3, "add_fts5_sessions", """
            CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
                session_id, project_name, git_branch, model,
                content='sessions',
                content_rowid='rowid'
            );
        """),
        (4, "add_webhook_log", """
            CREATE TABLE IF NOT EXISTS webhook_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fired_at TEXT DEFAULT (datetime('now')),
                metric TEXT,
                level TEXT,
                url TEXT,
                status TEXT,
                response_code INTEGER
            );
        """),
        (5, "add_auth_tokens", """
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token TEXT PRIMARY KEY,
                user_id TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                expires_at TEXT,
                role TEXT DEFAULT 'viewer'
            );
        """),
    ]

    for version, name, sql in migrations:
        if version > current:
            try:
                conn.executescript(sql)
                conn.execute(
                    "INSERT INTO applied_migrations (version, name) VALUES (?, ?)",
                    (version, name)
                )
                conn.commit()
            except Exception as e:
                print(f"  Migration {version} ({name}) failed: {e}")


def init_db(conn):
    # WAL mode allows concurrent readers and writers without blocking
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            session_id      TEXT PRIMARY KEY,
            project_name    TEXT,
            first_timestamp TEXT,
            last_timestamp  TEXT,
            git_branch      TEXT,
            total_input_tokens      INTEGER DEFAULT 0,
            total_output_tokens     INTEGER DEFAULT 0,
            total_cache_read        INTEGER DEFAULT 0,
            total_cache_creation    INTEGER DEFAULT 0,
            model           TEXT,
            turn_count      INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS turns (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id              TEXT,
            timestamp               TEXT,
            model                   TEXT,
            input_tokens            INTEGER DEFAULT 0,
            output_tokens           INTEGER DEFAULT 0,
            cache_read_tokens       INTEGER DEFAULT 0,
            cache_creation_tokens   INTEGER DEFAULT 0,
            tool_name               TEXT,
            cwd                     TEXT
        );

        CREATE TABLE IF NOT EXISTS processed_files (
            path    TEXT PRIMARY KEY,
            mtime   REAL,
            lines   INTEGER
        );

        CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id);
        CREATE INDEX IF NOT EXISTS idx_turns_timestamp ON turns(timestamp);
        CREATE INDEX IF NOT EXISTS idx_sessions_first ON sessions(first_timestamp);
    """)

    # ── Schema migrations ─────────────────────────────────────────────────────
    # Add user_id to sessions and turns for multi-user simulation
    if not _column_exists(conn, "sessions", "user_id"):
        conn.execute("ALTER TABLE sessions ADD COLUMN user_id TEXT DEFAULT 'default'")
    if not _column_exists(conn, "turns", "user_id"):
        conn.execute("ALTER TABLE turns ADD COLUMN user_id TEXT DEFAULT 'default'")

    # Claude Code writes one JSONL line per content block (thinking, text,
    # tool_use ...) and copies the same usage object onto every one of them,
    # and resumed sessions copy earlier messages into a new file.  message_id
    # lets us store each API response once.
    if not _column_exists(conn, "turns", "message_id"):
        conn.execute("ALTER TABLE turns ADD COLUMN message_id TEXT")
    if not _column_exists(conn, "turns", "request_id"):
        conn.execute("ALTER TABLE turns ADD COLUMN request_id TEXT")
    if not _column_exists(conn, "turns", "cache_creation_1h_tokens"):
        conn.execute("ALTER TABLE turns ADD COLUMN cache_creation_1h_tokens INTEGER DEFAULT 0")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_turns_message "
        "ON turns(message_id) WHERE message_id IS NOT NULL"
    )
    # Cost of turns already rolled up, priced at their own models when they
    # were removed, so session costs stay right after retention runs.
    if not _column_exists(conn, "sessions", "rolled_up_cost_usd"):
        conn.execute("ALTER TABLE sessions ADD COLUMN rolled_up_cost_usd REAL DEFAULT 0")

    # Users table for multi-user management
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id     TEXT PRIMARY KEY,
            display_name TEXT,
            role        TEXT DEFAULT 'admin',
            created_at  TEXT DEFAULT (datetime('now')),
            last_active TEXT
        );

        CREATE TABLE IF NOT EXISTS anomalies (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            detected_at TEXT DEFAULT (datetime('now')),
            metric      TEXT,
            value       REAL,
            baseline    REAL,
            factor      REAL,
            severity    TEXT,
            message     TEXT,
            session_id  TEXT,
            user_id     TEXT DEFAULT 'default',
            acknowledged INTEGER DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_anomalies_date ON anomalies(detected_at);
        CREATE INDEX IF NOT EXISTS idx_turns_user ON turns(user_id);
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
    """)

    # Ensure default user exists
    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, display_name, role) VALUES ('default', 'Default User', 'admin')"
    )

    _apply_migrations(conn)

    conn.commit()


def rebuild_fts(db_path=DB_PATH):
    """Rebuild the FTS5 index for full-text search."""
    conn = get_db(db_path)
    try:
        conn.execute("DELETE FROM sessions_fts")
        conn.execute("""
            INSERT INTO sessions_fts(rowid, session_id, project_name, git_branch, model)
            SELECT rowid, session_id, COALESCE(project_name, ''),
                   COALESCE(git_branch, ''), COALESCE(model, '')
            FROM sessions
        """)
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def search_sessions_fts(query: str, db_path=DB_PATH, limit: int = 50) -> list[dict]:
    """Full-text search across sessions."""
    conn = get_db(db_path)
    try:
        rows = conn.execute("""
            SELECT s.session_id, s.project_name, s.git_branch, s.model,
                   s.turn_count, s.total_input_tokens, s.total_output_tokens,
                   s.last_timestamp
            FROM sessions_fts
            JOIN sessions s ON s.rowid = sessions_fts.rowid
            WHERE sessions_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (query, limit)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def rollup_old_data(db_path=DB_PATH, retention_days: int = 90):
    """Squash raw turn data older than retention_days into daily aggregates."""
    from config import calc_cost

    conn = get_db(db_path)
    init_db(conn)
    cutoff = (datetime.now() - timedelta(days=retention_days)).strftime("%Y-%m-%d")

    # Aggregate old turns into daily_rollups
    rows = conn.execute("""
        SELECT date(timestamp, 'localtime') as day,
               COALESCE(model, 'unknown') as model,
               COALESCE(
                   (SELECT project_name FROM sessions WHERE session_id = t.session_id),
                   'unknown'
               ) as project_name,
               SUM(input_tokens) as inp,
               SUM(output_tokens) as out,
               SUM(cache_read_tokens) as cr,
               SUM(cache_creation_tokens) as cc,
               COUNT(*) as turn_count,
               COUNT(DISTINCT session_id) as session_count
        FROM turns t
        WHERE date(timestamp, 'localtime') < ?
        GROUP BY day, model, project_name
    """, (cutoff,)).fetchall()

    for r in rows:
        cost = calc_cost(r["model"], r["inp"] or 0, r["out"] or 0,
                        r["cr"] or 0, r["cc"] or 0)
        conn.execute("""
            INSERT OR REPLACE INTO daily_rollups
                (day, model, project_name, total_input_tokens, total_output_tokens,
                 total_cache_read, total_cache_creation, turn_count, session_count, est_cost_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (r["day"], r["model"], r["project_name"],
              r["inp"] or 0, r["out"] or 0, r["cr"] or 0, r["cc"] or 0,
              r["turn_count"], r["session_count"], round(cost, 6)))

    # Remember what the removed turns cost, per session and at their own
    # models, before the detail is gone.
    for r in conn.execute("""
        SELECT session_id, model,
               SUM(input_tokens) AS inp, SUM(output_tokens) AS out,
               SUM(cache_read_tokens) AS cr, SUM(cache_creation_tokens) AS cc,
               SUM(COALESCE(cache_creation_1h_tokens, 0)) AS cc1h
        FROM turns WHERE date(timestamp, 'localtime') < ?
        GROUP BY session_id, model
    """, (cutoff,)).fetchall():
        conn.execute(
            "UPDATE sessions SET rolled_up_cost_usd = COALESCE(rolled_up_cost_usd, 0) + ? "
            "WHERE session_id = ?",
            (calc_cost(r["model"], r["inp"] or 0, r["out"] or 0, r["cr"] or 0,
                       r["cc"] or 0, r["cc1h"] or 0), r["session_id"]))

    # Delete old turns
    deleted = conn.execute(
        "DELETE FROM turns WHERE date(timestamp, 'localtime') < ?", (cutoff,)
    ).rowcount

    conn.commit()
    if deleted > 0:
        conn.execute("VACUUM")   # must run outside a transaction
    conn.close()

    return {"rolled_up_days": len(rows), "deleted_turns": deleted, "cutoff": cutoff}


def project_name_from_cwd(cwd):
    """Derive a friendly project name from cwd path."""
    if not cwd:
        return "unknown"
    # Normalize to forward slashes, take last 2 components
    parts = cwd.replace("\\", "/").rstrip("/").split("/")
    if len(parts) >= 2:
        return "/".join(parts[-2:])
    return parts[-1] if parts else "unknown"


_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens",
                 "cache_creation_tokens", "cache_creation_1h_tokens")


def turn_from_record(record):
    """Turn one assistant JSONL record into a turn dict, or None if it has no usage."""
    if record.get("type") != "assistant":
        return None
    session_id = record.get("sessionId")
    if not session_id:
        return None
    msg = record.get("message") or {}
    if not isinstance(msg, dict):
        return None
    usage = msg.get("usage") or {}

    input_tokens = usage.get("input_tokens", 0) or 0
    output_tokens = usage.get("output_tokens", 0) or 0
    cache_read = usage.get("cache_read_input_tokens", 0) or 0
    cache_creation = usage.get("cache_creation_input_tokens", 0) or 0
    breakdown = usage.get("cache_creation") or {}
    cache_1h = (breakdown.get("ephemeral_1h_input_tokens", 0) or 0) if isinstance(breakdown, dict) else 0

    if input_tokens + output_tokens + cache_read + cache_creation == 0:
        return None

    tool_name = None
    content = msg.get("content") or []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "tool_use":
                tool_name = item.get("name")
                break

    return {
        "session_id": session_id,
        "message_id": msg.get("id") or None,
        "request_id": record.get("requestId") or None,
        "timestamp": record.get("timestamp", ""),
        "model": msg.get("model", ""),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_creation_tokens": cache_creation,
        "cache_creation_1h_tokens": min(cache_1h, cache_creation),
        "tool_name": tool_name,
        "cwd": record.get("cwd", ""),
    }


def _merge_turn(into, other):
    """Merge a duplicate record of the same API response into *into*.

    Usage is copied onto every content block, but streamed records can carry a
    partial output count, so the largest value of each counter is kept.
    """
    for f in _TOKEN_FIELDS:
        into[f] = max(into.get(f, 0) or 0, other.get(f, 0) or 0)
    if other.get("timestamp") and (not into.get("timestamp") or other["timestamp"] < into["timestamp"]):
        into["timestamp"] = other["timestamp"]
    into["tool_name"] = into.get("tool_name") or other.get("tool_name")
    into["model"] = into.get("model") or other.get("model")
    into["request_id"] = into.get("request_id") or other.get("request_id")


def dedupe_turns(turns):
    """Collapse records that belong to the same API response (same message id)."""
    out, by_id = [], {}
    for t in turns:
        mid = t.get("message_id")
        if not mid:
            out.append(t)
            continue
        if mid in by_id:
            _merge_turn(by_id[mid], t)
        else:
            by_id[mid] = dict(t)
            out.append(by_id[mid])
    return out


def parse_jsonl_file(filepath, start_line=0):
    """Parse a JSONL file and return (session_metas, turns).

    Lines before *start_line* are still read for session metadata but produce
    no turns (used for incremental scans).
    """
    turns = []
    session_meta = {}  # session_id -> dict

    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            for line_no, line in enumerate(f):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue

                rtype = record.get("type")
                if rtype not in ("assistant", "user"):
                    continue

                session_id = record.get("sessionId")
                if not session_id:
                    continue

                timestamp = record.get("timestamp", "")
                cwd = record.get("cwd", "")
                git_branch = record.get("gitBranch", "")

                # Update session metadata from any record
                if session_id not in session_meta:
                    session_meta[session_id] = {
                        "session_id": session_id,
                        "project_name": project_name_from_cwd(cwd),
                        "first_timestamp": timestamp,
                        "last_timestamp": timestamp,
                        "git_branch": git_branch,
                        "model": None,
                    }
                else:
                    meta = session_meta[session_id]
                    if timestamp and (not meta["first_timestamp"] or timestamp < meta["first_timestamp"]):
                        meta["first_timestamp"] = timestamp
                    if timestamp and (not meta["last_timestamp"] or timestamp > meta["last_timestamp"]):
                        meta["last_timestamp"] = timestamp
                    if git_branch and not meta["git_branch"]:
                        meta["git_branch"] = git_branch
                    if cwd and meta["project_name"] == "unknown":
                        meta["project_name"] = project_name_from_cwd(cwd)

                turn = turn_from_record(record)
                if turn is None:
                    continue
                if turn["model"]:
                    session_meta[session_id]["model"] = turn["model"]
                if line_no >= start_line:
                    turns.append(turn)

    except Exception as e:
        print(f"  Warning: error reading {filepath}: {e}")

    return list(session_meta.values()), dedupe_turns(turns)


def aggregate_sessions(session_metas, turns):
    """Aggregate turn data back into session-level stats."""
    from collections import defaultdict

    session_stats = defaultdict(lambda: {
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cache_read": 0,
        "total_cache_creation": 0,
        "turn_count": 0,
        "model": None,
    })

    for t in turns:
        s = session_stats[t["session_id"]]
        s["total_input_tokens"] += t["input_tokens"]
        s["total_output_tokens"] += t["output_tokens"]
        s["total_cache_read"] += t["cache_read_tokens"]
        s["total_cache_creation"] += t["cache_creation_tokens"]
        s["turn_count"] += 1
        if t["model"]:
            s["model"] = t["model"]

    # Merge into session_metas
    result = []
    for meta in session_metas:
        sid = meta["session_id"]
        stats = session_stats[sid]
        result.append({**meta, **stats})
    return result


def upsert_sessions(conn, sessions, user_id=None):
    uid = user_id or ACTIVE_USER
    for s in sessions:
        # Check if session exists
        existing = conn.execute(
            "SELECT total_input_tokens, total_output_tokens, total_cache_read, "
            "total_cache_creation, turn_count FROM sessions WHERE session_id = ?",
            (s["session_id"],)
        ).fetchone()

        if existing is None:
            conn.execute("""
                INSERT INTO sessions
                    (session_id, project_name, first_timestamp, last_timestamp,
                     git_branch, total_input_tokens, total_output_tokens,
                     total_cache_read, total_cache_creation, model, turn_count, user_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                s["session_id"], s["project_name"], s["first_timestamp"],
                s["last_timestamp"], s["git_branch"],
                s["total_input_tokens"], s["total_output_tokens"],
                s["total_cache_read"], s["total_cache_creation"],
                s["model"], s["turn_count"], uid
            ))
        else:
            # Update: add new tokens on top of existing (since we only insert new turns)
            conn.execute("""
                UPDATE sessions SET
                    first_timestamp = MIN(COALESCE(first_timestamp, ?), ?),
                    last_timestamp = MAX(COALESCE(last_timestamp, ?), ?),
                    total_input_tokens = total_input_tokens + ?,
                    total_output_tokens = total_output_tokens + ?,
                    total_cache_read = total_cache_read + ?,
                    total_cache_creation = total_cache_creation + ?,
                    turn_count = turn_count + ?,
                    model = COALESCE(?, model)
                WHERE session_id = ?
            """, (
                s["first_timestamp"], s["first_timestamp"],
                s["last_timestamp"], s["last_timestamp"],
                s["total_input_tokens"], s["total_output_tokens"],
                s["total_cache_read"], s["total_cache_creation"],
                s["turn_count"], s["model"],
                s["session_id"]
            ))


def insert_turns(conn, turns, user_id=None):
    """Insert turns; a record whose message id is already stored is merged, not added."""
    uid = user_id or ACTIVE_USER
    conn.executemany("""
        INSERT INTO turns
            (session_id, timestamp, model, input_tokens, output_tokens,
             cache_read_tokens, cache_creation_tokens, cache_creation_1h_tokens,
             tool_name, cwd, user_id, message_id, request_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(message_id) WHERE message_id IS NOT NULL DO UPDATE SET
            input_tokens          = MAX(input_tokens, excluded.input_tokens),
            output_tokens         = MAX(output_tokens, excluded.output_tokens),
            cache_read_tokens     = MAX(cache_read_tokens, excluded.cache_read_tokens),
            cache_creation_tokens = MAX(cache_creation_tokens, excluded.cache_creation_tokens),
            cache_creation_1h_tokens = MAX(COALESCE(cache_creation_1h_tokens, 0),
                                           excluded.cache_creation_1h_tokens),
            timestamp  = MIN(timestamp, excluded.timestamp),
            tool_name  = COALESCE(tool_name, excluded.tool_name),
            request_id = COALESCE(request_id, excluded.request_id)
    """, [
        (t["session_id"], t["timestamp"], t["model"],
         t["input_tokens"], t["output_tokens"],
         t["cache_read_tokens"], t["cache_creation_tokens"],
         t.get("cache_creation_1h_tokens", 0) or 0,
         t["tool_name"], t["cwd"], uid,
         t.get("message_id"), t.get("request_id"))
        for t in turns
    ])


def _turn_totals(conn, session_ids):
    """Current per-session token sums from the turns table."""
    totals = {}
    ids = list(session_ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"""
            SELECT session_id,
                   COALESCE(SUM(input_tokens), 0)          AS inp,
                   COALESCE(SUM(output_tokens), 0)         AS out,
                   COALESCE(SUM(cache_read_tokens), 0)     AS cr,
                   COALESCE(SUM(cache_creation_tokens), 0) AS cc,
                   COUNT(*)                                AS n
            FROM turns WHERE session_id IN ({ph}) GROUP BY session_id
        """, chunk):
            totals[r["session_id"]] = (r["inp"], r["out"], r["cr"], r["cc"], r["n"])
    return totals


def store_turns(conn, session_metas, turns, user_id=None):
    """Store parsed turns and bring session totals in line with what was stored.

    Session totals are adjusted by the change in the turns table rather than
    by the raw parsed numbers, so duplicate records never inflate them.  Turns
    already rolled up by retention stay counted in the session row.
    """
    ids = {m["session_id"] for m in session_metas} | {t["session_id"] for t in turns}
    before = _turn_totals(conn, ids)
    insert_turns(conn, turns, user_id=user_id)
    after = _turn_totals(conn, ids)

    last_model = {}
    for t in sorted(turns, key=lambda t: t.get("timestamp") or ""):
        if t.get("model"):
            last_model[t["session_id"]] = t["model"]

    zero = (0, 0, 0, 0, 0)
    sessions = []
    for meta in session_metas:
        sid = meta["session_id"]
        b, a = before.get(sid, zero), after.get(sid, zero)
        d = [a[i] - b[i] for i in range(5)]
        sessions.append({
            **meta,
            "total_input_tokens": d[0],
            "total_output_tokens": d[1],
            "total_cache_read": d[2],
            "total_cache_creation": d[3],
            "turn_count": d[4],
            "model": last_model.get(sid) or meta.get("model"),
        })
    upsert_sessions(conn, sessions, user_id=user_id)
    return sessions


_BACKFILL_VERSION = 6
_BACKFILL_NAME = "dedupe_legacy_turns_by_message_id"


def backfill_message_ids(conn, jsonl_files, verbose=False):
    """One-off repair for databases written before turns were de-duplicated.

    Older versions stored every JSONL line as its own turn, so one API response
    with thinking + text + tool_use blocks was counted three times.  For every
    transcript still on disk this matches the stored rows to their records
    (same session and timestamp), tags them with the message id, merges the
    duplicates and corrects the session totals.  Rows whose transcript has
    already been deleted cannot be matched and are left unchanged.
    """
    if conn.execute("SELECT 1 FROM applied_migrations WHERE version = ?",
                    (_BACKFILL_VERSION,)).fetchone():
        return {"merged": 0}
    legacy = conn.execute(
        "SELECT COUNT(*) AS c FROM turns WHERE message_id IS NULL"
    ).fetchone()["c"]

    merged = 0
    touched = set()
    if legacy:
        all_ids = [r["session_id"] for r in conn.execute(
            "SELECT DISTINCT session_id FROM turns WHERE message_id IS NULL")]
        before = _turn_totals(conn, all_ids)
        for filepath in jsonl_files:
            try:
                f = open(filepath, encoding="utf-8", errors="replace")
            except OSError:
                continue
            with f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    t = turn_from_record(record)
                    if not t or not t["message_id"]:
                        continue
                    row = conn.execute(
                        "SELECT id FROM turns WHERE session_id = ? AND timestamp = ? "
                        "AND message_id IS NULL ORDER BY id LIMIT 1",
                        (t["session_id"], t["timestamp"]),
                    ).fetchone()
                    if row is None:
                        continue
                    touched.add(t["session_id"])
                    keep = conn.execute("SELECT id FROM turns WHERE message_id = ?",
                                        (t["message_id"],)).fetchone()
                    if keep is None:
                        conn.execute(
                            "UPDATE turns SET message_id = ?, request_id = ?, "
                            "cache_creation_1h_tokens = ? WHERE id = ?",
                            (t["message_id"], t["request_id"],
                             t["cache_creation_1h_tokens"], row["id"]))
                    else:
                        d = conn.execute(
                            "SELECT input_tokens, output_tokens, cache_read_tokens, "
                            "cache_creation_tokens, timestamp, tool_name FROM turns WHERE id = ?",
                            (row["id"],)).fetchone()
                        conn.execute("""
                            UPDATE turns SET
                                input_tokens = MAX(input_tokens, ?),
                                output_tokens = MAX(output_tokens, ?),
                                cache_read_tokens = MAX(cache_read_tokens, ?),
                                cache_creation_tokens = MAX(cache_creation_tokens, ?),
                                timestamp = MIN(timestamp, ?),
                                tool_name = COALESCE(tool_name, ?)
                            WHERE id = ?
                        """, (d["input_tokens"], d["output_tokens"], d["cache_read_tokens"],
                              d["cache_creation_tokens"], d["timestamp"], d["tool_name"],
                              keep["id"]))
                        conn.execute("DELETE FROM turns WHERE id = ?", (row["id"],))
                        merged += 1

        # Lower each repaired session's totals by what its turns lost, so
        # anything already rolled up by retention stays counted.
        if touched:
            after = _turn_totals(conn, touched)
            zero = (0, 0, 0, 0, 0)
            for sid in touched:
                b, a = before.get(sid, zero), after.get(sid, zero)
                d = [a[i] - b[i] for i in range(5)]
                if any(d):
                    conn.execute("""
                        UPDATE sessions SET
                            total_input_tokens   = MAX(0, total_input_tokens + ?),
                            total_output_tokens  = MAX(0, total_output_tokens + ?),
                            total_cache_read     = MAX(0, total_cache_read + ?),
                            total_cache_creation = MAX(0, total_cache_creation + ?),
                            turn_count           = MAX(0, turn_count + ?)
                        WHERE session_id = ?
                    """, (*d, sid))
    conn.execute("INSERT OR IGNORE INTO applied_migrations (version, name) VALUES (?, ?)",
                 (_BACKFILL_VERSION, _BACKFILL_NAME))
    conn.commit()
    if verbose and merged:
        print(f"  Removed {merged} duplicate turn records left by older versions.")
    return {"merged": merged, "sessions": len(touched)}


def scan(projects_dir=PROJECTS_DIR, db_path=DB_PATH, verbose=True, user_id=None):
    if not _SCAN_LOCK.acquire(blocking=False):
        if verbose:
            print("  Scan already in progress, skipping.")
        return {"new": 0, "updated": 0, "skipped": 0, "turns": 0, "sessions": 0}
    try:
        return _scan(projects_dir, db_path, verbose, user_id)
    finally:
        _SCAN_LOCK.release()


def _scan(projects_dir=PROJECTS_DIR, db_path=DB_PATH, verbose=True, user_id=None):
    conn = get_db(db_path)
    init_db(conn)

    jsonl_files = glob.glob(str(projects_dir / "**" / "*.jsonl"), recursive=True)
    jsonl_files.sort()

    backfill_message_ids(conn, jsonl_files, verbose=verbose)

    new_files = 0
    updated_files = 0
    skipped_files = 0
    total_turns = 0
    total_sessions = set()

    for filepath in jsonl_files:
        try:
            mtime = os.path.getmtime(filepath)
        except OSError:
            continue

        row = conn.execute(
            "SELECT mtime, lines FROM processed_files WHERE path = ?",
            (filepath,)
        ).fetchone()

        if row and abs(row["mtime"] - mtime) < 0.01:
            skipped_files += 1
            continue

        is_new = row is None
        if verbose:
            status = "NEW" if is_new else "UPD"
            print(f"  [{status}] {os.path.relpath(filepath, projects_dir)}")

        start_line = 0
        if not is_new:
            start_line = row["lines"] or 0
            current_lines = sum(1 for _ in open(filepath, encoding="utf-8", errors="replace"))
            if current_lines < start_line:
                # File was rewritten or truncated: read it all again.  Records
                # already stored are merged by message id, not added twice.
                start_line = 0
            elif current_lines == start_line:
                conn.execute("UPDATE processed_files SET mtime = ? WHERE path = ?",
                             (mtime, filepath))
                conn.commit()
                skipped_files += 1
                continue

        session_metas, turns = parse_jsonl_file(filepath, start_line=start_line)

        if turns or session_metas:
            sessions = store_turns(conn, session_metas, turns, user_id=user_id)
            if is_new:
                new_files += 1
            else:
                updated_files += 1
            for s in sessions:
                total_sessions.add(s["session_id"])
            total_turns += len(turns)

        # Record file as processed.
        line_count = 0
        last_line = ""
        with open(filepath, encoding="utf-8", errors="replace") as _f:
            for _line in _f:
                line_count += 1
                last_line = _line
        if last_line.strip():
            try:
                json.loads(last_line.strip())
            except json.JSONDecodeError:
                line_count -= 1
        conn.execute("""
            INSERT OR REPLACE INTO processed_files (path, mtime, lines)
            VALUES (?, ?, ?)
        """, (filepath, mtime, line_count))
        conn.commit()

    if verbose:
        print(f"\nScan complete:")
        print(f"  New files:     {new_files}")
        print(f"  Updated files: {updated_files}")
        print(f"  Skipped files: {skipped_files}")
        print(f"  Turns added:   {total_turns}")
        print(f"  Sessions seen: {len(total_sessions)}")

        # Show cost pulse after scan
        try:
            from insights import generate_pulse, format_pulse_cli
            pulse = generate_pulse(db_path)
            pulse_str = format_pulse_cli(pulse)
            if pulse_str:
                print()
                print(pulse_str)
        except Exception:
            pass

    conn.close()

    # Evaluate threshold hooks after every scan (silently — never crash scanner)
    try:
        from hooks import check_and_fire
        from config import HOOKS_PATH
        check_and_fire(db_path, HOOKS_PATH)
    except Exception:
        pass

    # Run anomaly detection after each scan
    try:
        from anomaly import detect_anomalies
        detect_anomalies(db_path)
    except Exception:
        pass

    # Rebuild FTS index
    try:
        rebuild_fts(db_path)
    except Exception:
        pass

    # Fire plugin hooks
    try:
        from plugins import run_hook
        scan_result = {
            "new": new_files, "updated": updated_files,
            "skipped": skipped_files, "turns": total_turns,
            "sessions": len(total_sessions),
        }
        run_hook("after_scan", scan_result)
    except Exception:
        pass

    # Fire on_alert for any anomalies detected this scan
    try:
        from anomaly import get_recent_anomalies
        from plugins import run_hook as _run_alert_hook
        recent = get_recent_anomalies(db_path, days=0, limit=10)
        for anomaly_record in recent:
            if not anomaly_record.get("acknowledged"):
                _run_alert_hook("on_alert", anomaly_record)
    except Exception:
        pass

    # Automatic circuit breaker check (runs only when enabled in config)
    breaker_result = None
    try:
        from circuit_breaker import auto_check
        breaker_result = auto_check(db_path)
    except Exception:
        pass

    return {"new": new_files, "updated": updated_files, "skipped": skipped_files,
            "turns": total_turns, "sessions": len(total_sessions),
            "breaker": breaker_result}


if __name__ == "__main__":
    print(f"Scanning {PROJECTS_DIR} ...")
    scan()
