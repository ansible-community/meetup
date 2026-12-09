#!/usr/bin/env python3
"""Generate the combined community audit as one HTML file."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from tools.common.cities import CITIES, MEETUP_PRO_NON_CITY_GROUPS, normalize_city_name
from tools.common.ansible_events_lib import (
    ATTENDEE_GROUP_PREFIX,
    MIGRATED_GROUP_NAME,
    WORLD_MAP_GROUP_NAME,
    ORGANIZERS_GROUP_RE,
    logger,
    pre_flight_checks,
)
from tools.common.reporting import (
    ReportLink,
    ReportSection,
    ReportRow,
    group_members_from_rows,
    list_discourse_groups,
    MEETUP_GROUP_SNAPSHOT_PATH,
    REPORT_INVITE_STATUS_ACTIVE,
    render_html_report,
    report_output_path,
    run_data_explorer_query,
    write_private_html,
    MEETUP_GROUP_MEMBERSHIP_QUERY_ID,
    MEETUP_ORGANISER_REVIEW_QUERY_ID,
    MEETUP_USER_AUDIT_COLUMNS,
    MEETUP_USER_AUDIT_QUERY_ID,
    parse_utc_timestamp,
)
from tools.meetup_pro.meetup_pro_lib import PRO_NETWORK
from tools.reports.audit_attendees import (
    BADGE_AWARD_FIELDNAMES,
    FIELDNAMES as ATTENDEE_FIELDNAMES,
    InviteRedemptionEvent,
    MEETUP_PRO_INVITE_SOURCE,
    WORLD_MAP_GROUP_FIELDNAMES,
    WORLD_MAP_INVITE_SOURCE,
    classify_account_date,
    attendee_group_names,
    build_badges_report,
    build_report as build_attendee_report,
    build_world_map_group_report,
    invite_link_redemptions,
    user_audit_by_id,
    user_audit_for_memberships,
)
from tools.reports.audit_organisers import (
    FIELDNAMES as ORGANISER_FIELDNAMES,
    MEMBERSHIP_COLUMNS,
    REVIEW_COLUMNS,
    REVIEW_FIELDNAMES as ORGANISER_REVIEW_FIELDNAMES,
    build_report as build_organiser_report,
)
from tools.reports import luma

LATEST_REPORT_PATH = Path("tools/output/community-audit.html")
MEETUP_GROUP_FIELDNAMES = [
    "Meetup Pro group",
    "City",
    "Country",
    "Members",
    "Forum attendee group",
    "Forum group members",
    "Current members who redeemed Meetup Pro city link",
    "Current members who redeemed World Map city link",
]
INVITE_FIELDNAMES = [
    "Source",
    "Invite",
    "Created (UTC)",
    "Expires (UTC)",
    "Groups",
    "Link status (API)",
    "Group / role check",
    "Redemptions / limit",
    "Remaining uses",
    "Unique redemptions",
]
COMBINED_ATTENDEE_FIELDNAMES = [*ATTENDEE_FIELDNAMES, *BADGE_AWARD_FIELDNAMES]
GRAPH_SOURCES = (
    ("meetup_pro", MEETUP_PRO_INVITE_SOURCE, "meetup-pro"),
    ("world_map", WORLD_MAP_INVITE_SOURCE, "world-map"),
)
GRAPH_ACCOUNT_AGES = (
    ("new", "New account", "new"),
    ("existing", "Existing account", "existing"),
    ("unknown", "Account date unavailable", "unknown"),
)
GRAPH_SERIES = tuple(
    (
        f"{source_key}-{age_key}",
        f"{source_label} · {age_label}",
        f"series-{source_css}-{age_css}",
        source_key,
        age_key,
        age_label,
    )
    for source_key, source_label, source_css in GRAPH_SOURCES
    for age_key, age_label, age_css in GRAPH_ACCOUNT_AGES
)


def _graph_legend_item(key: str, label: str, css: str, *, interactive: bool = True) -> str:
    """Render a consistently styled chart legend item."""
    swatch = f'<span class="legend-swatch {css}" aria-hidden="true"></span>{html.escape(label)}'
    if interactive:
        return (
            f'<li><button type="button" class="legend-toggle" data-series="{html.escape(key, quote=True)}" '
            f'aria-pressed="true">{swatch}</button></li>'
        )
    return f"<li>{swatch}</li>"


def _city_organiser_coverage(organiser_rows: list[ReportRow]) -> tuple[int, int]:
    """Count active city organiser groups that contain at least one member."""
    registered_groups = {city.organiser_group for city in CITIES}
    organiser_groups: set[str] = set()
    for row in organiser_rows:
        groups = row.get("Organiser groups")
        if not isinstance(groups, list):
            continue
        for group_name in groups:
            if isinstance(group_name, str) and ORGANIZERS_GROUP_RE.fullmatch(group_name):
                organiser_groups.add(group_name)

    return len(registered_groups & organiser_groups), len(CITIES)


def _city_attendee_coverage(attendee_rows: list[ReportRow]) -> tuple[int, int]:
    """Count active city attendee groups that contain at least one member."""
    registered_groups = {city.attendee_group for city in CITIES}
    groups_with_members: set[str] = set()
    for row in attendee_rows:
        group_cell = row.get("Attendee group")
        if isinstance(group_cell, str):
            group_name = group_cell
        elif isinstance(group_cell, list) and len(group_cell) == 1 and isinstance(group_cell[0], str):
            group_name = group_cell[0]
        else:
            continue
        if group_name not in registered_groups:
            continue
        members = row.get("Members")
        if not isinstance(members, str):
            continue
        try:
            if int(members) > 0:
                groups_with_members.add(group_name)
        except (TypeError, ValueError):
            continue
    return len(groups_with_members), len(CITIES)


def _unique_source_events(events: list[InviteRedemptionEvent], source: str) -> list[InviteRedemptionEvent]:
    """Keep each account's first matched invite redemption for one source."""
    first_by_invitee: dict[str, InviteRedemptionEvent] = {}
    for event in sorted((event for event in events if event.source == source), key=lambda item: item.redeemed_at):
        first_by_invitee.setdefault(event.invitee.casefold(), event)
    return sorted(first_by_invitee.values(), key=lambda item: item.redeemed_at)


def _unique_migration_events(events: list[InviteRedemptionEvent]) -> list[InviteRedemptionEvent]:
    """Keep the first matched Meetup Pro migration invite redemption for each account."""
    return _unique_source_events(events, MEETUP_PRO_INVITE_SOURCE)


def _period_member_counts(events: list[InviteRedemptionEvent], *, generated_at: dt.datetime) -> dict[str, int]:
    """Count unique Meetup Pro migration invitees in current UTC periods."""
    report_date = generated_at.astimezone(dt.UTC).date()
    starts = {
        "today": report_date,
        "this week": report_date - dt.timedelta(days=report_date.weekday()),
        "this month": report_date.replace(day=1),
    }
    return {
        label: sum(start <= event.redeemed_at.date() <= report_date for event in events)
        for label, start in starts.items()
    }


def _daily_event_data(events: list[InviteRedemptionEvent], *, generated_at: dt.datetime) -> list[dict[str, Any]]:
    """Aggregate first source-specific invite redemptions by UTC day and account age."""
    report_date = generated_at.astimezone(dt.UTC).date()
    by_day: dict[dt.date, dict[str, dict[str, int]]] = {}
    for source_key, source_label, _source_css in GRAPH_SOURCES:
        for event in _unique_source_events(events, source_label):
            day = event.redeemed_at.date()
            if day > report_date:
                continue
            source_counts = by_day.setdefault(day, {}).setdefault(source_key, {"new": 0, "existing": 0, "unknown": 0})
            category, _reason = classify_account_date(event.redeemed_at, event.account_created_at)
            source_counts[category] += 1
    return [{"date": day.isoformat(), **by_day[day]} for day in sorted(by_day)]


def daily_graph_html(daily_data: list[dict[str, Any]], *, end_date: dt.date) -> str:
    """Render the interactive source comparison chart and keyboard-accessible controls."""
    json_data = json.dumps(daily_data, separators=(",", ":")).replace("<", "\\u003c")
    series_data = json.dumps(
        [
            {"key": key, "label": label, "css": css, "source": source, "category": category, "age": age}
            for key, label, css, source, category, age in GRAPH_SERIES
        ],
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    sources_data = json.dumps(
        [{"key": key, "label": label} for key, label, _css in GRAPH_SOURCES],
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    legend_items = "".join(_graph_legend_item(series[0], series[1], series[2]) for series in GRAPH_SERIES)
    return (
        '<div class="graph-controls">'
        '<p class="graph-note">Each day has two stacked bars: Meetup Pro on the left and World Map on the right. '
        "Meetup Pro segments are solid; World Map segments are diagonally hatched. Colors show account age. "
        "People can appear in both source bars. "
        "The red line shows cumulative distinct Meetup Pro migration redeemers.</p>"
        '<label for="migration-range">Show'
        '<select id="migration-range" aria-label="Choose graph date range">'
        '<option value="30">Last 30 days</option>'
        '<option value="90">Last 90 days</option>'
        '<option value="365">Last 12 months</option>'
        '<option value="all">All available</option>'
        "</select></label></div>"
        '<div class="chart-scroller"><svg id="migration-daily-chart" class="daily-chart" '
        'role="img" aria-label="Daily side-by-side stacked bars by invite source and cumulative '
        'Meetup Pro migration redeemers"></svg></div>'
        f'<ul class="graph-legend" aria-label="Graph series visibility">{legend_items}'
        f"{_graph_legend_item('cumulative', 'Cumulative Meetup Pro migration redeemers', 'series-cumulative')}"
        "</ul>"
        '<div id="migration-chart-tooltip" class="chart-tooltip" role="tooltip" aria-live="polite" hidden></div>'
        '<p id="migration-chart-empty" class="graph-note" hidden>No invite redeemers in this range.</p>'
        f'<script type="application/json" id="migration-daily-data">{json_data}</script>'
        "<script>\n"
        "(() => {\n"
        '  const select = document.getElementById("migration-range");\n'
        '  const svg = document.getElementById("migration-daily-chart");\n'
        '  const empty = document.getElementById("migration-chart-empty");\n'
        '  const source = document.getElementById("migration-daily-data");\n'
        '  const tooltip = document.getElementById("migration-chart-tooltip");\n'
        '  const legendButtons = Array.from(document.querySelectorAll(".legend-toggle"));\n'
        "  if (!select || !svg || !empty || !source || !tooltip) return;\n"
        "  const rows = JSON.parse(source.textContent);\n"
        f"  const series = {series_data};\n"
        f"  const sources = {sources_data};\n"
        "  const visible = new Set(series.map((item) => item.key));\n"
        "  let cumulativeVisible = true;\n"
        '  const svgNS = "http://www.w3.org/2000/svg";\n'
        "  const add = (name, attrs, parent = svg) => {\n"
        "    const node = document.createElementNS(svgNS, name);\n"
        "    Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, String(value)));\n"
        "    parent.append(node); return node;\n"
        "  };\n"
        "  const showTooltip = (date, row, x, y) => {\n"
        "    tooltip.replaceChildren();\n"
        '    const heading = document.createElement("strong");\n'
        '    heading.textContent = new Intl.DateTimeFormat("en-GB", {\n'
        '      day: "numeric", month: "long", year: "numeric", timeZone: "UTC"\n'
        '    }).format(new Date(date + "T00:00:00Z"));\n'
        "    tooltip.append(heading);\n"
        "    sources.forEach((sourceItem) => {\n"
        '      const sourceHeading = document.createElement("strong");\n'
        "      sourceHeading.textContent = sourceItem.label; tooltip.append(sourceHeading);\n"
        "      series.filter((item) => item.source === sourceItem.key).forEach((item) => {\n"
        '        const line = document.createElement("div");\n'
        '        const swatch = document.createElement("span");\n'
        "        swatch.className = `legend-swatch ${item.css}`;\n"
        '        const value = document.createElement("span");\n'
        "        value.textContent = `${item.age}: ${(row[sourceItem.key] || {})[item.category] || 0}`;\n"
        "        line.append(swatch, value); tooltip.append(line);\n"
        "      });\n"
        "    });\n"
        '    const totalLine = document.createElement("div");\n'
        '    const totalSwatch = document.createElement("span");\n'
        '    totalSwatch.className = "legend-swatch series-cumulative";\n'
        '    const totalValue = document.createElement("span");\n'
        "    totalValue.textContent = `Cumulative Meetup Pro migration redeemers: ${row.cumulative || 0}`;\n"
        "    totalLine.append(totalSwatch, totalValue); tooltip.append(totalLine);\n"
        "    tooltip.hidden = false;\n"
        "    const bounds = tooltip.getBoundingClientRect();\n"
        "    tooltip.style.left = `${Math.max(8, Math.min(x + 12, innerWidth - bounds.width - 8))}px`;\n"
        "    tooltip.style.top = `${Math.max(8, Math.min(y + 12, innerHeight - bounds.height - 8))}px`;\n"
        "  };\n"
        "  const hideTooltip = () => { tooltip.hidden = true; };\n"
        "  const draw = () => {\n"
        "    svg.replaceChildren();\n"
        "    const byDate = new Map(rows.map((row) => [row.date, row]));\n"
        f'    const end = new Date("{end_date.isoformat()}T00:00:00Z");\n'
        '    const earliest = rows.length ? new Date(rows[0].date + "T00:00:00Z") : end;\n'
        '    const days = select.value === "all"\n'
        "      ? Math.max(1, Math.floor((end - earliest) / 86400000) + 1)\n"
        "      : Number(select.value);\n"
        '    const start = select.value === "all" ? earliest : new Date(end.getTime() - (days - 1) * 86400000);\n'
        "    const dates = [];\n"
        "    for (let day = new Date(start); day <= end; day.setUTCDate(day.getUTCDate() + 1)) {\n"
        "      dates.push(day.toISOString().slice(0, 10));\n"
        "    }\n"
        "    const emptyCounts = { new: 0, existing: 0, unknown: 0 };\n"
        "    const sourceCounts = (row, key) => row[key] || emptyCounts;\n"
        "    let cumulative = rows.reduce((sum, row) => {\n"
        "      const counts = sourceCounts(row, 'meetup_pro');\n"
        "      return sum + (row.date < dates[0] ? counts.new + counts.existing + counts.unknown : 0);\n"
        "    }, 0);\n"
        "    const values = dates.map((date) => {\n"
        "      const row = byDate.get(date) || {};\n"
        "      const migration = sourceCounts(row, 'meetup_pro');\n"
        "      cumulative += migration.new + migration.existing + migration.unknown;\n"
        "      return { ...row, cumulative };\n"
        "    });\n"
        "    const max = Math.max(1, ...values.flatMap((row) => sources.map((sourceItem) =>\n"
        "      series.reduce((sum, item) => sum + (item.source === sourceItem.key && visible.has(item.key)\n"
        "        ? sourceCounts(row, sourceItem.key)[item.category] || 0 : 0), 0))));\n"
        "    const cumulativeMax = Math.max(1, ...values.map((row) => row.cumulative));\n"
        "    const width = Math.max(svg.parentElement.clientWidth || 760, dates.length * 16, 760);\n"
        "    const height = 300, left = 42, right = 64, top = 20, bottom = 40;\n"
        "    const plotHeight = height - top - bottom;\n"
        "    const plotWidth = width - left - right, slot = plotWidth / dates.length;\n"
        '    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);\n'
        '    svg.setAttribute("width", width); svg.setAttribute("height", height);\n'
        '    const defs = add("defs", {});\n'
        "    series.filter((item) => item.source === 'world_map').forEach((item) => {\n"
        '      const pattern = add("pattern", { id: `world-map-${item.category}`, width: 6, height: 6,\n'
        '        patternUnits: "userSpaceOnUse" }, defs);\n'
        '      add("rect", { width: 6, height: 6, class: `series-meetup-pro-${item.category}` }, pattern);\n'
        '      add("path", { d: "M-1,1 l2,-2 M0,6 l6,-6 M5,7 l2,-2", class: "world-map-hatch" }, pattern);\n'
        "    });\n"
        "    const ticks = Math.min(4, max);\n"
        "    for (let tick = 0; tick <= ticks; tick += 1) {\n"
        "      const value = Math.round(max * tick / ticks), y = top + plotHeight - (value / max) * plotHeight;\n"
        '      add("line", { x1: left, x2: width - right, y1: y, y2: y, class: "grid-line" });\n'
        '      const label = add("text", { x: left - 8, y: y + 4, "text-anchor": "end" });\n'
        "      label.textContent = value;\n"
        "    }\n"
        "    const labelStep = dates.length <= 31 ? 5 : dates.length <= 92 ? 14 : 30;\n"
        "    values.forEach((row, index) => {\n"
        "      const description = `${dates[index]}: ` + sources.map((sourceItem) => {\n"
        "        const counts = sourceCounts(row, sourceItem.key);\n"
        "        const total = counts.new + counts.existing + counts.unknown;\n"
        "        return `${sourceItem.label} ${total} (${counts.new} new, ${counts.existing} existing, `\n"
        "          + `${counts.unknown} unavailable)`;\n"
        "      }).join('; ');\n"
        '      const group = add("g", { tabindex: 0, role: "img", "aria-label": description });\n'
        '      const title = add("title", {}, group); title.textContent = description;\n'
        '      add("rect", { x: left + index * slot, y: top, width: slot, height: plotHeight,\n'
        '        class: "bar-hit-area" }, group);\n'
        "      sources.forEach((sourceItem, sourceIndex) => {\n"
        "        const barWidth = Math.max(2, slot * 0.34);\n"
        "        const x = left + index * slot + slot * (0.12 + sourceIndex * 0.42);\n"
        "        const counts = sourceCounts(row, sourceItem.key); let stack = 0;\n"
        "        series.filter((item) => item.source === sourceItem.key).forEach((item) => {\n"
        "          const count = counts[item.category] || 0; if (!visible.has(item.key) || !count) return;\n"
        "          const barHeight = count / max * plotHeight;\n"
        "          const y = top + plotHeight - (stack + count) / max * plotHeight;\n"
        '          add("rect", { x, y, width: barWidth, height: barHeight, class: item.css }, group);\n'
        "          stack += count;\n"
        "        });\n"
        "      });\n"
        "      const focusTooltip = () => {\n"
        "        const bounds = group.getBoundingClientRect();\n"
        "        showTooltip(dates[index], row, bounds.left + bounds.width / 2, bounds.top + bounds.height / 2);\n"
        "      };\n"
        '      group.addEventListener("pointerenter", (event) => {\n'
        "        showTooltip(dates[index], row, event.clientX, event.clientY);\n"
        "      });\n"
        '      group.addEventListener("pointermove", (event) => {\n'
        "        showTooltip(dates[index], row, event.clientX, event.clientY);\n"
        "      });\n"
        '      group.addEventListener("pointerleave", hideTooltip);\n'
        '      group.addEventListener("focus", focusTooltip);\n'
        '      group.addEventListener("blur", hideTooltip);\n'
        "    });\n"
        "    if (cumulativeVisible) {\n"
        "      const points = values.map((row, index) => {\n"
        "        const x = left + index * slot + slot / 2;\n"
        "        const y = top + plotHeight - row.cumulative / cumulativeMax * plotHeight;\n"
        "        return `${x},${y}`;\n"
        '      }).join(" ");\n'
        '      add("polyline", { points, class: "series-cumulative" });\n'
        '      add("line", { x1: width - right, x2: width - right, y1: top, y2: top + plotHeight,\n'
        '        class: "cumulative-axis" });\n'
        "      const totalTicks = Math.min(4, cumulativeMax);\n"
        "      for (let tick = 0; tick <= totalTicks; tick += 1) {\n"
        "        const value = Math.round(cumulativeMax * tick / totalTicks);\n"
        "        const y = top + plotHeight - value / cumulativeMax * plotHeight;\n"
        '        const label = add("text", { x: width - right + 5, y: y + 4, class: "cumulative-axis-label" });\n'
        "        label.textContent = value;\n"
        "      }\n"
        "    }\n"
        "    dates.forEach((date, index) => {\n"
        "      if (index % labelStep !== 0 && index !== dates.length - 1) return;\n"
        "      const x = left + index * slot + slot / 2;\n"
        '      const label = add("text", { x, y: height - 12, "text-anchor": "middle" });\n'
        '      label.textContent = new Intl.DateTimeFormat("en-GB", {\n'
        '        day: "numeric", month: "short", timeZone: "UTC"\n'
        '      }).format(new Date(date + "T00:00:00Z"));\n'
        "    });\n"
        "    const hasVisibleBars = values.some((row) => sources.some((sourceItem) =>\n"
        "      series.some((item) => item.source === sourceItem.key && visible.has(item.key)\n"
        "        && sourceCounts(row, sourceItem.key)[item.category] > 0)));\n"
        "    const hasVisibleData = hasVisibleBars ||\n"
        "      (cumulativeVisible && values.some((row) => row.cumulative > 0));\n"
        "    empty.textContent = cumulativeVisible || visible.size > 0\n"
        '      ? "No invite redeemers in this range." : "All graph series are hidden.";\n'
        "    empty.hidden = hasVisibleData;\n"
        "  };\n"
        '  legendButtons.forEach((button) => button.addEventListener("click", () => {\n'
        "    const key = button.dataset.series;\n"
        '    if (key === "cumulative") cumulativeVisible = !cumulativeVisible;\n'
        "    else if (visible.has(key)) visible.delete(key); else visible.add(key);\n"
        '    const pressed = key === "cumulative" ? cumulativeVisible : visible.has(key);\n'
        '    button.setAttribute("aria-pressed", String(pressed));\n'
        "    draw();\n"
        "  }));\n"
        '  select.addEventListener("change", draw);\n'
        '  window.addEventListener("resize", draw); draw();\n'
        "})();\n"
        "</script>"
    )


def progress_overview_html(
    *,
    organiser_coverage: tuple[int, int],
    member_coverage: tuple[int, int],
    migrated_members: int,
    events: list[InviteRedemptionEvent],
    timeline_available: bool,
    timeline_issue: str | None,
    generated_at: dt.datetime,
) -> str:
    """Render the progress snapshot and interactive daily stacked-bar graph."""
    period_counts = _period_member_counts(_unique_migration_events(events), generated_at=generated_at)
    organiser_count, source_group_count = organiser_coverage
    organiser_percentage = organiser_count / source_group_count * 100 if source_group_count else 0
    member_count, member_group_total = member_coverage
    member_percentage = member_count / member_group_total * 100 if member_group_total else 0

    def metric_card(label: str, value: str, note: str = "") -> str:
        note_html = f'<p class="metric-note">{html.escape(note)}</p>' if note else ""
        return (
            '<article class="metric-card">'
            f'<p class="metric-label">{html.escape(label)}</p>'
            f'<p class="metric-value">{html.escape(value)}</p>'
            f"{note_html}</article>"
        )

    group_value = (
        f"{organiser_count} / {source_group_count} ({organiser_percentage:.1f}%)" if source_group_count else "N/A"
    )
    member_group_value = (
        f"{member_count} / {member_group_total} ({member_percentage:.1f}%)" if member_group_total else "N/A"
    )

    def period_value(label: str) -> str:
        return str(period_counts[label]) if timeline_available else "Unavailable"

    metric_cards = "".join(
        [
            metric_card("Cities with 1+ organiser", group_value, "of registered cities"),
            metric_card(
                "Cities with attendee group members",
                member_group_value,
                "Forum attendee groups with members · of registered cities",
            ),
            metric_card("Migrated members", str(migrated_members), "current group members"),
            metric_card("Meetup Pro redeemers · today", period_value("today"), "UTC calendar day"),
            metric_card("Meetup Pro redeemers · this week", period_value("this week"), "Monday to today · UTC"),
            metric_card("Meetup Pro redeemers · this month", period_value("this month"), "UTC calendar month"),
        ]
    )
    if timeline_available:
        daily_data = _daily_event_data(events, generated_at=generated_at)
        chart = daily_graph_html(daily_data, end_date=generated_at.astimezone(dt.UTC).date())
        if timeline_issue:
            chart += f'<p class="graph-note">{html.escape(timeline_issue)}</p>'
    else:
        issue = timeline_issue or "The graph and period counts are unavailable."
        chart = f'<p class="graph-note">{html.escape(issue)}</p>'

    return (
        '<section class="progress-overview" aria-labelledby="progress-snapshot">'
        '<h3 id="progress-snapshot">Meetup progress snapshot</h3>'
        f'<div class="metric-grid">{metric_cards}</div>'
        '<section class="progress-graph" aria-labelledby="migration-graph-title">'
        '<h4 id="migration-graph-title">Daily invite redeemers by source</h4>'
        f"{chart}"
        "</section></section>"
    )


def merge_badge_counts(attendee_rows: list[ReportRow], badge_rows: list[ReportRow]) -> None:
    """Join badge-award counts onto attendee rows by their group name."""

    def group_name(row: ReportRow, field: str) -> str:
        value = row.get(field)
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], str):
            raise ValueError(f"Report row has an invalid {field!r} group name")
        return value[0]

    badges_by_group: dict[str, ReportRow] = {}
    for badge_row in badge_rows:
        name = group_name(badge_row, "Group")
        if name in badges_by_group:
            raise ValueError(f"Multiple badge rows were returned for {name!r}")
        badges_by_group[name] = badge_row
    for attendee_row in attendee_rows:
        name = group_name(attendee_row, "Attendee group")
        badge_row = badges_by_group.get(name)
        if badge_row is None:
            raise ValueError(f"No badge report row was returned for {name!r}")
        for field in BADGE_AWARD_FIELDNAMES:
            count = badge_row.get(field)
            if not isinstance(count, str):
                raise ValueError(f"Badge report row for {name!r} is missing {field!r}")
            attendee_row[field] = count


def read_meetup_group_snapshot(path: Path = MEETUP_GROUP_SNAPSHOT_PATH) -> dict[str, Any]:
    """Read the tracked Meetup Pro group-count snapshot used by this report."""
    if not path.exists():
        raise FileNotFoundError(
            f"Meetup Pro group snapshot not found at {path}; "
            "run `uv run python -m tools.meetup_pro.meetup_list_groups` first"
        )
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read Meetup Pro group snapshot at {path}") from exc
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("groups"), list):
        raise ValueError(f"Meetup Pro group snapshot at {path} has an invalid structure")
    if not isinstance(snapshot.get("generated_at"), str):
        raise ValueError(f"Meetup Pro group snapshot at {path} is missing generated_at")
    if snapshot.get("network") != PRO_NETWORK:
        raise ValueError(f"Meetup Pro group snapshot at {path} is not for network {PRO_NETWORK!r}")
    return snapshot


def meetup_group_rows(
    snapshot: dict[str, Any],
    attendee_groups: list[str],
    members_by_group: dict[str, set[str]],
    invite_users_by_source: dict[str, dict[str, set[str]]],
    invite_rows: list[ReportRow] | None = None,
) -> list[ReportRow]:
    """Join raw Meetup Pro group counts to matching Forum attendee groups."""
    attendee_prefix = f"{ATTENDEE_GROUP_PREFIX}-"
    forum_groups_by_slug = {name.removeprefix(attendee_prefix): name for name in attendee_groups}
    city_slugs_by_name = {normalize_city_name(name): city.slug for city in CITIES for name in (city.city, city.slug)}
    invite_links_by_group: dict[str, tuple[ReportLink, bool]] = {}
    for invite_row in invite_rows or []:
        invite = invite_row.get("Invite")
        groups = invite_row.get("Groups")
        if not isinstance(invite, ReportLink) or not isinstance(groups, list):
            continue
        for group_name in groups:
            if not isinstance(group_name, str) or group_name not in attendee_groups:
                continue
            existing = invite_links_by_group.get(group_name)
            is_active = invite_row.get("Link status (API)") == REPORT_INVITE_STATUS_ACTIVE
            if existing is None or (is_active and not existing[1]):
                invite_links_by_group[group_name] = (ReportLink(group_name, invite.href), is_active)
    rows: list[ReportRow] = []
    for source_group in snapshot["groups"]:
        if not isinstance(source_group, dict):
            raise ValueError("Meetup Pro group snapshot contains an invalid group")
        name = source_group.get("name")
        urlname = source_group.get("urlname")
        city = source_group.get("city")
        country = source_group.get("country")
        count = source_group.get("members")
        if not isinstance(name, str) or not isinstance(city, str) or not isinstance(country, str):
            raise ValueError("Meetup Pro group snapshot contains invalid group names or locations")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError(f"Meetup Pro group {name!r} has an invalid member count")
        if name in MEETUP_PRO_NON_CITY_GROUPS:
            continue
        city_slug = city_slugs_by_name.get(normalize_city_name(city))
        if city_slug is None:
            city_slug = city_slugs_by_name.get(normalize_city_name(name))
        forum_group = forum_groups_by_slug.get(city_slug) if city_slug is not None else None
        if forum_group is None:
            forum_members = 0
            meetup_pro_members = 0
            world_map_members = 0
            forum_group_label = "No matching city group"
        else:
            forum_members = len(members_by_group[forum_group])
            meetup_pro_users = {
                username.casefold()
                for username in invite_users_by_source.get(MEETUP_PRO_INVITE_SOURCE, {}).get(forum_group, set())
            }
            world_map_users = {
                username.casefold()
                for username in invite_users_by_source.get(WORLD_MAP_INVITE_SOURCE, {}).get(forum_group, set())
            }
            meetup_pro_members = sum(
                username.casefold() in meetup_pro_users for username in members_by_group[forum_group]
            )
            world_map_members = sum(
                username.casefold() in world_map_users for username in members_by_group[forum_group]
            )
            forum_group_label = forum_group
        forum_group_cell: str | ReportLink = forum_group_label
        if forum_group is not None:
            forum_group_cell = invite_links_by_group.get(forum_group, (None, False))[0] or (
                f"{forum_group} (no invite link found)" if invite_rows is not None else forum_group
            )
        rows.append(
            {
                "Meetup Pro group": name,
                "City": city,
                "Country": country,
                "Members": str(count),
                "Forum attendee group": forum_group_cell,
                "Forum group members": str(forum_members),
                "Current members who redeemed Meetup Pro city link": str(meetup_pro_members),
                "Current members who redeemed World Map city link": str(world_map_members),
            }
        )
        if isinstance(urlname, str) and urlname:
            rows[-1]["Meetup Pro group"] = ReportLink(name, f"https://www.meetup.com/{quote(urlname, safe='')}/")
    return sorted(
        rows,
        key=lambda row: (str(row["City"]).casefold(), str(row["Meetup Pro group"]).casefold()),
    )


def generate_all_reports(output_path: Path | None = None) -> Path:
    """Build and write the combined private community audit HTML report."""
    generated_at = dt.datetime.now().astimezone()
    destination = output_path or report_output_path("community-audit", now=generated_at)
    is_latest_report = destination.resolve() == LATEST_REPORT_PATH.resolve()
    if destination.exists() and not is_latest_report:
        raise FileExistsError(f"Refusing to overwrite existing report: {destination}")

    meetup_snapshot = read_meetup_group_snapshot()
    luma_report = luma.collect_report_data()
    groups = list_discourse_groups()
    membership_rows = run_data_explorer_query(MEETUP_GROUP_MEMBERSHIP_QUERY_ID, MEMBERSHIP_COLUMNS)
    organiser_review_rows = run_data_explorer_query(MEETUP_ORGANISER_REVIEW_QUERY_ID, REVIEW_COLUMNS)
    user_audit_rows = run_data_explorer_query(MEETUP_USER_AUDIT_QUERY_ID, MEETUP_USER_AUDIT_COLUMNS)
    user_audit_by_username = user_audit_for_memberships(membership_rows, user_audit_by_id(user_audit_rows))
    organiser_rows, organiser_security_rows = build_organiser_report(
        membership_rows, organiser_review_rows, user_audit_by_username
    )
    attendee_group_list = attendee_group_names(groups)
    invite_group_names = list(dict.fromkeys([MIGRATED_GROUP_NAME, WORLD_MAP_GROUP_NAME, *attendee_group_list]))
    badge_group_names = list(dict.fromkeys([MIGRATED_GROUP_NAME, *attendee_group_list]))
    members_by_group = group_members_from_rows(membership_rows, invite_group_names)
    invite_report = invite_link_redemptions(invite_group_names, now=generated_at)
    invite_users_by_group = invite_report.users_by_group
    invite_users_by_source = invite_report.users_by_source
    invite_rows = invite_report.rows
    migrated_rows = build_attendee_report(
        [MIGRATED_GROUP_NAME],
        invite_users_by_group,
        now=generated_at,
        members_by_group=members_by_group,
        user_audit_by_username=user_audit_by_username,
        invite_users_by_source=invite_users_by_source,
    )
    attendee_rows = build_attendee_report(
        attendee_group_list,
        invite_users_by_group,
        invite_users_by_source=invite_users_by_source,
        now=generated_at,
        members_by_group=members_by_group,
        user_audit_by_username=user_audit_by_username,
    )
    badge_rows = build_badges_report(
        badge_group_names, members_by_group=members_by_group, user_audit_by_username=user_audit_by_username
    )
    merge_badge_counts(attendee_rows, badge_rows)
    merge_badge_counts(migrated_rows, badge_rows)
    world_map_group_rows = [
        build_world_map_group_report(
            members_by_group[WORLD_MAP_GROUP_NAME],
            invite_users_by_source.get(WORLD_MAP_INVITE_SOURCE, {}).get(WORLD_MAP_GROUP_NAME, set()),
            is_provisioned=any(group.get("name") == WORLD_MAP_GROUP_NAME for group in groups),
        )
    ]
    meetup_rows = meetup_group_rows(
        meetup_snapshot,
        attendee_group_list,
        members_by_group,
        invite_users_by_source,
        invite_rows,
    )
    snapshot_timestamp = meetup_snapshot["generated_at"]
    snapshot_time = parse_utc_timestamp(snapshot_timestamp)
    if snapshot_time is None:
        raise ValueError("Meetup Pro group snapshot has an invalid generated_at timestamp")
    snapshot_age_days = (generated_at.astimezone(dt.UTC) - snapshot_time).days
    migrated_section = ReportSection(
        "Migrated members", "migrated-attendees", COMBINED_ATTENDEE_FIELDNAMES, migrated_rows
    )
    sections = [
        ReportSection("Organiser accounts", "organiser-accounts", ORGANISER_FIELDNAMES, organiser_rows),
        ReportSection(
            "Organiser security and status review",
            "organiser-security-status-review",
            ORGANISER_REVIEW_FIELDNAMES,
            organiser_security_rows,
            description=(
                "Current organiser accounts with at least one security or account-status review reason. "
                "Review these records manually; the flags are not automatic removal instructions."
            ),
        ),
        ReportSection(
            "Meetup Pro source groups",
            "meetup-pro-source-groups",
            MEETUP_GROUP_FIELDNAMES,
            meetup_rows,
            description=(f"Data snapshot collected {snapshot_timestamp} · {snapshot_age_days} days old at report time"),
        ),
        ReportSection(
            "Invite-link redemptions",
            "invite-link-redemptions",
            INVITE_FIELDNAMES,
            invite_rows,
        ),
        ReportSection(
            "World Map tracking group",
            "world-map-tracking-group",
            WORLD_MAP_GROUP_FIELDNAMES,
            world_map_group_rows,
        ),
        ReportSection("Attendee groups and badges", "attendee-groups", COMBINED_ATTENDEE_FIELDNAMES, attendee_rows),
        *luma.report_sections(luma_report),
    ]
    dashboard_html = (
        '<section class="progress-overview dashboard" aria-labelledby="dashboard-heading">'
        '<h2 id="dashboard-heading">Dashboard</h2>'
        + progress_overview_html(
            organiser_coverage=_city_organiser_coverage(organiser_rows),
            member_coverage=_city_attendee_coverage(attendee_rows),
            migrated_members=len(members_by_group[MIGRATED_GROUP_NAME]),
            events=invite_report.events,
            timeline_available=invite_report.timeline_available,
            timeline_issue=invite_report.timeline_issue,
            generated_at=generated_at,
        )
        + luma.progress_overview_html(luma_report)
        + "</section>"
    )
    sections.insert(0, migrated_section)
    content = render_html_report(
        "Community Meetup audit",
        sections,
        generated_at=generated_at,
        overview_html=dashboard_html,
        overview_toc=("dashboard", "Dashboard"),
        reading_notes=[
            "Group member counts show the current Forum roster. Invite counts show successful redemptions, "
            "not link clicks.",
            "Meetup Pro and World Map counts are source-specific and can include the same person; do not add "
            "them to calculate unique members.",
            "In the daily chart, the left stacked bar is Meetup Pro and the right stacked bar is World Map. "
            "Meetup Pro segments are solid; World Map segments are diagonally hatched. Colors show account age. "
            "The red cumulative line covers Meetup Pro migration redeemers only.",
            "Unique redemptions are unique per invite link. A person who redeems multiple links can appear "
            "in multiple rows.",
        ],
    )
    write_private_html(content, destination, overwrite=is_latest_report)
    logger.info("Wrote community audit report to %s", destination.resolve())
    if not is_latest_report:
        write_private_html(content, LATEST_REPORT_PATH, overwrite=True)
    logger.info("Updated latest community audit report at %s", LATEST_REPORT_PATH.resolve())
    return destination


def main() -> None:
    """Generate and save the combined community audit report."""
    parser = argparse.ArgumentParser(description="Generate the combined HTML community audit report")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="HTML output path (default: timestamped tools/output file; also updates community-audit.html)",
    )
    args = parser.parse_args()
    pre_flight_checks(require_discourse=True, require_pretix=False)
    generate_all_reports(args.output)


if __name__ == "__main__":
    main()
