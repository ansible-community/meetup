"""Shared helpers for private community audit reports."""

from __future__ import annotations

import datetime as dt
import html
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote, urlencode

from tools.common.ansible_events_lib import GROUP_MEMBERS_PAGE_SIZE, ApiError, discourse_req

DATA_EXPLORER_RESULT_LIMIT = 10_000
MEETUP_GROUP_MEMBERSHIP_QUERY_ID = 37
MEETUP_ORGANISER_REVIEW_QUERY_ID = 38
MEETUP_USER_AUDIT_QUERY_ID = 39
MEETUP_USER_AUDIT_COLUMNS = (
    "user_id",
    "username",
    "created_at",
    "last_seen_at",
    "speaker_badge_award_count",
    "organiser_badge_award_count",
    "attendee_badge_award_count",
    "migrated_badge_award_count",
)
MEETUP_USER_AUDIT_BADGE_COUNT_COLUMNS = (
    "speaker_badge_award_count",
    "organiser_badge_award_count",
    "attendee_badge_award_count",
    "migrated_badge_award_count",
)
REPORT_OUTPUT_DIRECTORY = Path("tools/output")
MEETUP_GROUP_SNAPSHOT_PATH = Path("tools/data/meetup-groups.json")
REPORT_ICON_POSITIVE = "✅"
REPORT_ICON_NEGATIVE = "❌"
REPORT_INVITE_STATUS_ACTIVE = f"{REPORT_ICON_POSITIVE} Active (API)"

ReportCell = str | list[str]
ReportRow = dict[str, ReportCell]


class ReportLink(str):
    """A report cell whose text is rendered as a hyperlink."""

    href: str

    def __new__(cls, label: str, href: str) -> ReportLink:
        value = super().__new__(cls, label)
        value.href = href
        return value


@dataclass(frozen=True)
class ReportSection:
    """One independently built report section in a combined HTML document."""

    title: str
    anchor: str
    fieldnames: list[str]
    rows: list[ReportRow]
    description: str = ""


def discourse_get_json(endpoint: str, *, run_as: str | None = None, **params: Any) -> dict[str, Any]:
    """Fetch a Discourse JSON object using the shared retrying API client."""
    query = urlencode(params)
    request_path = f"{endpoint}?{query}" if query else endpoint
    return discourse_req("GET", request_path, run_as=run_as)


def response_records(data: dict[str, Any], key: str, endpoint: str) -> list[dict[str, Any]]:
    """Validate and return object records from a response list."""
    value = data.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ApiError(f"Discourse response from {endpoint} is missing a valid {key} list")
    return value


def run_data_explorer_query(query_id: int, required_columns: Iterable[str]) -> list[dict[str, Any]]:
    """Run a no-parameter Data Explorer query and validate its complete tabular result."""
    endpoint = f"admin/plugins/explorer/queries/{query_id}/run.json"
    result = discourse_req(
        "POST",
        endpoint,
        {"params": "{}", "limit": DATA_EXPLORER_RESULT_LIMIT},
    )
    if result.get("success") is not True or result.get("errors"):
        raise ApiError(f"Discourse Data Explorer query {query_id} failed: {result.get('errors')!r}")

    columns = result.get("columns")
    rows = result.get("rows")
    if not isinstance(columns, list) or any(not isinstance(column, str) for column in columns):
        raise ApiError(f"Discourse Data Explorer query {query_id} returned invalid columns")
    if len(columns) != len(set(columns)):
        raise ApiError(f"Discourse Data Explorer query {query_id} returned duplicate column names")
    if not isinstance(rows, list):
        raise ApiError(f"Discourse Data Explorer query {query_id} returned invalid rows")
    missing_columns = set(required_columns) - set(columns)
    if missing_columns:
        missing_column_list = ", ".join(sorted(missing_columns))
        raise ApiError(f"Discourse Data Explorer query {query_id} is missing required columns: {missing_column_list}")

    result_count = result.get("result_count")
    if not isinstance(result_count, int) or isinstance(result_count, bool) or result_count < len(rows):
        raise ApiError(f"Discourse Data Explorer query {query_id} returned an invalid result count")
    if result_count > len(rows):
        raise ApiError(
            f"Discourse Data Explorer query {query_id} returned {len(rows)} of {result_count} rows; "
            "increase its result limit or paginate the query"
        )

    records: list[dict[str, Any]] = []
    for row_number, row in enumerate(rows, start=1):
        if not isinstance(row, list) or len(row) != len(columns):
            raise ApiError(f"Discourse Data Explorer query {query_id} returned malformed row {row_number}")
        records.append(dict(zip(columns, row, strict=True)))
    return records


def list_discourse_groups() -> list[dict[str, Any]]:
    """Fetch all pages from the Discourse group directory."""
    groups: list[dict[str, Any]] = []
    seen_group_names: set[str] = set()
    expected_total: int | None = None
    page = 0
    while True:
        endpoint = "groups.json"
        data = discourse_get_json(endpoint, page=page)
        batch = response_records(data, "groups", endpoint)
        total = data.get("total_rows_groups")
        if total is not None:
            if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                raise ApiError("Discourse group listing returned an invalid total")
            if expected_total is not None and total != expected_total:
                raise ApiError("Discourse group count changed during pagination; rerun the report")
            expected_total = total
        for group in batch:
            name = group.get("name")
            if not isinstance(name, str) or not name:
                raise ApiError("Discourse group listing contains a group without a name")
            if name.casefold() in seen_group_names:
                raise ApiError("Discourse group pages overlapped; rerun the report")
            seen_group_names.add(name.casefold())
        groups.extend(batch)
        if not batch:
            if expected_total is not None and len(groups) != expected_total:
                raise ApiError(f"Discourse group listing returned {len(groups)} of {expected_total} groups")
            return groups
        if expected_total is not None and len(groups) >= expected_total:
            if len(groups) != expected_total:
                raise ApiError(f"Discourse group listing returned {len(groups)} of {expected_total} groups")
            return groups
        page += 1


def group_member_usernames(group_name: str) -> set[str]:
    """Return every username in a group, following offset pagination."""
    usernames: set[str] = set()
    seen_usernames: set[str] = set()
    offset = 0
    expected_total: int | None = None
    while True:
        endpoint = f"groups/{quote(group_name, safe='')}/members.json"
        data = discourse_get_json(endpoint, offset=offset, limit=GROUP_MEMBERS_PAGE_SIZE)
        batch = response_records(data, "members", endpoint)
        meta = data.get("meta")
        if not isinstance(meta, Mapping):
            raise ApiError(f"Discourse group {group_name!r} response is missing pagination metadata")
        total = meta.get("total")
        page_offset = meta.get("offset")
        page_limit = meta.get("limit")
        if not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise ApiError(f"Discourse group {group_name!r} response has an invalid member count")
        if page_offset != offset or not isinstance(page_limit, int) or isinstance(page_limit, bool) or page_limit < 1:
            raise ApiError(f"Discourse group {group_name!r} response has invalid pagination metadata")
        if expected_total is not None and total != expected_total:
            raise ApiError(f"Discourse group {group_name!r} membership changed during pagination; rerun the report")
        expected_total = total

        page_usernames: list[str] = []
        for member in batch:
            username = member.get("username")
            if not isinstance(username, str) or not username:
                raise ApiError(f"Discourse group {group_name!r} returned a member without a username")
            username_key = username.casefold()
            if username_key in seen_usernames:
                raise ApiError(f"Discourse group {group_name!r} pagination returned duplicate members")
            seen_usernames.add(username_key)
            page_usernames.append(username)
        usernames.update(page_usernames)
        offset += len(batch)
        if offset >= expected_total:
            break
        if not batch:
            raise ApiError(f"Discourse group {group_name!r} pagination ended before all members were read")
    if len(usernames) != expected_total:
        raise ApiError(f"Discourse group {group_name!r} returned {len(usernames)} of {expected_total} members")
    return usernames


def group_members_by_name(group_names: Iterable[str]) -> dict[str, set[str]]:
    """Fetch memberships once per unique group name."""
    return {name: group_member_usernames(name) for name in dict.fromkeys(group_names)}


def group_members_from_rows(membership_rows: list[dict[str, Any]], group_names: Iterable[str]) -> dict[str, set[str]]:
    """Build username sets from a Data Explorer membership result, retaining empty groups."""
    memberships = {name: set() for name in dict.fromkeys(group_names)}
    seen_pairs: set[tuple[int, int]] = set()
    for row in membership_rows:
        group_id = row.get("group_id")
        user_id = row.get("user_id")
        group_name = row.get("group_name")
        username = row.get("username")
        if not isinstance(group_id, int) or isinstance(group_id, bool):
            raise ApiError("Meetup group membership query returned an invalid group ID")
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            raise ApiError("Meetup group membership query returned an invalid user ID")
        if not isinstance(group_name, str) or not group_name:
            raise ApiError("Meetup group membership query returned an invalid group name")
        if not isinstance(username, str) or not username:
            raise ApiError("Meetup group membership query returned a member without a username")
        pair = (group_id, user_id)
        if pair in seen_pairs:
            raise ApiError("Meetup group membership query returned a duplicate group/user pair")
        seen_pairs.add(pair)
        if group_name in memberships:
            memberships[group_name].add(username)
    return memberships


def membership_user_ids_by_username(membership_rows: list[dict[str, Any]]) -> dict[str, int]:
    """Build a stable username-to-user-ID index from Query 37 memberships."""
    user_ids: dict[str, int] = {}
    usernames: dict[int, str] = {}
    for row in membership_rows:
        username = row.get("username")
        user_id = row.get("user_id")
        if not isinstance(username, str) or not username:
            raise ApiError("Meetup group membership query returned a member without a username")
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            raise ApiError("Meetup group membership query returned an invalid user ID")
        previous_id = user_ids.setdefault(username, user_id)
        previous_username = usernames.setdefault(user_id, username)
        if previous_id != user_id or previous_username != username:
            raise ApiError("Meetup group membership query returned inconsistent user identity data")
    return user_ids


def format_utc_timestamp(value: dt.datetime | None) -> str:
    """Render an optional timestamp in the report's ISO 8601 UTC format."""
    if value is None:
        return "Unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_utc_timestamp(value: Any) -> dt.datetime | None:
    """Parse an ISO or Data Explorer UTC timestamp and normalize it to UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    timestamp = value.strip()
    timestamp = f"{timestamp[:-4]}+00:00" if timestamp.endswith(" UTC") else timestamp.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def usernames_for_groups(group_names: Iterable[str], memberships: dict[str, set[str]]) -> set[str]:
    """Return the distinct usernames found in the requested group memberships."""
    return set().union(*(memberships[name] for name in group_names))


def report_output_path(
    prefix: str,
    *,
    now: dt.datetime | None = None,
    output_directory: Path = REPORT_OUTPUT_DIRECTORY,
) -> Path:
    """Return a timestamped HTML report path under the configured output directory."""
    timestamp = (now or dt.datetime.now().astimezone()).astimezone().strftime("%Y%m%d-%H%M%S")
    return output_directory / f"{prefix}-{timestamp}.html"


def _render_cell(value: ReportCell) -> str:
    if isinstance(value, ReportLink):
        return f'<a href="{html.escape(value.href, quote=True)}">{html.escape(value, quote=True)}</a>'
    if isinstance(value, list):
        items = sorted((item for item in value if item), key=str.casefold)
        if not items:
            items = ["None"]
        return "<ul>" + "".join(f"<li>{html.escape(item, quote=True)}</li>" for item in items) + "</ul>"
    return html.escape(value, quote=True)


def _render_anchor_link(anchor: str, label: str) -> str:
    escaped_anchor = html.escape(anchor, quote=True)
    escaped_label = html.escape(label, quote=True)
    return (
        f'<a class="heading-anchor" href="#{escaped_anchor}" '
        f'aria-label="{escaped_label}" title="{escaped_label}">'
        '<svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" '
        'fill="none" stroke="currentColor" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19'
        'a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.82-2.83l8.49-8.48"/>'
        "</svg></a>"
    )


def _render_section(section: ReportSection) -> str:
    anchor = html.escape(section.anchor, quote=True)
    title = html.escape(section.title)
    headers = "".join(f'<th scope="col">{html.escape(field)}</th>' for field in section.fieldnames)
    rows = "\n".join(
        "<tr>" + "".join(f"<td>{_render_cell(row[field])}</td>" for field in section.fieldnames) + "</tr>"
        for row in section.rows
    )
    if not rows:
        rows = f'<tr><td colspan="{len(section.fieldnames)}">No records found.</td></tr>'
    description = (
        f'<p class="section-description">{html.escape(section.description)}</p>' if section.description else ""
    )

    return (
        f'<section aria-labelledby="{anchor}">'
        f'<h2 id="{anchor}">{title}{_render_anchor_link(section.anchor, f"Link to {section.title} heading")}</h2>'
        f"{description}"
        f"<table><thead><tr>{headers}</tr></thead><tbody>{rows}</tbody></table>"
        "</section>"
    )


def render_html_report(
    title: str,
    sections: list[ReportSection],
    *,
    generated_at: dt.datetime,
    overview_html: str = "",
    overview_toc: tuple[str, str] | None = None,
    top_sections: list[ReportSection] | None = None,
    reading_notes: list[str] | None = None,
) -> str:
    """Render report sections with optional overview, reading notes, and top sections."""
    generated_display = generated_at.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    all_sections = [*(top_sections or []), *sections]
    toc_items = (
        [f'<li><a href="#{html.escape(overview_toc[0], quote=True)}">{html.escape(overview_toc[1])}</a></li>']
        if overview_toc
        else []
    )
    toc_items.extend(
        f'<li><a href="#{html.escape(section.anchor, quote=True)}">{html.escape(section.title)}</a></li>'
        for section in all_sections
    )
    toc = "\n".join(toc_items)
    rendered_sections = "\n".join(_render_section(section) for section in sections)
    rendered_top_sections = "\n".join(_render_section(section) for section in (top_sections or []))
    reading_notes_html = (
        '<section class="report-reading-guide" aria-labelledby="report-reading-guide-title">'
        '<h2 id="report-reading-guide-title">How to read this report</h2><ul>'
        + "".join(f"<li>{html.escape(note)}</li>" for note in reading_notes)
        + "</ul></section>"
        if reading_notes
        else ""
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    body {{ color: #202124; font: 16px/1.5 system-ui, sans-serif;
           margin: 2rem auto; max-width: 100rem; padding: 0 1rem; }}
    table {{ border-collapse: collapse; margin: 1rem 0; width: 100%; }}
    th, td {{ border: 1px solid #bbb; padding: .5rem .65rem; text-align: left; vertical-align: top; }}
    th {{ background: #eee; }}
    th button {{ background: none; border: 0; color: inherit; cursor: pointer; font: inherit;
                 font-weight: 700; padding: 0; text-align: left; width: 100%; }}
    th button::after {{ color: #6b7280; content: " ↕"; font-size: .85em; }}
    th button:focus-visible, .table-filter input:focus-visible {{ outline: 2px solid #2563eb; outline-offset: 2px; }}
    th[aria-sort="ascending"] button::after {{ color: inherit; content: " ▲"; }}
    th[aria-sort="descending"] button::after {{ color: inherit; content: " ▼"; }}
    .table-tools {{ align-items: center; display: flex; flex-wrap: wrap; gap: .75rem; margin-top: 1rem; }}
    .table-filter {{ align-items: center; display: flex; gap: .4rem; }}
    .table-filter input {{ font: inherit; max-width: 100%; padding: .3rem .45rem; }}
    .table-count {{ color: #4b5563; font-size: .9rem; }}
    tbody tr[hidden] {{ display: none; }}
    tbody tr:nth-child(even) {{ background: #f8f8f8; }}
    td ul {{ margin: 0; padding-left: 1.25rem; }}
    h1, h2 {{ align-items: center; display: flex; gap: .5rem; }}
    .heading-anchor {{ align-items: center; border-radius: .2rem; color: #4b5563;
                       display: inline-flex; flex: 0 0 auto; justify-content: center;
                       margin-left: .15rem; min-height: 1.75rem; min-width: 1.75rem; }}
    .heading-anchor:hover {{ background: #eef0f2; color: #111827; }}
    .heading-anchor:focus-visible {{ outline: 2px solid #2563eb; outline-offset: 2px; }}
    .report-generated, .section-description {{ color: #4b5563; margin: .25rem 0 1rem; }}
    .report-reading-guide {{ background: #f8f9fa; border: 1px solid #d5d8dc;
                             border-radius: .4rem; margin: 1rem 0 1.5rem; padding: .25rem 1rem; }}
    .report-reading-guide h2 {{ margin-bottom: .35rem; }}
    .report-reading-guide ul {{ margin-top: .25rem; }}
    .progress-overview {{ margin: 1.5rem 0; }}
    .dashboard > .progress-overview > h3 {{ font-size: 1.5em; }}
    .dashboard .progress-graph > h4 {{ font-size: 1.17em; }}
    .metric-grid {{ display: grid; gap: .75rem; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); }}
    .metric-card {{ background: #f8f9fa; border: 1px solid #d5d8dc; border-radius: .5rem; padding: .9rem 1rem; }}
    .metric-label {{ color: #4b5563; font-size: .85rem; margin: 0; }}
    .metric-value {{ font-size: 1.6rem; font-weight: 650; line-height: 1.2; margin: .25rem 0 0; }}
    .metric-breakdown {{ display: grid; gap: .5rem;
                         grid-template-columns: repeat(3, minmax(0, 1fr)); margin-top: .35rem; }}
    .metric-breakdown-item {{ display: flex; flex-direction: column; min-width: 0; }}
    .metric-breakdown-label {{ color: #4b5563; font-size: .85rem; }}
    .metric-breakdown-value {{ font-size: 1.6rem; font-weight: 650; line-height: 1.2; }}
    .metric-note, .graph-note {{ color: #4b5563; font-size: .85rem; margin: .25rem 0 0; }}
    .progress-graph {{ margin-top: 1.5rem; }}
    .graph-controls {{ align-items: center; display: flex; flex-wrap: wrap;
                       gap: .75rem; justify-content: space-between; }}
    .graph-controls label {{ align-items: center; display: flex; gap: .5rem; }}
    .graph-controls select {{ font: inherit; padding: .3rem .45rem; }}
    .graph-controls select:focus-visible {{ outline: 2px solid #2563eb; outline-offset: 2px; }}
    .chart-scroller {{ overflow-x: auto; }}
    .daily-chart {{ display: block; max-width: none; }}
    .daily-chart text {{ fill: #4b5563; font: 12px system-ui, sans-serif; }}
    .daily-chart .grid-line {{ stroke: #d1d5db; stroke-width: 1; }}
    .series-meetup-pro-new {{ fill: #2563eb; }}
    .series-meetup-pro-existing {{ fill: #16a34a; }}
    .series-meetup-pro-unknown {{ fill: #6b7280; }}
    .series-world-map-new {{ fill: url(#world-map-new); }}
    .series-world-map-existing {{ fill: url(#world-map-existing); }}
    .series-world-map-unknown {{ fill: url(#world-map-unknown); }}
    .world-map-hatch {{ fill: none; stroke: #fff; stroke-opacity: .9; stroke-width: 1.25; }}
    .series-cumulative {{ fill: none; pointer-events: none; stroke: #dc2626; stroke-width: 2.5; }}
    .cumulative-axis {{ stroke: #dc2626; stroke-width: 1; }}
    .cumulative-axis-label {{ fill: #dc2626 !important; }}
    .graph-legend {{ display: flex; flex-wrap: wrap; gap: 1rem; list-style: none; margin: .25rem 0; padding: 0; }}
    .graph-legend li {{ align-items: center; display: flex; gap: .4rem; }}
    .legend-toggle {{ align-items: center; background: transparent; border: 0; color: inherit;
                      cursor: pointer; display: flex; font: inherit; gap: .4rem; padding: .2rem .15rem; }}
    .legend-toggle:focus-visible {{ outline: 2px solid #2563eb; outline-offset: 2px; }}
    .legend-toggle[aria-pressed="false"] {{ opacity: .5; text-decoration: line-through; }}
    .legend-swatch {{ border-radius: .15rem; display: inline-block; height: .8rem; width: .8rem; }}
    .legend-swatch.series-meetup-pro-new {{ background-color: #2563eb; }}
    .legend-swatch.series-meetup-pro-existing {{ background-color: #16a34a; }}
    .legend-swatch.series-meetup-pro-unknown {{ background-color: #6b7280; }}
    .legend-swatch.series-world-map-new {{ background-color: #2563eb;
      background-image: repeating-linear-gradient(135deg, #fff 0, #fff 1px, transparent 1px, transparent 4px); }}
    .legend-swatch.series-world-map-existing {{ background-color: #16a34a;
      background-image: repeating-linear-gradient(135deg, #fff 0, #fff 1px, transparent 1px, transparent 4px); }}
    .legend-swatch.series-world-map-unknown {{ background-color: #6b7280;
      background-image: repeating-linear-gradient(135deg, #fff 0, #fff 1px, transparent 1px, transparent 4px); }}
    .legend-swatch.series-cumulative {{ background: transparent; border-radius: 0;
                                        border-top: 2px solid #dc2626; height: 0; width: 1rem; }}
    .chart-tooltip {{ background: #fff; border: 1px solid #9ca3af; border-radius: .35rem;
                      box-shadow: 0 2px 8px #0002; padding: .55rem .7rem; position: fixed;
                      z-index: 10; }}
    .chart-tooltip div {{ align-items: center; display: flex; gap: .45rem; margin-top: .2rem; }}
    .chart-tooltip[hidden] {{ display: none; }}
    .bar-hit-area {{ fill: transparent; pointer-events: all; }}
    @media print {{ body {{ max-width: none; }} a {{ color: inherit; }} }}
  </style>
</head>
<body>
  <h1 id="report-title">{html.escape(title)}</h1>
  <p class="report-generated">Generated {html.escape(generated_display)}</p>
  {overview_html}
  {rendered_top_sections}
  <nav id="table-of-contents" aria-label="Table of contents">
    <h2 id="contents-heading">Contents</h2>
    <ul>{toc}</ul>
  </nav>
  {reading_notes_html}
  {rendered_sections}
  <footer><p>Generated {html.escape(generated_display)}</p></footer>
  <script>
    (() => {{
      const collator = new Intl.Collator(undefined, {{ numeric: true, sensitivity: "base" }});

      document.querySelectorAll("section table").forEach((table) => {{
        const heading = table.closest("section")?.querySelector("h2")?.textContent.trim() || "report";
        const body = table.tBodies[0];
        const headers = Array.from(table.tHead?.rows[0]?.cells || []);
        const rows = Array.from(body?.rows || []);
        if (!body || headers.length === 0 || rows.length === 0 ||
            (rows[0].cells.length === 1 && rows[0].cells[0].hasAttribute("colspan"))) {{
          return;
        }}

        const tools = document.createElement("div");
        tools.className = "table-tools";
        const label = document.createElement("label");
        label.className = "table-filter";
        const input = document.createElement("input");
        input.type = "search";
        input.placeholder = "Filter rows";
        input.setAttribute("aria-label", `Filter ${{heading}} table`);
        label.append("Filter", input);
        const count = document.createElement("span");
        count.className = "table-count";
        count.setAttribute("aria-live", "polite");
        tools.append(label, count);
        table.before(tools);

        const updateFilter = () => {{
          const query = input.value.trim().toLocaleLowerCase();
          let visible = 0;
          rows.forEach((row) => {{
            const matches = row.textContent.toLocaleLowerCase().includes(query);
            row.hidden = !matches;
            visible += Number(matches);
          }});
          count.textContent = `${{visible}} of ${{rows.length}} rows`;
        }};
        input.addEventListener("input", updateFilter);
        updateFilter();

        headers.forEach((header, columnIndex) => {{
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = header.textContent.trim();
          button.setAttribute("aria-label", `Sort by ${{button.textContent}}`);
          header.textContent = "";
          header.append(button);
          header.setAttribute("aria-sort", "none");
          button.addEventListener("click", () => {{
            const ascending = header.getAttribute("aria-sort") !== "ascending";
            headers.forEach((cell) => cell.setAttribute("aria-sort", "none"));
            header.setAttribute("aria-sort", ascending ? "ascending" : "descending");
            const direction = ascending ? 1 : -1;
            rows.sort((left, right) => {{
              const first = left.cells[columnIndex]?.textContent.trim() || "";
              const second = right.cells[columnIndex]?.textContent.trim() || "";
              return direction * collator.compare(first, second);
            }}).forEach((row) => body.append(row));
          }});
        }});
      }});
    }})();
  </script>
</body>
</html>
"""


def write_private_text(content: str, output_path: Path, *, overwrite: bool = False) -> None:
    """Write a private text file, optionally replacing it atomically."""
    output_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if overwrite:
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{output_path.name}.", dir=output_path.parent)
        temporary_path = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as output_file:
                descriptor = -1
                output_file.write(content)
            os.replace(temporary_path, output_path)
        except Exception:
            if descriptor >= 0:
                os.close(descriptor)
            temporary_path.unlink(missing_ok=True)
            raise
        return

    descriptor = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as output_file:
            descriptor = -1
            output_file.write(content)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        output_path.unlink(missing_ok=True)
        raise


def write_private_html(content: str, output_path: Path, *, overwrite: bool = False) -> None:
    """Write a private HTML report, optionally replacing it atomically."""
    write_private_text(content, output_path, overwrite=overwrite)
