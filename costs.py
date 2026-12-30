"""
costs.py - Model-aware cost totals for sessions, projects and branches.

A session can use several models (for example Opus for the main thread and
Haiku for sub-agents), but the sessions table only remembers the last model
seen.  Pricing a whole session at that one model over- or under-states its
cost, so these helpers price every turn at its own model and only fall back
to the session's model for tokens whose turns are no longer stored (rolled up
or archived).
"""

from config import calc_cost


def session_cost_map(conn) -> dict:
    """Return {session_id: estimated cost in USD} for every session."""
    per_model = conn.execute("""
        SELECT session_id, model,
               SUM(input_tokens) AS inp, SUM(output_tokens) AS out,
               SUM(cache_read_tokens) AS cr, SUM(cache_creation_tokens) AS cc,
               SUM(COALESCE(cache_creation_1h_tokens, 0)) AS cc1h
        FROM turns GROUP BY session_id, model
    """).fetchall()

    cost: dict = {}
    seen: dict = {}
    for r in per_model:
        sid = r[0]
        cost[sid] = cost.get(sid, 0.0) + calc_cost(r[1], r[2] or 0, r[3] or 0,
                                                   r[4] or 0, r[5] or 0, r[6] or 0)
        s = seen.setdefault(sid, [0, 0, 0, 0])
        s[0] += r[2] or 0; s[1] += r[3] or 0; s[2] += r[4] or 0; s[3] += r[5] or 0

    cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
    rolled = "COALESCE(rolled_up_cost_usd, 0)" if "rolled_up_cost_usd" in cols else "0"
    for r in conn.execute(f"""
        SELECT session_id, model, total_input_tokens, total_output_tokens,
               total_cache_read, total_cache_creation, {rolled} FROM sessions
    """):
        sid = r[0]
        if r[6]:
            # Turns removed by retention were priced at their own models then.
            cost[sid] = cost.get(sid, 0.0) + r[6]
            continue
        s = seen.get(sid, [0, 0, 0, 0])
        rest = [max(0, (r[2] or 0) - s[0]), max(0, (r[3] or 0) - s[1]),
                max(0, (r[4] or 0) - s[2]), max(0, (r[5] or 0) - s[3])]
        cost[sid] = cost.get(sid, 0.0) + (calc_cost(r[1], *rest) if any(rest) else 0.0)
    return cost


def group_sessions(conn, key_expr: str, where: str = "", params=(), cost_map=None,
                   label: str = "key") -> list:
    """Aggregate sessions by *key_expr* (an SQL expression) with model-aware cost.

    Returns dicts with: key, inp, out, cr, cc, turns, sessions, cost, projects,
    ordered by input + output tokens, largest first.
    """
    cost_map = session_cost_map(conn) if cost_map is None else cost_map
    rows = conn.execute(f"""
        SELECT session_id, {key_expr} AS k, project_name,
               total_input_tokens, total_output_tokens, total_cache_read,
               total_cache_creation, turn_count
        FROM sessions {where}
    """, params).fetchall()
    groups: dict = {}
    for r in rows:
        g = groups.setdefault(r[1], {"key": r[1], label: r[1], "inp": 0, "out": 0, "cr": 0, "cc": 0,
                                     "turns": 0, "sessions": 0, "cost": 0.0, "_p": set()})
        g["inp"] += r[3] or 0; g["out"] += r[4] or 0
        g["cr"] += r[5] or 0;  g["cc"] += r[6] or 0
        g["turns"] += r[7] or 0; g["sessions"] += 1
        g["cost"] += cost_map.get(r[0], 0.0)
        if r[2]:
            g["_p"].add(r[2])
    out = list(groups.values())
    for g in out:
        g["projects"] = ",".join(sorted(g.pop("_p")))
    out.sort(key=lambda g: g["inp"] + g["out"], reverse=True)
    return out
