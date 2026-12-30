"""Claude Code writes one JSONL line per content block and repeats the usage
object on each line; resumed sessions also copy earlier lines into a new file.
These tests check that each API response is counted once."""
import json
import sqlite3

from scanner import scan, get_db, init_db, insert_turns, backfill_message_ids


def _record(msg_id, block, session="s1", ts="2026-06-01T10:00:00.000Z",
            model="claude-sonnet-4-6", inp=10, out=200, cr=5000, cc=1000, cc1h=0, req="req_1"):
    return {
        "type": "assistant", "sessionId": session, "timestamp": ts, "requestId": req,
        "cwd": "/home/u/proj", "gitBranch": "main",
        "message": {
            "id": msg_id, "model": model, "role": "assistant",
            "content": [block],
            "usage": {
                "input_tokens": inp, "output_tokens": out,
                "cache_read_input_tokens": cr, "cache_creation_input_tokens": cc,
                "cache_creation": {"ephemeral_5m_input_tokens": cc - cc1h,
                                   "ephemeral_1h_input_tokens": cc1h},
            },
        },
    }


def _response(msg_id, ts, session="s1", **kw):
    """One API response written the way Claude Code writes it: three lines."""
    return [
        _record(msg_id, {"type": "thinking", "thinking": ""}, session=session, ts=ts, **kw),
        _record(msg_id, {"type": "text", "text": "hi"}, session=session, ts=ts[:-4] + "100Z", **kw),
        _record(msg_id, {"type": "tool_use", "name": "Read", "input": {}}, session=session,
                ts=ts[:-4] + "200Z", **kw),
    ]


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def _totals(db):
    conn = sqlite3.connect(db)
    t = conn.execute("SELECT COUNT(*), SUM(input_tokens), SUM(output_tokens), "
                     "SUM(cache_read_tokens), SUM(cache_creation_tokens) FROM turns").fetchone()
    s = conn.execute("SELECT SUM(turn_count), SUM(total_input_tokens), SUM(total_output_tokens), "
                     "SUM(total_cache_read), SUM(total_cache_creation) FROM sessions").fetchone()
    conn.close()
    return t, s


def test_content_blocks_counted_once(tmp_path):
    proj = tmp_path / "projects"
    _write(proj / "p" / "s1.jsonl", _response("msg_1", "2026-06-01T10:00:00.000Z")
           + _response("msg_2", "2026-06-01T10:01:00.000Z"))
    db = tmp_path / "u.db"
    scan(projects_dir=proj, db_path=db, verbose=False)
    t, s = _totals(db)
    assert t == (2, 20, 400, 10000, 2000)
    assert s == t
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM turns WHERE tool_name = 'Read'").fetchone()[0] == 2
    conn.close()


def test_resumed_session_copy_not_double_counted(tmp_path):
    proj = tmp_path / "projects"
    first = _response("msg_1", "2026-06-01T10:00:00.000Z")
    _write(proj / "p" / "s1.jsonl", first)
    # A resumed session file repeats msg_1 and adds msg_2.
    _write(proj / "p" / "s2.jsonl", first + _response("msg_2", "2026-06-01T11:00:00.000Z"))
    db = tmp_path / "u.db"
    scan(projects_dir=proj, db_path=db, verbose=False)
    t, s = _totals(db)
    assert t[0] == 2 and t[2] == 400
    assert s[0] == 2 and s[2] == 400


def test_incremental_append_merges(tmp_path):
    proj = tmp_path / "projects"
    f = proj / "p" / "s1.jsonl"
    _write(f, _response("msg_1", "2026-06-01T10:00:00.000Z")[:1])
    db = tmp_path / "u.db"
    scan(projects_dir=proj, db_path=db, verbose=False)
    # The rest of the same response arrives later, with the final output count.
    import os, time
    _write(f, [_record("msg_1", {"type": "tool_use", "name": "Bash"},
                       ts="2026-06-01T10:00:00.300Z", out=350)])
    os.utime(f, (time.time() + 5, time.time() + 5))
    scan(projects_dir=proj, db_path=db, verbose=False)
    t, s = _totals(db)
    assert t == (1, 10, 350, 5000, 1000)
    assert s == t


def test_one_hour_cache_tokens_stored(tmp_path):
    proj = tmp_path / "projects"
    _write(proj / "p" / "s1.jsonl", _response("msg_1", "2026-06-01T10:00:00.000Z", cc=1000, cc1h=600))
    db = tmp_path / "u.db"
    scan(projects_dir=proj, db_path=db, verbose=False)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT cache_creation_1h_tokens FROM turns").fetchone()[0] == 600
    conn.close()


def test_backfill_repairs_legacy_database(tmp_path):
    proj = tmp_path / "projects"
    records = _response("msg_1", "2026-06-01T10:00:00.000Z") + _response("msg_2", "2026-06-01T10:01:00.000Z")
    _write(proj / "p" / "s1.jsonl", records)
    db = tmp_path / "u.db"
    conn = get_db(db)
    init_db(conn)
    # Simulate what older versions stored: one row per line, no message id,
    # and the inflated session totals.
    conn.execute("DELETE FROM applied_migrations WHERE version = 6")
    for r in records:
        u = r["message"]["usage"]
        conn.execute("INSERT INTO turns (session_id, timestamp, model, input_tokens, output_tokens, "
                     "cache_read_tokens, cache_creation_tokens, tool_name) VALUES (?,?,?,?,?,?,?,?)",
                     ("s1", r["timestamp"], "claude-sonnet-4-6", u["input_tokens"], u["output_tokens"],
                      u["cache_read_input_tokens"], u["cache_creation_input_tokens"],
                      "Read" if r["message"]["content"][0]["type"] == "tool_use" else None))
    # 50 extra tokens that were already rolled up (no turn rows) must survive.
    conn.execute("INSERT INTO sessions (session_id, total_input_tokens, total_output_tokens, "
                 "total_cache_read, total_cache_creation, turn_count) VALUES ('s1', 110, 1200, 30000, 6000, 7)")
    conn.commit()
    res = backfill_message_ids(conn, [str(proj / "p" / "s1.jsonl")])
    conn.close()
    assert res["merged"] == 4
    t, s = _totals(db)
    assert t == (2, 20, 400, 10000, 2000)
    assert s == (3, 70, 400, 10000, 2000)


def test_records_without_message_id_still_counted(tmp_path):
    conn = get_db(tmp_path / "u.db")
    init_db(conn)
    row = dict(session_id="s", timestamp="2026-06-01T10:00:00Z", model="m", input_tokens=1,
               output_tokens=1, cache_read_tokens=0, cache_creation_tokens=0, tool_name=None, cwd="")
    insert_turns(conn, [row, dict(row)])
    assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 2
    conn.close()
