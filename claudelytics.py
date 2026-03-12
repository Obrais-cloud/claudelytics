#!/usr/bin/env python3
"""claudelytics — Visual analytics for your Claude Code usage.

GitHub-contributions heatmap, cost trends, tool usage stats,
session patterns, and productivity insights. All in your terminal.
"""

import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich.columns import Columns
    from rich.layout import Layout
    from rich import box
except ImportError:
    print("Error: 'rich' package required. Install with: pip install rich")
    sys.exit(1)

console = Console()

# ── Pricing (same as claudecost, March 2026) ──────────────────────────────

PRICING = {
    "claude-opus-4": (15.00, 75.00, 18.75, 1.50),
    "claude-sonnet-4": (3.00, 15.00, 3.75, 0.30),
    "claude-haiku-4": (0.80, 4.00, 1.00, 0.08),
    "claude-3-5-sonnet": (3.00, 15.00, 3.75, 0.30),
    "claude-3-5-haiku": (0.80, 4.00, 1.00, 0.08),
    "claude-3-opus": (15.00, 75.00, 18.75, 1.50),
    "claude-3-sonnet": (3.00, 15.00, 3.75, 0.30),
    "claude-3-haiku": (0.25, 1.25, 0.30, 0.03),
}


def get_model_pricing(model: str):
    for prefix, pricing in PRICING.items():
        if model.startswith(prefix):
            return pricing
    return None


def calc_cost(usage: dict, model: str) -> float:
    pricing = get_model_pricing(model)
    if not pricing:
        return 0.0
    ip, op, cwp, crp = pricing
    return (
        (usage.get("input_tokens", 0) / 1e6) * ip
        + (usage.get("output_tokens", 0) / 1e6) * op
        + (usage.get("cache_creation_input_tokens", 0) / 1e6) * cwp
        + (usage.get("cache_read_input_tokens", 0) / 1e6) * crp
    )


# ── Data Parsing ──────────────────────────────────────────────────────────

def parse_all_sessions(claude_dir: Path):
    """Parse all session data into structured records."""
    projects_dir = claude_dir / "projects"
    if not projects_dir.exists():
        console.print("[red]No ~/.claude/projects/ found[/red]")
        sys.exit(1)

    records = []
    for jsonl_file in projects_dir.rglob("*.jsonl"):
        project = jsonl_file.relative_to(projects_dir).parts[0]
        is_agent = "subagent" in str(jsonl_file) or jsonl_file.name.startswith("agent-")
        try:
            with open(jsonl_file) as f:
                for line in f:
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    entry_type = data.get("type", "")
                    timestamp = data.get("timestamp", "")
                    session_id = data.get("sessionId", jsonl_file.stem)
                    msg = data.get("message", {})

                    if entry_type == "assistant":
                        model = msg.get("model", "")
                        if not model or model == "<synthetic>":
                            continue
                        usage = msg.get("usage", {})
                        content = msg.get("content", [])

                        # Extract tool usage
                        tools_used = []
                        for block in content if isinstance(content, list) else []:
                            if isinstance(block, dict) and block.get("type") == "tool_use":
                                tools_used.append(block.get("name", "unknown"))

                        records.append({
                            "type": "assistant",
                            "model": model,
                            "usage": usage,
                            "timestamp": timestamp,
                            "session_id": session_id,
                            "project": project,
                            "is_agent": is_agent,
                            "tools": tools_used,
                            "output_tokens": usage.get("output_tokens", 0),
                        })

                    elif entry_type == "user":
                        records.append({
                            "type": "user",
                            "timestamp": timestamp,
                            "session_id": session_id,
                            "project": project,
                            "is_agent": is_agent,
                        })
        except (IOError, OSError):
            continue

    return records


def friendly_project(raw: str) -> str:
    if raw == "-":
        return "(global)"
    # Encoding: / → single dash, literal dash → double dash
    # First restore double-dashes to a placeholder, then single dashes to /
    path = raw.lstrip("-")
    path = path.replace("--", "\x00")  # preserve literal dashes
    path = "/" + path.replace("-", "/")
    path = path.replace("\x00", "-")   # restore literal dashes
    home = str(Path.home())
    if path.startswith(home):
        path = "~" + path[len(home):]
    # Trim worktree suffixes for readability
    if "-claude-worktrees/" in path or "-claude/worktrees/" in path:
        for sep in ["-claude-worktrees/", "-claude/worktrees/"]:
            if sep in path:
                path = path.split(sep)[0]
                break
    return path


def format_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1e6:.1f}M"
    if n >= 1_000:
        return f"{n/1e3:.1f}K"
    return str(n)


def format_cost(c: float) -> str:
    if c < 0.01:
        return f"${c:.4f}"
    return f"${c:.2f}"


def parse_ts(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


# ── Heatmap ───────────────────────────────────────────────────────────────

HEAT_BLOCKS = [" ", "░", "▒", "▓", "█"]
HEAT_COLORS = ["dim", "green", "bright_green", "yellow", "bright_red"]
DAYS_OF_WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def render_heatmap(day_counts: dict[str, float], weeks: int = 20, metric_label: str = "cost"):
    """Render a GitHub-contributions-style heatmap."""
    today = datetime.now(timezone.utc).date()
    # Align to start of a week (Monday)
    start = today - timedelta(days=today.weekday() + (weeks * 7) - 1)

    # Build date grid
    all_dates = []
    d = start
    while d <= today:
        all_dates.append(d)
        d += timedelta(days=1)

    values = [day_counts.get(d.isoformat(), 0) for d in all_dates]
    max_val = max(values) if values and max(values) > 0 else 1

    # Quantize into 5 levels
    def level(v):
        if v == 0:
            return 0
        ratio = v / max_val
        if ratio < 0.25:
            return 1
        if ratio < 0.50:
            return 2
        if ratio < 0.75:
            return 3
        return 4

    # Build week columns (each column = 7 days, Mon at top)
    grid = []  # grid[row][col] where row=day_of_week, col=week
    for row in range(7):
        grid.append([])

    for date in all_dates:
        dow = date.weekday()  # 0=Mon
        week_idx = (date - start).days // 7
        while len(grid[dow]) <= week_idx:
            for row in range(7):
                if len(grid[row]) <= week_idx:
                    grid[row].append(None)
        grid[dow][week_idx] = (date, day_counts.get(date.isoformat(), 0))

    # Render
    text = Text()
    num_weeks = max(len(grid[r]) for r in range(7))

    # Month labels
    text.append("     ", style="dim")
    prev_month = None
    for col in range(num_weeks):
        # Find a date in this column
        sample_date = None
        for row in range(7):
            if col < len(grid[row]) and grid[row][col] is not None:
                sample_date = grid[row][col][0]
                break
        if sample_date:
            month = sample_date.strftime("%b")
            if month != prev_month:
                text.append(month[:3], style="bold")
                prev_month = month
            else:
                text.append("  ")
        else:
            text.append("  ")
    text.append("\n")

    for row in range(7):
        label = DAYS_OF_WEEK[row]
        # Only show Mon, Wed, Fri
        if row % 2 == 0:
            text.append(f" {label} ", style="dim")
        else:
            text.append("     ")
        for col in range(num_weeks):
            if col < len(grid[row]) and grid[row][col] is not None:
                _, val = grid[row][col]
                lvl = level(val)
                text.append(HEAT_BLOCKS[lvl] * 2, style=HEAT_COLORS[lvl])
            else:
                text.append("  ", style="dim")
        text.append("\n")

    # Legend
    text.append("\n     Less ", style="dim")
    for i in range(5):
        text.append(HEAT_BLOCKS[i] * 2, style=HEAT_COLORS[i])
        text.append(" ")
    text.append("More", style="dim")
    text.append(f"   (max: {format_cost(max_val) if metric_label == 'cost' else str(int(max_val))} / day)", style="dim")

    return Panel(text, title=f"Activity Heatmap ({metric_label})", border_style="blue", padding=(1, 2))


# ── Sparkline ─────────────────────────────────────────────────────────────

SPARK_CHARS = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float]) -> str:
    if not values:
        return ""
    mn, mx = min(values), max(values)
    rng = mx - mn if mx > mn else 1
    return "".join(SPARK_CHARS[min(int((v - mn) / rng * 7), 7)] for v in values)


# ── Hour-of-Day Distribution ─────────────────────────────────────────────

def render_hour_distribution(records: list):
    """Show what hours of the day you use Claude."""
    hour_counts = Counter()
    for r in records:
        if r.get("type") == "user":
            dt = parse_ts(r.get("timestamp", ""))
            if dt:
                hour_counts[dt.hour] += 1

    if not hour_counts:
        return Panel("[dim]No time data available[/dim]", title="Usage by Hour")

    max_count = max(hour_counts.values())
    text = Text()
    for h in range(24):
        count = hour_counts.get(h, 0)
        bar_len = int((count / max_count) * 20) if max_count > 0 else 0
        label = f"{h:02d}"
        bar = "█" * bar_len

        if 6 <= h < 12:
            style = "yellow"
            period = "morning"
        elif 12 <= h < 18:
            style = "bright_green"
            period = "afternoon"
        elif 18 <= h < 22:
            style = "blue"
            period = "evening"
        else:
            style = "dim"
            period = "night"

        text.append(f"  {label} ", style="dim")
        text.append(bar, style=style)
        if count > 0:
            text.append(f" {count}", style="dim")
        text.append("\n")

    return Panel(text, title="Usage by Hour of Day", border_style="blue", padding=(0, 1))


# ── Tool Usage ────────────────────────────────────────────────────────────

def render_tool_stats(records: list):
    """Show most-used tools with bar chart."""
    tool_counts = Counter()
    for r in records:
        if r.get("type") == "assistant":
            for tool in r.get("tools", []):
                tool_counts[tool] += 1

    if not tool_counts:
        return Panel("[dim]No tool usage data found[/dim]", title="Tool Usage")

    top = tool_counts.most_common(15)
    max_count = top[0][1]

    table = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
    table.add_column("Tool", style="cyan", min_width=20)
    table.add_column("Count", justify="right", style="bold")
    table.add_column("", min_width=25)

    for tool, count in top:
        bar_len = int((count / max_count) * 25)
        bar = "█" * bar_len
        short_tool = tool if len(tool) <= 28 else tool[:25] + "..."
        table.add_row(short_tool, str(count), f"[bright_green]{bar}[/bright_green]")

    return Panel(table, title=f"Top Tools ({sum(tool_counts.values()):,} total calls)", border_style="blue")


# ── Streaks & Insights ───────────────────────────────────────────────────

def compute_insights(records: list, day_costs: dict):
    """Compute interesting stats and streaks."""
    insights = {}

    # Total sessions
    session_ids = set(r.get("session_id") for r in records if r.get("session_id"))
    insights["total_sessions"] = len(session_ids)

    # Total messages (user turns)
    user_msgs = [r for r in records if r.get("type") == "user"]
    insights["total_prompts"] = len(user_msgs)

    # Total assistant responses
    asst_msgs = [r for r in records if r.get("type") == "assistant"]
    insights["total_responses"] = len(asst_msgs)

    # Total tokens
    total_in = sum(r.get("usage", {}).get("input_tokens", 0) for r in asst_msgs)
    total_out = sum(r.get("usage", {}).get("output_tokens", 0) for r in asst_msgs)
    total_cache_w = sum(r.get("usage", {}).get("cache_creation_input_tokens", 0) for r in asst_msgs)
    total_cache_r = sum(r.get("usage", {}).get("cache_read_input_tokens", 0) for r in asst_msgs)
    insights["total_tokens"] = total_in + total_out + total_cache_w + total_cache_r
    insights["total_output_tokens"] = total_out

    # Total cost
    total_cost = sum(calc_cost(r.get("usage", {}), r.get("model", "")) for r in asst_msgs)
    insights["total_cost"] = total_cost

    # Cache hit rate
    total_input_context = total_in + total_cache_w + total_cache_r
    insights["cache_hit_rate"] = (total_cache_r / total_input_context * 100) if total_input_context > 0 else 0

    # Agent vs main
    agent_msgs = [r for r in asst_msgs if r.get("is_agent")]
    insights["agent_pct"] = (len(agent_msgs) / len(asst_msgs) * 100) if asst_msgs else 0

    # Streak calculation
    sorted_days = sorted(day_costs.keys())
    if sorted_days:
        # Current streak
        today = datetime.now(timezone.utc).date()
        current_streak = 0
        d = today
        while d.isoformat() in day_costs:
            current_streak += 1
            d -= timedelta(days=1)
        insights["current_streak"] = current_streak

        # Longest streak
        longest = 0
        streak = 0
        prev = None
        for day_str in sorted_days:
            day = datetime.fromisoformat(day_str).date()
            if prev and (day - prev).days == 1:
                streak += 1
            else:
                streak = 1
            longest = max(longest, streak)
            prev = day
        insights["longest_streak"] = longest

        # Most active day
        most_active_day = max(day_costs, key=day_costs.get)
        insights["most_active_day"] = most_active_day
        insights["most_active_day_cost"] = day_costs[most_active_day]

    # Busiest hour
    hour_counts = Counter()
    for r in user_msgs:
        dt = parse_ts(r.get("timestamp", ""))
        if dt:
            hour_counts[dt.hour] += 1
    if hour_counts:
        busiest = hour_counts.most_common(1)[0]
        insights["busiest_hour"] = busiest[0]
        insights["busiest_hour_count"] = busiest[1]

    # Average cost per session
    if session_ids:
        insights["avg_cost_per_session"] = total_cost / len(session_ids)

    # Most used model
    model_counts = Counter(r.get("model") for r in asst_msgs)
    if model_counts:
        insights["top_model"] = model_counts.most_common(1)[0][0]

    # Most active project
    proj_counts = Counter(r.get("project") for r in records)
    if proj_counts:
        insights["top_project"] = friendly_project(proj_counts.most_common(1)[0][0])

    # Days active
    active_days = set()
    for r in records:
        dt = parse_ts(r.get("timestamp", ""))
        if dt:
            active_days.add(dt.date())
    insights["days_active"] = len(active_days)

    # First and last day
    if active_days:
        insights["first_day"] = min(active_days).isoformat()
        insights["last_day"] = max(active_days).isoformat()
        span = (max(active_days) - min(active_days)).days + 1
        insights["active_pct"] = (len(active_days) / span * 100) if span > 0 else 0

    return insights


def render_insights(insights: dict):
    """Render the insights panel."""
    text = Text()

    def add(label, value, style="white"):
        text.append(f"  {label}: ", style="dim")
        text.append(f"{value}\n", style=style)

    add("Total Cost", format_cost(insights.get("total_cost", 0)), "bold green")
    add("Total Tokens", format_tokens(insights.get("total_tokens", 0)), "bold")
    add("Sessions", f"{insights.get('total_sessions', 0):,}")
    add("Prompts Sent", f"{insights.get('total_prompts', 0):,}")
    add("Responses", f"{insights.get('total_responses', 0):,}")
    text.append("\n")
    add("Days Active", f"{insights.get('days_active', 0)} / {insights.get('first_day', '?')} → {insights.get('last_day', '?')}")
    add("Active %", f"{insights.get('active_pct', 0):.0f}% of days since first use")
    add("Current Streak", f"{insights.get('current_streak', 0)} days", "bright_green" if insights.get("current_streak", 0) >= 3 else "white")
    add("Longest Streak", f"{insights.get('longest_streak', 0)} days", "yellow")
    text.append("\n")
    add("Cache Hit Rate", f"{insights.get('cache_hit_rate', 0):.1f}%", "cyan")
    add("Agent Usage", f"{insights.get('agent_pct', 0):.1f}% of responses")
    add("Avg $/Session", format_cost(insights.get("avg_cost_per_session", 0)))
    text.append("\n")
    add("Favorite Model", insights.get("top_model", "?"), "cyan")
    add("Top Project", insights.get("top_project", "?"), "cyan")

    busiest = insights.get("busiest_hour")
    if busiest is not None:
        add("Peak Hour", f"{busiest:02d}:00 ({insights.get('busiest_hour_count', 0)} prompts)")

    most_active = insights.get("most_active_day")
    if most_active:
        add("Biggest Day", f"{most_active} ({format_cost(insights.get('most_active_day_cost', 0))})", "yellow")

    return Panel(text, title="Insights", border_style="bright_blue", padding=(1, 1))


# ── Cost Trend ────────────────────────────────────────────────────────────

def render_cost_trend(day_costs: dict, days: int = 30):
    """Show cost trend with sparkline for last N days."""
    today = datetime.now(timezone.utc).date()
    dates = [(today - timedelta(days=i)) for i in range(days - 1, -1, -1)]
    values = [day_costs.get(d.isoformat(), 0) for d in dates]
    total = sum(values)
    avg = total / days

    text = Text()
    text.append(f"  Last {days} days: ", style="dim")
    text.append(format_cost(total), style="bold green")
    text.append(f"  (avg {format_cost(avg)}/day)\n\n", style="dim")

    spark = sparkline(values)
    text.append("  ", style="dim")
    text.append(spark, style="bright_green")
    text.append("\n")
    text.append(f"  {dates[0].strftime('%b %d')}", style="dim")
    text.append(" " * max(0, len(spark) - 12))
    text.append(f"{dates[-1].strftime('%b %d')}", style="dim")

    # Weekly breakdown
    text.append("\n\n")
    week_costs = defaultdict(float)
    for d in dates:
        week_num = d.isocalendar()[1]
        week_year = d.isocalendar()[0]
        week_costs[(week_year, week_num)] += day_costs.get(d.isoformat(), 0)

    for (yr, wk), cost in sorted(week_costs.items()):
        bar_len = int((cost / max(week_costs.values())) * 20) if max(week_costs.values()) > 0 else 0
        bar = "█" * bar_len
        style = "green" if cost < avg * 7 else "yellow" if cost < avg * 14 else "red"
        text.append(f"  W{wk:02d} ", style="dim")
        text.append(f"{format_cost(cost):>8} ", style=style)
        text.append(f"{bar}\n", style=style)

    return Panel(text, title="Cost Trend", border_style="blue", padding=(0, 1))


# ── Model Mix ─────────────────────────────────────────────────────────────

def render_model_mix(records: list):
    """Show model usage distribution."""
    asst_msgs = [r for r in records if r.get("type") == "assistant"]
    model_counts = Counter(r.get("model") for r in asst_msgs)
    model_costs = defaultdict(float)
    for r in asst_msgs:
        model_costs[r.get("model")] += calc_cost(r.get("usage", {}), r.get("model", ""))

    if not model_counts:
        return Panel("[dim]No model data[/dim]", title="Model Mix")

    total = sum(model_counts.values())
    table = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
    table.add_column("Model", style="cyan")
    table.add_column("Calls", justify="right")
    table.add_column("Cost", justify="right", style="green")
    table.add_column("Distribution", min_width=20)

    for model, count in model_counts.most_common(8):
        pct = count / total * 100
        bar_len = int(pct / 5)
        bar = "█" * bar_len
        # Shorten model name
        short = model.replace("claude-", "").replace("-20250", "-")
        table.add_row(short, str(count), format_cost(model_costs[model]), f"[bright_cyan]{bar}[/bright_cyan] {pct:.0f}%")

    return Panel(table, title="Model Mix", border_style="blue")


# ── Main Dashboard ────────────────────────────────────────────────────────

def run_dashboard(args):
    claude_dir = Path(args.claude_dir) if args.claude_dir else Path.home() / ".claude"
    if not claude_dir.exists():
        console.print(f"[red]Claude dir not found: {claude_dir}[/red]")
        sys.exit(1)

    console.print("[dim]Scanning sessions...[/dim]")
    records = parse_all_sessions(claude_dir)

    if not records:
        console.print("[yellow]No session data found.[/yellow]")
        sys.exit(0)

    # Filter by days
    if args.days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat()
        records = [r for r in records if r.get("timestamp", "") >= cutoff]

    asst_records = [r for r in records if r.get("type") == "assistant" and get_model_pricing(r.get("model", ""))]

    console.print(f"[dim]Loaded {len(records):,} events from {len(set(r.get('session_id') for r in records)):,} sessions[/dim]\n")

    # Compute day-level aggregates
    day_costs = defaultdict(float)
    day_messages = defaultdict(int)
    for r in asst_records:
        ts = r.get("timestamp", "")[:10]
        if ts:
            day_costs[ts] += calc_cost(r.get("usage", {}), r.get("model", ""))
            day_messages[ts] += 1

    # ── Render ──

    # Title
    console.print(Panel(
        Text("claudelytics", style="bold bright_white", justify="center"),
        subtitle="your Claude Code, visualized",
        border_style="bright_blue",
        padding=(0, 2),
    ))
    console.print()

    # Heatmap
    weeks = min(args.weeks, 52)
    console.print(render_heatmap(day_costs, weeks=weeks, metric_label="cost"))
    console.print()

    # Insights + Cost Trend side by side
    insights = compute_insights(records, day_costs)
    console.print(render_insights(insights))
    console.print()
    console.print(render_cost_trend(day_costs, days=min(args.days if args.days > 0 else 30, 90)))
    console.print()

    # Tool usage
    console.print(render_tool_stats(records))
    console.print()

    # Hour distribution + Model mix
    console.print(render_hour_distribution(records))
    console.print()
    console.print(render_model_mix(records))
    console.print()


def main():
    parser = argparse.ArgumentParser(
        description="claudelytics — Visual analytics for your Claude Code usage.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  claudelytics                  Full dashboard (all time)
  claudelytics --days 7         Last 7 days
  claudelytics --days 30        Last month
  claudelytics --weeks 52       Show full year heatmap
        """,
    )
    parser.add_argument("--days", type=int, default=0,
                        help="Only include last N days (0 = all time)")
    parser.add_argument("--weeks", type=int, default=20,
                        help="Heatmap width in weeks (default: 20)")
    parser.add_argument("--claude-dir", type=str, default=None,
                        help="Path to .claude directory (default: ~/.claude)")
    args = parser.parse_args()

    run_dashboard(args)


if __name__ == "__main__":
    main()
