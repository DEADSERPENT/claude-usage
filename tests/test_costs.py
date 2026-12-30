"""Costs must be computed per model before they are summed."""
import pytest

from config import calc_cost
from costs import session_cost_map, group_sessions
from scanner import get_db, init_db


@pytest.fixture
def conn(tmp_path):
    c = get_db(tmp_path / "u.db")
    init_db(c)
    # One session that used Opus for the main work and Haiku for a sub-agent;
    # the session row only remembers the last model (Haiku).
    c.execute("INSERT INTO sessions (session_id, project_name, git_branch, model, "
              "total_input_tokens, total_output_tokens, total_cache_read, total_cache_creation, turn_count) "
              "VALUES ('mix', 'p/a', 'main', 'claude-haiku-4-5', 2000, 2000, 0, 0, 2)")
    c.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens, output_tokens) "
              "VALUES ('mix', '2026-06-01T10:00:00Z', 'claude-opus-4-6', 1000, 1000)")
    c.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens, output_tokens) "
              "VALUES ('mix', '2026-06-01T10:01:00Z', 'claude-haiku-4-5', 1000, 1000)")
    # A session whose turns were rolled up: only the session row is left.
    c.execute("INSERT INTO sessions (session_id, project_name, git_branch, model, "
              "total_input_tokens, total_output_tokens, total_cache_read, total_cache_creation, turn_count) "
              "VALUES ('old', 'p/b', '', 'claude-sonnet-4-6', 1000, 0, 0, 0, 1)")
    c.commit()
    yield c
    c.close()


def test_mixed_session_priced_per_turn(conn):
    costs = session_cost_map(conn)
    expected = (calc_cost("claude-opus-4-6", 1000, 1000, 0, 0)
                + calc_cost("claude-haiku-4-5", 1000, 1000, 0, 0))
    assert costs["mix"] == pytest.approx(expected)
    # Pricing everything at the session's last model would be far lower.
    assert costs["mix"] > calc_cost("claude-haiku-4-5", 2000, 2000, 0, 0)


def test_rolled_up_tokens_use_session_model(conn):
    assert session_cost_map(conn)["old"] == pytest.approx(calc_cost("claude-sonnet-4-6", 1000, 0, 0, 0))


def test_group_sessions_totals_match(conn):
    groups = group_sessions(conn, "COALESCE(NULLIF(git_branch, ''), '(none)')", label="branch")
    by = {g["branch"]: g for g in groups}
    assert set(by) == {"main", "(none)"}
    assert sum(g["cost"] for g in groups) == pytest.approx(sum(session_cost_map(conn).values()))
    assert by["main"]["sessions"] == 1 and by["main"]["turns"] == 2


def test_rollup_keeps_session_cost(tmp_path):
    from scanner import rollup_old_data
    db = tmp_path / "r.db"
    c = get_db(db)
    init_db(c)
    c.execute("INSERT INTO sessions (session_id, model, total_input_tokens, total_output_tokens, "
              "total_cache_read, total_cache_creation, turn_count) VALUES ('s', 'claude-haiku-4-5', 2000, 2000, 0, 0, 2)")
    c.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens, output_tokens) "
              "VALUES ('s', '2020-01-01T10:00:00Z', 'claude-opus-4-6', 1000, 1000)")
    c.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens, output_tokens) "
              "VALUES ('s', '2020-01-01T10:01:00Z', 'claude-haiku-4-5', 1000, 1000)")
    c.commit()
    before = session_cost_map(c)["s"]
    c.close()
    res = rollup_old_data(db, retention_days=30)
    assert res["deleted_turns"] == 2
    c = get_db(db)
    assert session_cost_map(c)["s"] == pytest.approx(before)
    c.close()


def test_archive_month_round_trip(tmp_path):
    from archiver import archive_month, restore_archive
    db = tmp_path / "a.db"
    c = get_db(db)
    init_db(c)
    c.execute("INSERT INTO sessions (session_id, model, total_input_tokens, total_output_tokens, turn_count) "
              "VALUES ('s', 'claude-opus-4-6', 10, 20, 1)")
    c.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens, output_tokens, message_id) "
              "VALUES ('s', '2026-01-05T10:00:00Z', 'claude-opus-4-6', 10, 20, 'msg_a')")
    c.commit()
    c.close()
    out = tmp_path / "arch"
    out.mkdir()
    assert archive_month("2026-01", db, out)["status"] == "archived"
    assert restore_archive("2026-01", db, out)["status"] == "restored"
    c = get_db(db)
    assert c.execute("SELECT COUNT(*), MAX(message_id) FROM turns").fetchone()[:] == (1, "msg_a")
    c.close()
