# claudelytics

Visual analytics for your Claude Code usage — "GitHub Wrapped" for your terminal.

Parses `~/.claude/projects/` session data and renders a full dashboard: activity heatmap, cost trends, tool usage stats, hour-of-day patterns, model mix, streaks, and session insights.

Companion to [claudecost](https://github.com/braisrevalderia/claudecost) (cost forensics) and [claudesearch](https://github.com/braisrevalderia/claudesearch) (conversation search).

## Install

```bash
cd claudelytics
python3 -m venv .venv
source .venv/bin/activate
pip install rich
```

## Usage

```bash
# Full dashboard (all time)
python3 claudelytics.py

# Last 7 days
python3 claudelytics.py --days 7

# Last 30 days with wider heatmap
python3 claudelytics.py --days 30 --weeks 30

# Full year heatmap
python3 claudelytics.py --weeks 52
```

## What you get

- **Activity Heatmap** — GitHub-contributions-style grid showing daily cost intensity
- **Insights Panel** — Total cost, tokens, sessions, streaks, cache hit rate, peak hours
- **Cost Trend** — Sparkline + weekly breakdown for recent spending
- **Tool Usage** — Bar chart of your most-used tools (Read, Bash, Edit, etc.)
- **Hour of Day** — When you use Claude most (morning, afternoon, evening, night)
- **Model Mix** — Distribution across Opus, Sonnet, Haiku with cost per model

## Requirements

- Python 3.10+
- [rich](https://github.com/Textualize/rich)
- Claude Code session data in `~/.claude/projects/`
