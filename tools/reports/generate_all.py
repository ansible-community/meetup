#!/usr/bin/env python3
"""Generate the combined community audit as one HTML file."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tools.common.cities import CITIES, MEETUP_PRO_NON_CITY_GROUPS, normalize_city_name
from tools.common.ansible_events_lib import (
    ATTENDEE_GROUP_PREFIX,
    MIGRATED_GROUP_NAME,
    WORLD_MAP_GROUP_NAME,
    ORGANIZERS_GROUP_RE,
    DISCOURSE_PARENT_CATEGORY_ID,
    logger,
    pre_flight_checks,
    ApiError,
    PRETIX_URL,
    ORGANIZER_SLUG,
    pretix_list_all,
    discourse_categories,
    discourse_req,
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
PRETIX_EVENT_FIELDNAMES = [
    "Event name",
    "Event Date",
    "Forum post (sub)category",
    "Luma",
    "RSVP count (from Pretix)",
    "Checked-in positions",
    "Linked Forum accounts checked in (unique)",
    "Unlinked checked-in positions",
    "Linked RSVP orders",
    "Unlinked RSVP orders",
    "Linked Forum accounts (unique)",
    "New Forum member RSVPs (linked accounts)",
    "Existing Forum member RSVPs (linked accounts)",
    "Forum member RSVP status unknown (linked accounts)",
]
PRETIX_ATTENDEE_FIELDNAMES = [
    "Username",
    "Date joined Forum",
    "Date most recent/active",
    "Meetup groups",
]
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


def _summarize_checked_in_positions(
    event_slug: str,
    positions: list[dict[str, Any]],
    forum_id_by_order_code: dict[str, int],
) -> tuple[int, int, int]:
    """Return checked-in position, unique linked account, and unlinked position counts."""
    position_ids: set[int] = set()
    checkin_ids: set[int] = set()
    linked_forum_ids: set[int] = set()
    unlinked_positions = 0
    for position in positions:
        if not isinstance(position, dict):
            raise ApiError(f"Pretix event {event_slug!r} returned a malformed order position")
        position_id = position.get("id")
        order_code = position.get("order")
        checkins = position.get("checkins")
        if type(position_id) is not int or position_id <= 0:
            raise ApiError(f"Pretix event {event_slug!r} has an order position with an invalid ID")
        if position_id in position_ids:
            raise ApiError(f"Pretix event {event_slug!r} returned duplicate order position ID {position_id}")
        position_ids.add(position_id)
        if not isinstance(order_code, str) or not order_code.strip():
            raise ApiError(f"Pretix event {event_slug!r} has order position {position_id} without a valid order code")
        if not isinstance(checkins, list) or not checkins:
            raise ApiError(f"Pretix event {event_slug!r} order position {position_id} has invalid check-in data")
        for checkin in checkins:
            if not isinstance(checkin, dict):
                raise ApiError(f"Pretix event {event_slug!r} order position {position_id} has a malformed check-in")
            checkin_id = checkin.get("id")
            checkin_at = parse_utc_timestamp(checkin.get("datetime"))
            if type(checkin_id) is not int or checkin_id <= 0 or checkin_at is None:
                raise ApiError(f"Pretix event {event_slug!r} order position {position_id} has a malformed check-in")
            if checkin_id in checkin_ids:
                raise ApiError(f"Pretix event {event_slug!r} returned duplicate check-in ID {checkin_id}")
            checkin_ids.add(checkin_id)

        forum_id = forum_id_by_order_code.get(order_code)
        if forum_id is None:
            unlinked_positions += 1
        else:
            linked_forum_ids.add(forum_id)

    return len(position_ids), len(linked_forum_ids), unlinked_positions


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
    attendee_group_members: int,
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
        return str(period_counts[label]) if timeline_available else "N/A"

    redeemer_periods = (
        ("Day", "today", "UTC calendar day"),
        ("Week", "this week", "Monday to today, UTC"),
        ("Month", "this month", "UTC calendar month"),
    )
    redeemer_card = (
        '<article class="metric-card">'
        '<p class="metric-label">Meetup Pro redeemers</p>'
        '<div class="metric-breakdown" role="group" '
        'aria-label="Day, week, and month Meetup Pro redeemer counts">'
        + "".join(
            '<div class="metric-breakdown-item" '
            f'aria-label="{label}: {html.escape(period_value(key))}, {html.escape(description)}">'
            f'<span class="metric-breakdown-label">{label}</span>'
            f'<strong class="metric-breakdown-value">{html.escape(period_value(key))}</strong>'
            "</div>"
            for label, key, description in redeemer_periods
        )
        + "</div></article>"
    )

    metric_cards = "".join(
        [
            metric_card("Cities with 1+ organiser", group_value, "of registered cities"),
            metric_card(
                "Cities with attendee group members",
                member_group_value,
                "Forum attendee groups with members · of registered cities",
            ),
            metric_card(
                "Members in attendee groups",
                str(attendee_group_members),
                "Sum across meetup-attendee-* groups · members in multiple groups count once per group",
            ),
            metric_card("Migrated members", str(migrated_members), "current group members"),
            redeemer_card,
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


def pretix_event_report_data(
    user_audit_by_id: dict[int, dict[str, Any]],
    membership_rows: list[dict[str, Any]],
    luma_report: dict[str, Any],
) -> tuple[list[ReportRow], list[ReportSection]]:
    """Build Pretix event summary and Forum-linked attendee tables without reading customer PII."""
    events = pretix_list_all("events")
    customers = pretix_list_all("customers")
    forum_id_by_customer: dict[str, int] = {}
    for customer in customers:
        customer_id = customer.get("identifier")
        external_id = customer.get("external_identifier")
        match = re.fullmatch(r"forum:(\d+)", external_id) if isinstance(external_id, str) else None
        if isinstance(customer_id, str) and match:
            forum_id_by_customer[customer_id] = int(match.group(1))

    meetup_groups_by_user: dict[int, set[str]] = {}
    for row in membership_rows:
        user_id = row.get("user_id")
        group_name = row.get("group_name")
        if (
            isinstance(user_id, int)
            and not isinstance(user_id, bool)
            and isinstance(group_name, str)
            and group_name.startswith("meetup-")
        ):
            meetup_groups_by_user.setdefault(user_id, set()).add(group_name)

    categories = discourse_categories()
    category_name_by_id = {
        category["id"]: category["name"]
        for category in categories
        if isinstance(category.get("id"), int) and isinstance(category.get("name"), str)
    }
    children_by_parent: dict[int, set[int]] = {}
    for category in categories:
        category_id = category.get("id")
        parent_id = category.get("parent_category_id")
        if isinstance(category_id, int) and isinstance(parent_id, int):
            children_by_parent.setdefault(parent_id, set()).add(category_id)
    event_category_ids = {DISCOURSE_PARENT_CATEGORY_ID}
    pending_category_ids = [DISCOURSE_PARENT_CATEGORY_ID]
    while pending_category_ids:
        for child_id in children_by_parent.get(pending_category_ids.pop(), set()):
            if child_id not in event_category_ids:
                event_category_ids.add(child_id)
                pending_category_ids.append(child_id)

    luma_events = luma_report.get("calendar_events")
    luma_references = luma_events.get("event_references") if isinstance(luma_events, dict) else None
    luma_by_name = (
        {
            event["name"].casefold(): event
            for event in luma_references
            if isinstance(event, dict) and isinstance(event.get("name"), str)
        }
        if isinstance(luma_references, list)
        else {}
    )

    active_orders_by_event: dict[str, list[dict[str, Any]]] = {}
    forum_id_by_order_code_by_event: dict[str, dict[str, int]] = {}
    first_rsvp_at_by_user_id: dict[int, dt.datetime] = {}
    for event in events:
        slug = event.get("slug")
        metadata = event.get("meta_data")
        topic_url = metadata.get("forum_topic_url") if isinstance(metadata, dict) else None
        if not isinstance(slug, str) or not slug or not isinstance(topic_url, str):
            continue
        parsed_topic = urlparse(topic_url)
        if parsed_topic.netloc.casefold() != "forum.ansible.com" or parsed_topic.scheme != "https":
            raise ApiError(f"Pretix event {slug!r} has an invalid Forum topic URL")
        if not re.search(r"/(?:t/[^/]+/)?(\d+)/?$", parsed_topic.path):
            raise ApiError(f"Pretix event {slug!r} has an invalid Forum topic URL")

        event_orders = pretix_list_all(f"events/{slug}/orders")
        active_orders = [order for order in event_orders if order.get("status") in {"p", "n"}]
        active_orders_by_event[slug] = active_orders
        forum_id_by_order_code: dict[str, int] = {}
        for order in event_orders:
            order_code = order.get("code")
            customer_id = order.get("customer")
            forum_id = forum_id_by_customer.get(customer_id) if isinstance(customer_id, str) else None
            if isinstance(order_code, str) and order_code and forum_id is not None:
                forum_id_by_order_code[order_code] = forum_id
        forum_id_by_order_code_by_event[slug] = forum_id_by_order_code
        for order in active_orders:
            customer_id = order.get("customer")
            forum_id = forum_id_by_customer.get(customer_id) if isinstance(customer_id, str) else None
            order_created_at = parse_utc_timestamp(order.get("datetime")) if forum_id is not None else None
            if forum_id is not None and order_created_at is not None:
                previous_order_created_at = first_rsvp_at_by_user_id.get(forum_id)
                if previous_order_created_at is None or order_created_at < previous_order_created_at:
                    first_rsvp_at_by_user_id[forum_id] = order_created_at

    summary_rows: list[ReportRow] = []
    sections: list[ReportSection] = []
    profile_cache: dict[int, dict[str, Any]] = {}
    for event in events:
        slug = event.get("slug")
        metadata = event.get("meta_data")
        topic_url = metadata.get("forum_topic_url") if isinstance(metadata, dict) else None
        if not isinstance(slug, str) or not slug or not isinstance(topic_url, str):
            continue
        parsed_topic = urlparse(topic_url)
        if parsed_topic.netloc.casefold() != "forum.ansible.com" or parsed_topic.scheme != "https":
            raise ApiError(f"Pretix event {slug!r} has an invalid Forum topic URL")
        topic_match = re.search(r"/(?:t/[^/]+/)?(\d+)/?$", parsed_topic.path)
        if not topic_match:
            raise ApiError(f"Pretix event {slug!r} has an invalid Forum topic URL")
        topic = discourse_req("GET", f"t/{topic_match.group(1)}.json")
        category_id = topic.get("category_id")
        category_name = category_name_by_id.get(category_id, "Unknown category")
        post_stream = topic.get("post_stream")
        posts = post_stream.get("posts") if isinstance(post_stream, dict) else None
        first_post = next((post for post in posts if isinstance(post, dict)), {}) if isinstance(posts, list) else {}
        luma_url = None
        for source in (topic, first_post):
            custom_fields = source.get("custom_fields")
            event_fields = custom_fields.get("event") if isinstance(custom_fields, dict) else None
            candidate = event_fields.get("luma_url") if isinstance(event_fields, dict) else None
            if isinstance(candidate, str):
                luma_url = candidate
                break
        first_post_raw = first_post.get("raw")
        if not luma_url and isinstance(first_post_raw, str):
            from tools.events.create_event import parse_event_metadata

            try:
                raw_luma_url = parse_event_metadata(first_post_raw).get("luma_url")
            except ApiError:
                raw_luma_url = None
            luma_url = raw_luma_url if isinstance(raw_luma_url, str) else None
        if not luma_url:
            from tools.events.sync_luma import _linked_luma_url

            luma_url = _linked_luma_url(first_post_raw) if isinstance(first_post_raw, str) else None
        topic_title = topic.get("title")
        if not luma_url:
            linked_luma = luma_by_name.get(topic_title.casefold()) if isinstance(topic_title, str) else None
            candidate = linked_luma.get("url") if isinstance(linked_luma, dict) else None
            luma_url = candidate if isinstance(candidate, str) else None
        if not isinstance(luma_url, str) or not luma_url.startswith("https://luma.com/"):
            luma_url = ""

        active_orders = active_orders_by_event[slug]
        checked_in_positions = pretix_list_all(f"events/{slug}/orderpositions/?has_checkin=true&ignore_status=true")
        checked_in_position_count, checked_in_forum_accounts, unlinked_checked_in_positions = (
            _summarize_checked_in_positions(
                slug,
                checked_in_positions,
                forum_id_by_order_code_by_event.get(slug, {}),
            )
        )
        event_url = f"{PRETIX_URL.rstrip('/')}/{ORGANIZER_SLUG}/{quote(slug, safe='')}/"
        pretix_event_name = event.get("name")
        pretix_event_name = pretix_event_name if isinstance(pretix_event_name, str) else slug
        event_name = topic_title.strip() if isinstance(topic_title, str) and topic_title.strip() else pretix_event_name
        date_from = event.get("date_from")
        event_timezone = event.get("timezone")
        event_start = parse_utc_timestamp(date_from)
        try:
            local_timezone = ZoneInfo(event_timezone) if isinstance(event_timezone, str) else None
        except ZoneInfoNotFoundError:
            local_timezone = None
        event_date = (
            event_start.astimezone(local_timezone).strftime("%Y-%m-%d")
            if event_start is not None and local_timezone is not None
            else "Unknown"
        )
        visibility = "Public" if category_id in event_category_ids else "Private"
        attendee_ids: set[int] = set()
        linked_rsvp_orders = 0
        for order in active_orders:
            customer_id = order.get("customer")
            forum_id = forum_id_by_customer.get(customer_id) if isinstance(customer_id, str) else None
            if forum_id is not None:
                linked_rsvp_orders += 1
                attendee_ids.add(forum_id)

        attendee_rows: list[ReportRow] = []
        member_rsvp_counts = {"new": 0, "existing": 0, "unknown": 0}
        for user_id in sorted(
            attendee_ids,
            key=lambda item: str(user_audit_by_id.get(item, {}).get("username", "")).casefold(),
        ):
            audit = user_audit_by_id.get(user_id)
            profile = audit if isinstance(audit, dict) else profile_cache.get(user_id)
            if profile is None:
                profile = discourse_req("GET", f"admin/users/{user_id}.json")
                profile_cache[user_id] = profile
            username = profile.get("username")
            created_at = profile.get("created_at")
            last_seen_at = profile.get("last_seen_at")
            created_at = parse_utc_timestamp(created_at) if isinstance(created_at, str) else created_at
            last_seen_at = parse_utc_timestamp(last_seen_at) if isinstance(last_seen_at, str) else last_seen_at
            first_rsvp_at = first_rsvp_at_by_user_id.get(user_id)
            cohort, _reason = (
                classify_account_date(first_rsvp_at, created_at)
                if first_rsvp_at is not None
                else ("unknown", "no valid Pretix order timestamp")
            )
            member_rsvp_counts[cohort] += 1
            profile_groups = profile.get("groups")
            live_group_names = (
                {
                    item["name"]
                    for item in profile_groups
                    if isinstance(item, dict)
                    and isinstance(item.get("name"), str)
                    and item["name"].startswith("meetup-")
                }
                if isinstance(profile_groups, list)
                else set()
            )
            attendee_rows.append(
                {
                    "Username": str(username) if username else f"Forum user {user_id}",
                    "Date joined Forum": (
                        created_at.strftime("%Y-%m-%d") if isinstance(created_at, dt.datetime) else "Unknown"
                    ),
                    "Date most recent/active": (
                        last_seen_at.strftime("%Y-%m-%d") if isinstance(last_seen_at, dt.datetime) else "Unknown"
                    ),
                    "Meetup groups": sorted(meetup_groups_by_user.get(user_id, live_group_names), key=str.casefold),
                }
            )
        summary_rows.append(
            {
                "Event name": event_name,
                "Event Date": event_date,
                "Forum post (sub)category": ReportLink(category_name, topic_url),
                "Luma": ReportLink(visibility, luma_url) if luma_url else "Unavailable",
                "RSVP count (from Pretix)": ReportLink(str(len(active_orders)), event_url),
                "Checked-in positions": str(checked_in_position_count),
                "Linked Forum accounts checked in (unique)": str(checked_in_forum_accounts),
                "Unlinked checked-in positions": str(unlinked_checked_in_positions),
                "Linked RSVP orders": str(linked_rsvp_orders),
                "Unlinked RSVP orders": str(len(active_orders) - linked_rsvp_orders),
                "Linked Forum accounts (unique)": str(len(attendee_ids)),
                "New Forum member RSVPs (linked accounts)": str(member_rsvp_counts["new"]),
                "Existing Forum member RSVPs (linked accounts)": str(member_rsvp_counts["existing"]),
                "Forum member RSVP status unknown (linked accounts)": str(member_rsvp_counts["unknown"]),
            }
        )
        sections.append(
            ReportSection(
                event_name,
                f"pretix-event-{quote(slug, safe='-')}",
                PRETIX_ATTENDEE_FIELDNAMES,
                attendee_rows,
                description=(
                    f"{len(attendee_rows)} unique linked Forum accounts. Forum member cohorts use "
                    "each account's first valid active RSVP timestamp across linked Pretix events; an account "
                    "created within 24 hours before or after that RSVP is New, an account "
                    "created more than 24 hours earlier is Existing, and missing or later account dates are Unknown. "
                    "Forum last-seen "
                    "dates are current profile snapshots, not event activity or attendance. Checked-in position "
                    "counts come from Pretix order positions, count a position once even if it has multiple "
                    "check-in records, and do not establish an RSVP-to-attendance rate."
                ),
            )
        )
    summary_rows.sort(key=lambda row: (str(row["Event Date"]), str(row["Event name"]).casefold()))
    return summary_rows, sections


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
    pretix_event_rows, pretix_event_sections = pretix_event_report_data(
        user_audit_by_id(user_audit_rows), membership_rows, luma_report
    )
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
            attendee_group_members=sum(len(members_by_group.get(name, set())) for name in attendee_group_list),
            migrated_members=len(members_by_group[MIGRATED_GROUP_NAME]),
            events=invite_report.events,
            timeline_available=invite_report.timeline_available,
            timeline_issue=invite_report.timeline_issue,
            generated_at=generated_at,
        )
        + luma.progress_overview_html(luma_report)
        + "</section>"
    )
    sections[0:0] = [
        migrated_section,
        ReportSection(
            "Event Summary",
            "event-summary",
            PRETIX_EVENT_FIELDNAMES,
            pretix_event_rows,
            description=(
                "RSVP count is active Pretix orders. Linked and unlinked counts are orders; linked Forum accounts "
                "are unique users. New, Existing, and Unknown account cohorts partition unique linked Forum accounts, "
                "not orders. Checked-in positions are separate from RSVP orders; linked checked-in accounts are "
                "deduplicated by Forum user ID, and unlinked checked-in positions are counted separately."
            ),
        ),
        *pretix_event_sections,
    ]
    content = render_html_report(
        "Community Meetup audit",
        sections,
        generated_at=generated_at,
        overview_html=dashboard_html,
        overview_toc=("dashboard", "Dashboard"),
        reading_notes=[
            "Group member counts show the current Forum roster. Invite counts show successful redemptions, "
            "not link clicks.",
            (
                "In Event Summary, RSVP count is active order count. Linked RSVP orders are those whose Pretix "
                "customer maps to a Forum user ID; unlinked orders do not have that mapping. Linked Forum accounts "
                "are deduplicated by user ID, so an account may have more than one order. New / Existing / Unknown "
                "cohorts partition unique linked accounts, not orders. New means the Forum account was created "
                "within 24 hours before or after the account's first active RSVP across linked Pretix events; "
                "Existing means it was created more than "
                "24 hours earlier; "
                "Unknown means a date or reliable link is missing. These are not first-time Meetup attendee or "
                "attendance counts. Check-in counts are checked-in Pretix order positions, not RSVP orders; linked "
                "Forum accounts are deduplicated and unlinked positions are separate. No show rate is calculated."
            ),
            (
                "The per-event attendee table's Date most recent/active value is the current Forum profile "
                "last-seen snapshot, not activity tied to that event. A Sandbox category is outside the public "
                "Events tree and may indicate a draft or test event; the report does not independently "
                "prove public reach."
            ),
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
    pre_flight_checks(require_discourse=True, require_pretix=True)
    generate_all_reports(args.output)


if __name__ == "__main__":
    main()
