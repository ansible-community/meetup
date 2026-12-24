"""Build Luma report data and presentation sections for the combined audit."""

from __future__ import annotations

import datetime as dt
import html
import os
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tools.common.ansible_events_lib import (
    LUMA_CALENDAR_AVATAR_URL,
    LUMA_CALENDAR_DESCRIPTION,
    LUMA_CALENDAR_EVENT_DEFAULTS,
    LUMA_CALENDAR_NAME,
    LUMA_CALENDAR_TINT_COLOR,
    LUMA_CALENDAR_WEBSITE,
    LUMA_CALENDAR_YOUTUBE_HANDLE,
    LUMA_EVENT_TINT_COLOR,
    LUMA_STANDARD_PAGE_THEME_VALUES,
)
from tools.common.reporting import (
    REPORT_ICON_NEGATIVE,
    REPORT_ICON_POSITIVE,
    ReportLink,
    ReportRow,
    ReportSection,
    parse_utc_timestamp,
)
from tools.reports import inspect_luma_api


def _luma_legend_item(label: str, css: str) -> str:
    """Render a static legend entry for Luma report charts."""
    return f'<li><span class="legend-swatch {css}" aria-hidden="true"></span>{html.escape(label)}</li>'


def collect_report_data() -> dict[str, Any]:
    """Fetch safe aggregate Luma data for this combined report."""
    try:
        report = inspect_luma_api.discover(
            api_key=os.environ.get("LUMA_API_KEY"),
            calendar_url=inspect_luma_api.DEFAULT_CALENDAR_URL,
            include_contacts=False,
            contact_search_terms=[],
            guest_event_ids=set(),
            include_report_aggregates=True,
        )
    except inspect_luma_api.DiscoveryError as exc:
        return {"status": "unavailable", "reason": str(exc)}

    target_calendar = report.get("target_calendar")
    if not isinstance(target_calendar, dict) or target_calendar.get("key_matches_calendar") is not True:
        return {
            "status": "unavailable",
            "reason": str(report.get("api_probe", "Luma calendar access could not be verified")),
        }
    report["status"] = "available"
    return report


def _luma_report_metric(label: str, value: Any, note: str) -> str:
    return (
        '<article class="metric-card">'
        f'<p class="metric-label">{html.escape(label)}</p>'
        f'<p class="metric-value">{html.escape(str(value))}</p>'
        f'<p class="metric-note">{html.escape(note)}</p></article>'
    )


def _luma_contact_month_series(month_counts: dict[str, Any], generated_at: str) -> list[tuple[str, int, int]]:
    """Fill missing months and compute the cumulative current-contact cohort."""
    valid_counts: dict[tuple[int, int], int] = {}
    for month_label, count in month_counts.items():
        if not isinstance(month_label, str) or not isinstance(count, int) or isinstance(count, bool) or count < 0:
            continue
        try:
            parsed = dt.date.fromisoformat(f"{month_label}-01")
        except ValueError:
            continue
        valid_counts[(parsed.year, parsed.month)] = count
    if not valid_counts:
        return []

    end = parse_utc_timestamp(generated_at)
    last_month = (end.year, end.month) if end is not None else max(valid_counts)
    last_month = max(last_month, max(valid_counts))
    current = min(valid_counts)
    cumulative = 0
    series: list[tuple[str, int, int]] = []
    while current <= last_month:
        month_label = f"{current[0]:04d}-{current[1]:02d}"
        monthly = valid_counts.get(current, 0)
        cumulative += monthly
        series.append((month_label, monthly, cumulative))
        current = (current[0] + 1, 1) if current[1] == 12 else (current[0], current[1] + 1)
    return series


def _luma_contact_growth_rows(report: dict[str, Any]) -> list[ReportRow]:
    if report.get("status") != "available":
        message = f"Unavailable: {report.get('reason', 'Luma calendar data is unavailable.')}"
        return [{"Month (UTC)": message, "Records created": "", "Cumulative current records": ""}]
    contacts = report.get("calendar_contacts")
    contacts = contacts if isinstance(contacts, dict) else {}
    month_counts = contacts.get("contact_created_month_counts")
    month_counts = month_counts if isinstance(month_counts, dict) else {}
    generated_at = report.get("generated_at")
    generated_at = generated_at if isinstance(generated_at, str) else ""
    series = _luma_contact_month_series(month_counts, generated_at)
    return [
        {
            "Month (UTC)": dt.date.fromisoformat(f"{month}-01").strftime("%B %Y"),
            "Records created": str(monthly),
            "Cumulative current records": str(cumulative),
        }
        for month, monthly, cumulative in series
    ]


def _luma_contact_growth_chart(rows: list[ReportRow]) -> str:
    """Render monthly contact creation and cumulative counts with shared report styles."""
    if not rows:
        return '<p class="graph-note">No valid contact creation dates are available.</p>'

    values = [
        (str(row["Month (UTC)"]), int(str(row["Records created"])), int(str(row["Cumulative current records"])))
        for row in rows
    ]
    width = max(760, len(values) * 64)
    height, left, right, top, bottom = 300, 54, 58, 25, 46
    plot_width, plot_height = width - left - right, height - top - bottom
    monthly_max = max(1, *(month_count for _, month_count, _ in values))
    cumulative_max = max(1, values[-1][2])
    monthly_ticks = min(4, monthly_max)
    cumulative_ticks = min(4, cumulative_max)
    slot = plot_width / len(values)
    output = [
        f'<div class="chart-scroller"><svg class="daily-chart" role="img" '
        f'aria-label="Monthly contact records created and cumulative current records, {len(values)} months" '
        f'viewBox="0 0 {width} {height}" preserveAspectRatio="xMidYMid meet">',
        "<title>Luma contact record growth and cumulative total</title>",
    ]
    points: list[str] = []
    for tick in range(monthly_ticks + 1):
        ratio = tick / monthly_ticks
        y = top + plot_height - plot_height * ratio
        monthly_tick = round(monthly_max * ratio)
        output.append(f'<line class="grid-line" x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}"/>')
        output.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">{monthly_tick}</text>')
    output.append(
        f'<line class="cumulative-axis" x1="{width - right}" x2="{width - right}" y1="{top}" y2="{top + plot_height}"/>'
    )
    for tick in range(cumulative_ticks + 1):
        ratio = tick / cumulative_ticks
        y = top + plot_height - plot_height * ratio
        cumulative_tick = round(cumulative_max * ratio)
        output.append(
            f'<text class="cumulative-axis-label" x="{width - right + 8}" y="{y + 4:.1f}">{cumulative_tick}</text>'
        )
    label_step = max(1, len(values) // 12)
    for index, (month, monthly, cumulative) in enumerate(values):
        x = left + slot * (index + 0.5)
        bar_width = min(36, slot * 0.55)
        bar_height = plot_height * monthly / monthly_max
        bar_y = top + plot_height - bar_height
        output.append(
            f'<rect class="series-new" x="{x - bar_width / 2:.1f}" y="{bar_y:.1f}" '
            f'width="{bar_width:.1f}" height="{bar_height:.1f}"><title>'
            f"{html.escape(month)}: {monthly} records created</title></rect>"
        )
        point_y = top + plot_height - plot_height * cumulative / cumulative_max
        points.append(f"{x:.1f},{point_y:.1f}")
        if index % label_step == 0 or index == len(values) - 1:
            output.append(f'<text x="{x:.1f}" y="{height - 12}" text-anchor="middle">{html.escape(month)}</text>')
    output.append(f'<polyline class="series-cumulative" points="{" ".join(points)}"/>')
    output.append("</svg></div>")
    return "".join(output)


def progress_overview_html(report: dict[str, Any]) -> str:
    """Render Luma progress cards and contact-growth chart in the combined report style."""
    if report.get("status") != "available":
        reason = report.get("reason", "Luma calendar data is unavailable.")
        return (
            '<section class="progress-overview" aria-labelledby="luma-progress-snapshot">'
            '<h3 id="luma-progress-snapshot">Luma progress snapshot</h3>'
            f'<p class="graph-note">{html.escape(str(reason))}</p></section>'
        )

    events = report.get("calendar_events")
    events = events if isinstance(events, dict) else {}
    contacts = report.get("calendar_contacts")
    contacts = contacts if isinstance(contacts, dict) else {}
    guests = report.get("guest_attribution")
    guests = guests if isinstance(guests, dict) else {}
    months = contacts.get("contact_created_month_counts")
    months = months if isinstance(months, dict) else {}
    generated = parse_utc_timestamp(report.get("generated_at"))
    current_month = generated.strftime("%Y-%m") if generated else ""
    created_this_month = months.get(current_month, 0)
    cards = "".join(
        [
            _luma_report_metric("Calendar events", events.get("record_count", 0), "listed on Ansible Community Luma"),
            _luma_report_metric(
                "Managed Luma events", events.get("managed_event_count", 0), "events managed by this calendar"
            ),
            _luma_report_metric(
                "Contact records", contacts.get("record_count", 0), "current People list; mixed contact types"
            ),
            _luma_report_metric(
                "Created this month",
                created_this_month,
                "current records with a valid created_at date · UTC",
            ),
            _luma_report_metric(
                "Managed-event guest records", guests.get("guest_records_scanned", 0), "across managed events"
            ),
            _luma_report_metric(
                "Guests with attribution",
                guests.get("guests_with_attribution_params", 0),
                "aggregate attribution fields present",
            ),
        ]
    )
    contact_rows = _luma_contact_growth_rows(report)
    return (
        '<section class="progress-overview" aria-labelledby="luma-progress-snapshot">'
        '<h3 id="luma-progress-snapshot">Luma progress snapshot</h3>'
        f'<div class="metric-grid">{cards}</div>'
        '<p class="section-description">Contact counts are not follower totals. Guest details are shown only as '
        "aggregates for events confirmed as managed by this calendar.</p>"
        '<section class="progress-graph" aria-labelledby="luma-contact-growth-heading">'
        '<h4 id="luma-contact-growth-heading">Luma contact record growth and cumulative total</h4>'
        '<div class="graph-controls"><p class="graph-note">Bars show contact records created per month; '
        "the line shows cumulative records "
        "from the earliest month in the current People list. Months use UTC. This is a current-list cohort, "
        "not net growth or follower history.</p></div>"
        f"{_luma_contact_growth_chart(contact_rows)}"
        '<ul class="graph-legend" aria-label="Luma contact chart series">'
        f"{_luma_legend_item('Records created per month', 'series-new')}"
        f"{_luma_legend_item('Cumulative current records', 'series-cumulative')}"
        "</ul></section></section>"
    )


_LUMA_EVENT_REPORT_FIELDS = (
    "Event",
    "Starts",
    "Timezone",
    "Platform",
    "Access",
    "Event ID",
    "Setup checks",
)


def _luma_event_report_rows(report: dict[str, Any]) -> list[ReportRow]:
    if report.get("status") != "available":
        message = f"Unavailable: {report.get('reason', 'Luma calendar data is unavailable.')}"
        return [{field: message for field in _LUMA_EVENT_REPORT_FIELDS}]
    events = report.get("calendar_events")
    events = events if isinstance(events, dict) else {}
    references = events.get("event_references")
    references = references if isinstance(references, list) else []
    rows: list[ReportRow] = []
    for event in references:
        if not isinstance(event, dict):
            continue
        name_value = event.get("name")
        name = name_value if isinstance(name_value, str) else "(untitled event)"
        url = event.get("url")
        event_cell: str = name
        if isinstance(url, str):
            parsed = urlparse(url)
            if parsed.scheme == "https" and parsed.hostname:
                event_cell = ReportLink(name, url)
        rows.append(
            {
                "Event": event_cell,
                "Starts": _format_luma_event_start(event.get("start_at"), event.get("timezone")),
                "Timezone": str(event.get("timezone") or "(not set)"),
                "Platform": str(event.get("platform") or "(unclassified)"),
                "Access": str(event.get("access") or "(unclassified)"),
                "Event ID": str(event.get("event_id") or "(not returned)"),
                "Setup checks": [
                    f"Location: {_luma_location_status(event)}",
                    f"Cover: {_luma_presence_status(event.get('has_cover'))}",
                    f"Visibility: {event.get('visibility') or '❓ Not returned'}",
                    f"Registration: {_luma_boolean_status(event.get('registration_open'), 'Open', 'Closed')}",
                    f"Guest list: {_luma_boolean_status(event.get('show_guest_list'), 'Visible', 'Hidden')}",
                    f"Feedback email: {_luma_boolean_status(event.get('feedback_enabled'), 'Enabled', 'Disabled')}",
                    f"Theme/tint: {_luma_page_appearance_status(event)}",
                ],
            }
        )
    if not rows:
        rows.append({field: "No calendar events returned." for field in _LUMA_EVENT_REPORT_FIELDS})
    return rows


def _luma_boolean_status(value: Any, enabled: str, disabled: str) -> str:
    if not isinstance(value, bool):
        return "❓ Not returned"
    return f"{REPORT_ICON_NEGATIVE if value else REPORT_ICON_POSITIVE} {enabled if value else disabled}"


def _luma_presence_status(value: Any) -> str:
    if not isinstance(value, bool):
        return "❓ Not returned"
    return f"{REPORT_ICON_POSITIVE} Set" if value else f"{REPORT_ICON_NEGATIVE} Missing"


def _luma_location_status(event: dict[str, Any]) -> str:
    location_type = event.get("location_type")
    if location_type in {"discord", "meet", "twitch", "twitter", "youtube", "zoom"}:
        return f"{REPORT_ICON_POSITIVE} Online"
    if location_type == "offline":
        if event.get("has_map_pin") is False:
            return f"{REPORT_ICON_NEGATIVE} No map pin"
        if event.get("has_map_pin") is not True:
            return "❓ Map pin status not returned"
        if event.get("location_visibility") == "guests-only":
            return f"{REPORT_ICON_NEGATIVE} Venue hidden"
        if event.get("location_visibility") != "public":
            return "❓ Venue visibility not returned"
        return f"{REPORT_ICON_POSITIVE} Mapped, public"
    if location_type == "missing":
        return f"{REPORT_ICON_NEGATIVE} Missing"
    return "❓ Check location"


def _luma_page_appearance_status(event: dict[str, Any]) -> str:
    theme = event.get("page_theme")
    tint = event.get("page_tint_color")
    if not isinstance(theme, str) or not isinstance(tint, str):
        return "❓ Page values unavailable; review manually"
    theme_ok = theme.casefold() in LUMA_STANDARD_PAGE_THEME_VALUES
    tint_ok = tint.casefold() == LUMA_EVENT_TINT_COLOR.casefold()
    theme_status = f"{REPORT_ICON_POSITIVE} standard" if theme_ok else f"{REPORT_ICON_NEGATIVE} {theme}"
    tint_status = f"{REPORT_ICON_POSITIVE} {tint}" if tint_ok else f"{REPORT_ICON_NEGATIVE} {tint}"
    return f"Theme {theme_status}; tint {tint_status}"


def _luma_calendar_setup_rows(report: dict[str, Any]) -> list[ReportRow]:
    settings = report.get("calendar_settings")
    if not isinstance(settings, dict) or settings.get("status") == "unavailable":
        return [{"Setting": "Calendar settings", "Status": "❓ Not available from API"}]
    defaults = settings.get("event_defaults")
    defaults = defaults if isinstance(defaults, dict) else {}
    feedback = defaults.get("feedback_email")
    feedback_enabled = feedback.get("enabled") if isinstance(feedback, dict) else None
    tint = settings.get("tint_color")
    tint_status = _luma_expected_value_status(tint, LUMA_CALENDAR_TINT_COLOR)
    return [
        {"Setting": "Name", "Status": _luma_expected_value_status(settings.get("name"), LUMA_CALENDAR_NAME)},
        {
            "Setting": "Description",
            "Status": _luma_expected_value_status(settings.get("description"), LUMA_CALENDAR_DESCRIPTION),
        },
        {
            "Setting": "Avatar",
            "Status": _luma_expected_value_status(settings.get("avatar_url"), LUMA_CALENDAR_AVATAR_URL),
        },
        {"Setting": "Tint", "Status": tint_status},
        {"Setting": "Cover image", "Status": _luma_presence_status(settings.get("has_cover"))},
        {"Setting": "Social preview", "Status": _luma_presence_status(settings.get("has_social_preview"))},
        {"Setting": "Website", "Status": _luma_expected_value_status(settings.get("website"), LUMA_CALENDAR_WEBSITE)},
        {
            "Setting": "YouTube",
            "Status": _luma_expected_value_status(settings.get("youtube_handle"), LUMA_CALENDAR_YOUTUBE_HANDLE),
        },
        {
            "Setting": "Calendar location",
            "Status": _luma_calendar_location_status(settings.get("has_location")),
        },
        {
            "Setting": "Default visibility",
            "Status": _luma_expected_value_status(
                defaults.get("visibility"), LUMA_CALENDAR_EVENT_DEFAULTS["visibility"]
            ),
        },
        {
            "Setting": "Default guest list",
            "Status": _luma_boolean_status(defaults.get("show_guest_list"), "Visible", "Hidden"),
        },
        {
            "Setting": "Default feedback email",
            "Status": _luma_boolean_status(feedback_enabled, "Enabled", "Disabled"),
        },
        {"Setting": "Display mode", "Status": "❓ Review manually: Auto should honor each attendee's preference"},
    ]


def _luma_expected_value_status(actual: Any, expected: Any) -> str:
    if actual is None:
        return "❓ Not returned"
    icon = REPORT_ICON_POSITIVE if actual == expected else REPORT_ICON_NEGATIVE
    return f"{icon} {actual} (expected {expected})" if actual != expected else f"{icon} {actual}"


def _luma_calendar_location_status(has_location: Any) -> str:
    if has_location is False:
        return f"{REPORT_ICON_POSITIVE} Global calendar"
    if has_location is True:
        return f"{REPORT_ICON_NEGATIVE} Location set (expected global)"
    return "❓ Not returned"


def _format_luma_event_start(value: Any, timezone_name: Any) -> str:
    if not isinstance(value, str):
        return "(not set)"
    start_at = parse_utc_timestamp(value)
    if start_at is None:
        return value
    try:
        zone = ZoneInfo(timezone_name) if isinstance(timezone_name, str) and timezone_name else dt.UTC
    except (ValueError, ZoneInfoNotFoundError):
        zone = dt.UTC
    return start_at.astimezone(zone).strftime("%a %d %b %Y, %H:%M %Z")


def _luma_guest_report_rows(report: dict[str, Any]) -> list[ReportRow]:
    if report.get("status") != "available":
        message = f"Unavailable: {report.get('reason', 'Luma calendar data is unavailable.')}"
        fields = (
            "Event",
            "Event ID",
            "Starts",
            "Guest records",
            "With attribution",
            "Attribution keys",
            "UTM value counts",
        )
        return [{field: message for field in fields}]
    guests = report.get("guest_attribution")
    guests = guests if isinstance(guests, dict) else {}
    summaries = guests.get("event_summaries")
    summaries = summaries if isinstance(summaries, list) else []
    rows: list[ReportRow] = []
    fields = (
        "Event",
        "Event ID",
        "Starts",
        "Guest records",
        "With attribution",
        "Attribution keys",
        "UTM value counts",
    )
    for event in summaries:
        if not isinstance(event, dict):
            continue
        name_value = event.get("name")
        name = name_value if isinstance(name_value, str) else "(untitled event)"
        url = event.get("url")
        event_cell: str = name
        if isinstance(url, str):
            parsed = urlparse(url)
            if parsed.scheme == "https" and parsed.hostname:
                event_cell = ReportLink(name, url)
        key_counts = event.get("attribution_param_key_counts")
        key_counts = key_counts if isinstance(key_counts, dict) else {}
        key_cells = [f"{key}: {count}" for key, count in sorted(key_counts.items())]
        value_counts = event.get("attribution_value_counts")
        value_counts = value_counts if isinstance(value_counts, dict) else {}
        value_cells = [
            f"{field}={value}: {count}"
            for field, values in sorted(value_counts.items())
            if isinstance(values, dict)
            for value, count in sorted(values.items())
        ]
        rows.append(
            {
                "Event": event_cell,
                "Event ID": str(event.get("event_id") or "(not returned)"),
                "Starts": _format_luma_event_start(event.get("start_at"), event.get("timezone")),
                "Guest records": str(event.get("guest_records_scanned", 0)),
                "With attribution": str(event.get("guests_with_attribution_params", 0)),
                "Attribution keys": key_cells or ["None"],
                "UTM value counts": value_cells or ["None"],
            }
        )
    if not rows:
        rows.append({field: "No managed-event guest records returned." for field in fields})
    return rows


def report_sections(report: dict[str, Any]) -> list[ReportSection]:
    """Build the Luma tables included in the combined community report."""
    return [
        ReportSection(
            "Luma contact record growth and cumulative total",
            "luma-contact-growth",
            ["Month (UTC)", "Records created", "Cumulative current records"],
            _luma_contact_growth_rows(report),
            description=(
                "Monthly records with a valid created_at value in the current Luma People list. "
                "Cumulative counts describe this current-list cohort, not net growth or follower history."
            ),
        ),
        ReportSection(
            "Luma calendar events",
            "luma-calendar-events",
            list(_LUMA_EVENT_REPORT_FIELDS),
            _luma_event_report_rows(report),
            description=(
                "Events listed on the Ansible Community calendar. Access=manage indicates events managed by this "
                "calendar; access=view indicates events listed here but managed elsewhere. Location status checks "
                "that in-person events have a public, geocoded venue. Theme and tint are read from the public Luma "
                "event page; unavailable page data is marked for manual review."
            ),
        ),
        ReportSection(
            "Luma calendar setup",
            "luma-calendar-setup",
            ["Setting", "Status"],
            _luma_calendar_setup_rows(report),
            description=(
                "API-visible calendar defaults and image presence. Event pages are also fetched to check their "
                "theme and tint. Display mode is not exposed by the API and needs a manual check; keep it on Auto "
                "to honor attendee preferences."
            ),
        ),
        ReportSection(
            "Luma managed-event guest aggregates",
            "luma-managed-event-guests",
            [
                "Event",
                "Event ID",
                "Starts",
                "Guest records",
                "With attribution",
                "Attribution keys",
                "UTM value counts",
            ],
            _luma_guest_report_rows(report),
            description=(
                "Guest aggregates include only events confirmed with access=manage. Guest names, email addresses, "
                "registration answers, and click IDs are excluded. UTM values are standard aggregate counts."
            ),
        ),
    ]
