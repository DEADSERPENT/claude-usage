# Claude Usage Dashboard

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)
[![claude-code](https://img.shields.io/badge/claude--code-black?style=flat-square)](https://claude.ai/code)

Track your Claude Code usage locally: tokens, models, sessions and an estimate of what that usage costs.

---

## What it does

- Reads the transcripts Claude Code writes to `~/.claude/projects/**/*.jsonl` and stores the usage in a local SQLite database (`~/.claude/usage.db`)
- Counts each API response once. Claude Code writes a separate line for every content block of a reply and repeats the usage on each one, and resumed sessions copy earlier lines, so the scanner merges them by message id
- Estimates cost at Anthropic's published API prices, model by model, including 5-minute and 1-hour cache writes
- Shows days and hours in your computer's local time zone (Claude Code itself logs in UTC)
- CLI, web dashboard, REST API, terminal UI and an MCP server, all reading the same database
- Optional daily budget with warnings at 50%, 80% and 100%, and an optional circuit breaker
- No third-party Python packages needed

Your usage data stays on your machine. The dashboard loads its chart library from a CDN, and webhooks or sync only run if you set them up.

---

## About the cost figures

Costs are estimates at Anthropic's standard API list prices from the [pricing page](https://platform.claude.com/docs/en/about-claude/pricing). The table lives in `config.py` (`PRICING`) and was last checked on 2026-12-30.

- If you use Claude Code on a Pro, Max or Team plan you are not billed per token. The figures show what the same usage would cost on the API.
- Not included: Batch API discounts, fast mode, US-only inference (1.1x), web search fees, and Claude Haiku 5.5's higher rate for prompts over 100K tokens.
- A model id the table doesn't know is priced like the newest model of its family (Opus, Sonnet, Haiku, Fable). Anything else falls back to the current Sonnet price in the CLI and shows as n/a in the dashboard.

---

## 📸 Preview

![Dashboard](docs/screenshot.png)

---

## ⚡ Quick start

Requires Python 3.10 or newer.

```bash
git clone https://github.com/DEADSERPENT/claude-usage
cd claude-usage

# Read Claude Code's transcripts into the database
python cli.py scan

# Open the dashboard (rescans every 30 seconds while it runs)
python cli.py dashboard
```

---

## 🛠️ Main commands

```bash
python cli.py scan        # Read new transcript lines into the database
python cli.py today       # Today's usage and cost by model
python cli.py stats       # All-time totals and cost by model
python cli.py forecast    # Burn rate and end-of-day projection
python cli.py live        # Live terminal view (Ctrl+C to stop)
python cli.py dashboard   # Web dashboard on http://localhost:8080
python cli.py api         # REST API on http://localhost:8081
python cli.py             # Full list of commands
```

---

## ⚙️ Settings

All settings are environment variables:

| Variable | Default | What it does |
| --- | --- | --- |
| `CLAUDE_DIR` | `~/.claude` | Base folder |
| `CLAUDE_PROJECTS_DIR` | `~/.claude/projects` | Where Claude Code's transcripts are |
| `CLAUDE_USAGE_DB` | `~/.claude/usage.db` | Database file |
| `CLAUDE_USAGE_PORT` | `8080` | Dashboard port |
| `CLAUDE_USAGE_API_PORT` | `8081` | REST API port |
| `CLAUDE_USAGE_DAILY_LIMIT_USD` | `0` (off) | Daily budget for warnings and the circuit breaker |
| `CLAUDE_USAGE_CIRCUIT_BREAKER` | `0` | Set to `1` to check the budget after every scan |
| `CLAUDE_USAGE_CIRCUIT_BREAKER_ACTION` | `warn` | `warn`, `kill` (stop Claude Code) or `block` |

---

## Upgrading from an older version

The first scan after upgrading repairs a database written by older versions, which counted the same reply several times. It can only repair sessions whose transcripts are still on disk (Claude Code deletes old transcripts after about 30 days by default), so totals for older sessions may stay too high. To start clean, delete `~/.claude/usage.db` and run `python cli.py scan` again; that also drops history for transcripts that are no longer on disk.

---

## 🤝 Contributing

PRs, issues and ideas are welcome. Run the tests with `python -m pytest`.

---

## 📄 License

MIT License
