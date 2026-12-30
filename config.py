"""
config.py - Centralized configuration for claude-usage.

Override defaults with environment variables:
  CLAUDE_DIR           - base directory (default: ~/.claude)
  CLAUDE_USAGE_DB      - path to SQLite database
  CLAUDE_PROJECTS_DIR  - path to Claude Code projects directory
"""

import os
import re
from pathlib import Path

_default_claude_dir = Path.home() / ".claude"

CLAUDE_DIR   = Path(os.environ.get("CLAUDE_DIR",          str(_default_claude_dir)))
DB_PATH      = Path(os.environ.get("CLAUDE_USAGE_DB",     str(CLAUDE_DIR / "usage.db")))
PROJECTS_DIR = Path(os.environ.get("CLAUDE_PROJECTS_DIR", str(CLAUDE_DIR / "projects")))

# How often (seconds) the background scanner re-reads JSONL files while the
# dashboard is running.  Also drives the JS auto-refresh interval.
SCAN_INTERVAL_SECS = int(os.environ.get("CLAUDE_USAGE_SCAN_INTERVAL", "30"))

# Port the dashboard HTTP server listens on.
DASHBOARD_PORT = int(os.environ.get("CLAUDE_USAGE_PORT", "8080"))

# Path to the threshold-hooks JSON config (create to enable shell notifications).
HOOKS_PATH = Path(os.environ.get("CLAUDE_USAGE_HOOKS", str(CLAUDE_DIR / "usage_hooks.json")))

# Optional daily spending cap in USD used by `cu forecast` and the dashboard.
# 0 = disabled.  Override: export CLAUDE_USAGE_DAILY_LIMIT_USD=10.00
DAILY_LIMIT_USD = float(os.environ.get("CLAUDE_USAGE_DAILY_LIMIT_USD", "0"))

# ── Multi-User ────────────────────────────────────────────────────────────────
ACTIVE_USER = os.environ.get("CLAUDE_USAGE_USER", "default")
USERS_FILE  = Path(os.environ.get("CLAUDE_USAGE_USERS", str(CLAUDE_DIR / "usage_users.json")))

# ── Plugin System ─────────────────────────────────────────────────────────────
PLUGINS_DIR = Path(os.environ.get("CLAUDE_USAGE_PLUGINS", str(CLAUDE_DIR / "usage_plugins")))

# ── Archival ──────────────────────────────────────────────────────────────────
ARCHIVE_DIR = Path(os.environ.get("CLAUDE_USAGE_ARCHIVE", str(CLAUDE_DIR / "usage_archives")))

# ── Daemon ────────────────────────────────────────────────────────────────────
DAEMON_PID_FILE = Path(os.environ.get("CLAUDE_USAGE_PID", str(CLAUDE_DIR / "usage_daemon.pid")))
DAEMON_LOG_FILE = Path(os.environ.get("CLAUDE_USAGE_DAEMON_LOG", str(CLAUDE_DIR / "usage_daemon.log")))

# ── API Server ────────────────────────────────────────────────────────────────
API_PORT = int(os.environ.get("CLAUDE_USAGE_API_PORT", "8081"))

# ── Anomaly Detection ─────────────────────────────────────────────────────────
ANOMALY_WINDOW_DAYS  = int(os.environ.get("CLAUDE_USAGE_ANOMALY_WINDOW", "7"))
ANOMALY_SPIKE_FACTOR = float(os.environ.get("CLAUDE_USAGE_ANOMALY_FACTOR", "3.0"))

# ── RBAC ──────────────────────────────────────────────────────────────────────
RBAC_ENABLED = os.environ.get("CLAUDE_USAGE_RBAC", "0") == "1"

# Pricing in USD per million tokens - single source of truth for the CLI,
# dashboard, API server and MCP server.  Values are Anthropic's first-party
# API list prices from https://platform.claude.com/docs/en/about-claude/pricing
# (checked 2026-12-30).  Edit this table when Anthropic changes rates.
#
#   input          base input tokens
#   output         output tokens
#   cache_write    5-minute cache writes  (1.25x input)
#   cache_write_1h 1-hour cache writes    (2x input)
#   cache_read     cache hits/refreshes   (0.1x input on most models; 0.05x on
#                  Opus 5.5/5.6 and Sonnet 5.5/5.6; 0.025x on Fable 5.1/5.2)
#
# Not modelled: Batch API (-50%), US-only inference_geo (1.1x), fast mode,
# web search fees, and Claude Haiku 5.5's higher rate for prompts over 100K
# tokens.  Pro/Max/Team subscribers do not pay these per-token prices at all,
# so for them every cost figure is an "API-equivalent" estimate.
PRICING_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICING_CHECKED = "2026-12-30"


def _rate(inp: float, out: float, cache_read: float) -> dict[str, float]:
    return {
        "input": inp,
        "output": out,
        "cache_write": round(inp * 1.25, 6),
        "cache_write_1h": round(inp * 2, 6),
        "cache_read": cache_read,
    }


PRICING: dict[str, dict[str, float]] = {
    # Fable / Mythos
    "claude-fable-5-2":   _rate(8.00, 40.00, 0.20),
    "claude-mythos-5-2":  _rate(8.00, 40.00, 0.20),
    "claude-fable-5-1":   _rate(10.00, 50.00, 0.25),
    "claude-mythos-5-1":  _rate(10.00, 50.00, 0.25),
    "claude-fable-5":     _rate(10.00, 50.00, 1.00),
    "claude-mythos-5":    _rate(10.00, 50.00, 1.00),
    # Opus
    "claude-opus-5-6":    _rate(4.00, 20.00, 0.20),
    "claude-opus-5-5":    _rate(4.00, 20.00, 0.20),
    "claude-opus-5":      _rate(5.00, 25.00, 0.50),
    "claude-opus-4-8":    _rate(5.00, 25.00, 0.50),
    "claude-opus-4-7":    _rate(5.00, 25.00, 0.50),
    "claude-opus-4-6":    _rate(5.00, 25.00, 0.50),
    "claude-opus-4-5":    _rate(5.00, 25.00, 0.50),
    "claude-opus-4-1":    _rate(15.00, 75.00, 1.50),
    "claude-opus-4":      _rate(15.00, 75.00, 1.50),
    "claude-3-opus":      _rate(15.00, 75.00, 1.50),
    # Sonnet
    "claude-sonnet-5-6":  _rate(2.00, 10.00, 0.10),
    "claude-sonnet-5-5":  _rate(2.00, 10.00, 0.10),
    "claude-sonnet-5":    _rate(2.00, 10.00, 0.20),
    "claude-sonnet-4-6":  _rate(3.00, 15.00, 0.30),
    "claude-sonnet-4-5":  _rate(3.00, 15.00, 0.30),
    "claude-sonnet-4":    _rate(3.00, 15.00, 0.30),
    "claude-3-7-sonnet":  _rate(3.00, 15.00, 0.30),
    "claude-3-5-sonnet":  _rate(3.00, 15.00, 0.30),
    # Haiku
    "claude-haiku-5-5":   _rate(0.10, 0.50, 0.01),   # prompts up to 100K tokens
    "claude-haiku-4-5":   _rate(1.00, 5.00, 0.10),
    "claude-3-5-haiku":   _rate(0.80, 4.00, 0.08),
    "claude-3-haiku":     _rate(0.25, 1.25, 0.03),
    # Fallback for model names that match nothing above (current Sonnet).
    "default":            _rate(2.00, 10.00, 0.10),
}

# When a model id is not in the table, price it like the newest model of the
# same family.  Order matters: "mythos" before "opus" etc. is irrelevant, but
# the first keyword found in the name wins.
FAMILY_FALLBACK: list[tuple[str, str]] = [
    ("fable",  "claude-fable-5-2"),
    ("mythos", "claude-mythos-5-2"),
    ("opus",   "claude-opus-5-6"),
    ("sonnet", "claude-sonnet-5-6"),
    ("haiku",  "claude-haiku-5-5"),
]

_PREFIX_RE = re.compile(r"^(?:[a-z]{2,6}\.)?anthropic[./]")
_SUFFIX_RE = re.compile(r"(?:\[[^\]]*\]|-v\d+(?::\d+)?|@\d{8}|-\d{8}|-latest)$")


def normalize_model_id(model: str | None) -> str:
    """Reduce a model id to the form used as a PRICING key.

    Handles date snapshots (claude-sonnet-4-5-20250929, claude-opus-4-5@20251101),
    context tags (claude-opus-4-6[1m]), cloud prefixes (us.anthropic.,
    anthropic.) and Bedrock version tags (-v1:0).
    """
    m = (model or "").strip().lower()
    m = _PREFIX_RE.sub("", m)
    prev = None
    while prev != m:
        prev = m
        m = _SUFFIX_RE.sub("", m)
    return m


def _lookup(table: dict, model: str | None) -> tuple[dict | None, bool]:
    """Find the pricing row for *model* in *table*.

    Returns (row, known) where known is False when only the 'default' row matched.
    """
    raw = model or ""
    if raw in table:
        return table[raw], raw != "default"
    m = normalize_model_id(raw)
    if m in table:
        return table[m], m != "default"
    # Longest key that is a whole-segment prefix ("claude-opus-4" must not
    # swallow "claude-opus-4-9", which would be a different, unknown model).
    best = None
    for key in table:
        if key == "default" or not m.startswith(key + "-"):
            continue
        next_segment = m[len(key) + 1:].split("-", 1)[0]
        if next_segment.isdigit():
            continue          # a different version number, not a variant
        if best is None or len(key) > len(best):
            best = key
    if best:
        return table[best], True
    for word, key in FAMILY_FALLBACK:
        if word in m and key in table:
            return table[key], True
    return table.get("default"), False


def get_pricing_for_model(model: str | None) -> dict[str, float]:
    """Return the best pricing row for a model name."""
    row, _ = _lookup(PRICING, model)
    return row or {}


def is_priced_model(model: str | None) -> bool:
    """True when *model* maps to a real Claude price row (not just 'default')."""
    _, known = _lookup(PRICING, model)
    return known


def _cost_from_row(p: dict, inp, out, cache_read, cache_creation, cache_creation_1h=0) -> float:
    cc_1h = min(cache_creation_1h or 0, cache_creation or 0)
    cc_5m = (cache_creation or 0) - cc_1h
    write_1h = p.get("cache_write_1h", p.get("input", 0) * 2)
    return (
        (inp or 0) * p.get("input", 0) / 1_000_000 +
        (out or 0) * p.get("output", 0) / 1_000_000 +
        (cache_read or 0) * p.get("cache_read", 0) / 1_000_000 +
        cc_5m * p.get("cache_write", 0) / 1_000_000 +
        cc_1h * write_1h / 1_000_000
    )


def calc_cost(model: str | None, inp: int, out: int, cache_read: int, cache_creation: int,
              cache_creation_1h: int = 0) -> float:
    """Estimate USD cost from token counters using configured pricing.

    *cache_creation* is the total of all cache-write tokens; *cache_creation_1h*
    is the part of it written with the 1-hour TTL (billed at 2x input instead
    of 1.25x).
    """
    return _cost_from_row(get_pricing_for_model(model), inp, out, cache_read,
                          cache_creation, cache_creation_1h)


# ── Migrations / sync / layout / plugins state ────────────────────────────────
MIGRATIONS_DIR = Path(
    os.environ.get("CLAUDE_USAGE_MIGRATIONS_DIR", str(CLAUDE_DIR / "usage_migrations"))
)
SYNC_DIR = Path(os.environ.get("CLAUDE_USAGE_SYNC_DIR", str(CLAUDE_DIR / "usage_sync")))
LAYOUT_CONFIG = Path(
    os.environ.get("CLAUDE_USAGE_LAYOUT", str(CLAUDE_DIR / "usage_layout.json"))
)
PLUGINS_CONFIG = Path(
    os.environ.get("CLAUDE_USAGE_PLUGINS_CONFIG", str(CLAUDE_DIR / "usage_plugins.json"))
)

# ── Webhooks / circuit breaker / retention / auth / search / SSE / tags ──────
WEBHOOKS_ENABLED = os.environ.get("CLAUDE_USAGE_WEBHOOKS", "0") == "1"
CIRCUIT_BREAKER_ENABLED = os.environ.get("CLAUDE_USAGE_CIRCUIT_BREAKER", "0") == "1"
CIRCUIT_BREAKER_ACTION = os.environ.get("CLAUDE_USAGE_CIRCUIT_BREAKER_ACTION", "warn")
RETENTION_DAYS = int(os.environ.get("CLAUDE_USAGE_RETENTION_DAYS", "90"))
AUTH_SECRET_FILE = Path(
    os.environ.get("CLAUDE_USAGE_AUTH_SECRET", str(CLAUDE_DIR / "usage_auth_secret"))
)
FTS_ENABLED = os.environ.get("CLAUDE_USAGE_FTS", "1") == "1"
SSE_ENABLED = os.environ.get("CLAUDE_USAGE_SSE", "1") == "1"
TAGS_FILE = Path(os.environ.get("CLAUDE_USAGE_TAGS", str(CLAUDE_DIR / "usage_tags.json")))


def calc_cost_with_pricing(
    pricing_override: dict, model: str, inp: int, out: int, cache_read: int, cache_creation: int,
    cache_creation_1h: int = 0,
) -> float:
    """Calculate cost with custom pricing (for what-if simulator)."""
    p, _ = _lookup(pricing_override, model)
    return _cost_from_row(p or {}, inp, out, cache_read, cache_creation, cache_creation_1h)


# ── Time zones ────────────────────────────────────────────────────────────────
# Claude Code writes timestamps in UTC ("2026-06-01T18:30:00.000Z").  Every
# "today", daily bucket and displayed time uses the local time zone of the
# machine running this tool (SQLite: date(timestamp, 'localtime')).

def to_local(ts: str | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Format a stored UTC timestamp in local time ("" when missing/invalid)."""
    from datetime import datetime, timezone
    if not ts:
        return ""
    try:
        s = ts.strip().replace("Z", "+00:00").replace(" ", "T", 1)
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.fromisoformat(s[:19])
        except ValueError:
            return ts[:len(fmt) + 2]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime(fmt)


# ── Cost helpers for SQL result rows ──────────────────────────────────────────

def _row_get(r, key, default=0):
    try:
        v = r[key]
    except (KeyError, IndexError):
        return default
    return default if v is None else v


def row_cost(r) -> float:
    """Cost of a result row with model, inp, out, cr, cc and optional cc1h columns."""
    return calc_cost(_row_get(r, "model", None), _row_get(r, "inp"), _row_get(r, "out"),
                     _row_get(r, "cr"), _row_get(r, "cc"), _row_get(r, "cc1h"))


def sum_cost(rows) -> float:
    """Total cost of rows that are already split by model."""
    return sum(row_cost(r) for r in rows)
