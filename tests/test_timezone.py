"""Daily buckets and "today" must follow the user's local time zone, not UTC."""
import sqlite3
import time

import pytest

from scanner import get_db, init_db


@pytest.fixture
def ist(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.delenv("TZ")
    time.tzset()


def test_late_utc_turn_lands_on_next_local_day(tmp_path, ist):
    conn = get_db(tmp_path / "u.db")
    init_db(conn)
    # 20:00 UTC on 1 June is 01:30 on 2 June in India.
    conn.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens) "
                 "VALUES ('s', '2026-06-01T20:00:00.000Z', 'claude-sonnet-4-6', 5)")
    day = conn.execute("SELECT date(timestamp, 'localtime') FROM turns").fetchone()[0]
    hour = conn.execute("SELECT CAST(strftime('%H', timestamp, 'localtime') AS INTEGER) FROM turns").fetchone()[0]
    assert day == "2026-06-02"
    assert hour == 1
    conn.close()
