#!/usr/bin/env python3
"""Safely inspect documented, read-only Luma API data shapes and availability."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from tools.common.ansible_events_lib import (
    LUMA_API_BASE_URL,
    LUMA_CALENDAR_URL,
    LUMA_MAX_PAGES,
    ApiError,
    LumaApiClient,
    iter_luma_pages,
    luma_coordinate_is_valid,
    luma_event_page_appearance,
    luma_calendar_ids,
    nested_dicts,
)
from tools.common.reporting import parse_utc_timestamp

OPENAPI_URL = f"{LUMA_API_BASE_URL}/openapi.json"
DEFAULT_CALENDAR_URL = LUMA_CALENDAR_URL
UTM_REPORT_FIELDS = ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content")
SAFE_GET_PATHS = frozenset(
    {
        "/v1/api-keys/get-self",
        "/v1/entities/lookup",
        "/v1/calendars/get",
        "/v1/calendars/events/list",
        "/v1/calendars/contacts/list",
        "/v1/events/guests/list",
        "/v1/webhooks/list",
    }
)
logger = logging.getLogger("luma_discovery")


class DiscoveryError(RuntimeError):
    """A sanitized Luma API discovery failure."""


class ReadOnlyLumaClient:
    """A paced GET-only client with bounded retries and sanitized errors."""

    def __init__(self, api_key: str | None) -> None:
        self.api_key = api_key
        self.client = LumaApiClient(api_key)

    @property
    def latest_rate_limit_headers(self) -> dict[str, str]:
        return self.client.latest_rate_limit_headers

    @property
    def request_count(self) -> int:
        return self.client.request_count

    def get(self, path_or_url: str, *, params: Any = None, authenticated: bool = True) -> dict[str, Any]:
        """Make a GET request, waiting between calls and retrying only transient failures."""
        if path_or_url.startswith("/") and path_or_url not in SAFE_GET_PATHS:
            raise DiscoveryError(f"Refusing to call a path outside the read-only allowlist: {path_or_url}")
        url = path_or_url if path_or_url.startswith("https://") else f"{LUMA_API_BASE_URL}{path_or_url}"
        if urlparse(url).hostname not in {"public-api.luma.com"}:
            raise DiscoveryError("Refusing to request a URL outside public-api.luma.com")
        try:
            response = self.client.request("GET", url, params=params, authenticated=authenticated)
        except ApiError as exc:
            raise DiscoveryError(str(exc)) from None
        if response.status_code != 200:
            raise DiscoveryError(f"Luma GET failed with HTTP {response.status_code}; response details suppressed")
        try:
            data = response.json()
        except ValueError:
            raise DiscoveryError("Luma GET returned invalid JSON") from None
        if not isinstance(data, dict):
            raise DiscoveryError("Luma GET returned non-object JSON")
        return data


def _entries(response: dict[str, Any], resource: str) -> list[dict[str, Any]]:
    """Extract flat list entries and merge a nested resource wrapper if present."""
    rows = response.get("entries")
    if not isinstance(rows, list):
        raise DiscoveryError(f"Luma {resource} response has no entries list (fields: {', '.join(sorted(response))})")
    output: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        nested = row.get(resource.removesuffix("s"))
        merged = dict(row)
        if isinstance(nested, dict):
            merged.update(nested)
        output.append(merged)
    return output


def _paginate(
    client: ReadOnlyLumaClient,
    path: str,
    *,
    params: list[tuple[str, Any]] | None = None,
    resource: str,
    page_limit: int = LUMA_MAX_PAGES,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Fetch all cursor pages and reject repeated or missing continuation cursors."""
    items: list[dict[str, Any]] = []
    fields: set[str] = set()
    base_params = list(params or [])
    try:
        pages = iter_luma_pages(
            lambda request_params: client.get(path, params=request_params),
            base_params,
            resource=resource,
            page_limit=page_limit,
        )
        for response in pages:
            page = _entries(response, resource)
            items.extend(page)
            for entry in page:
                fields.update(entry)
    except ApiError as exc:
        raise DiscoveryError(str(exc)) from None
    return items, fields


def _operation_catalog(spec: dict[str, Any]) -> list[dict[str, str]]:
    """Summarize documented operations without calling them."""
    operations: list[dict[str, str]] = []
    paths = spec.get("paths")
    if not isinstance(paths, dict):
        raise DiscoveryError("Luma OpenAPI spec has no paths object")
    for path, path_item in sorted(paths.items()):
        if not isinstance(path_item, dict):
            continue
        for method, operation in sorted(path_item.items()):
            if method.lower() not in {"get", "post", "put", "patch", "delete"} or not isinstance(operation, dict):
                continue
            operations.append(
                {
                    "method": method.upper(),
                    "path": str(path),
                    "summary": str(operation.get("summary") or operation.get("operationId") or ""),
                }
            )
    return operations


def _event_id(event: dict[str, Any]) -> str | None:
    for key in ("id", "event_id", "api_id"):
        value = event.get(key)
        if isinstance(value, str) and value.startswith("evt-"):
            return value
    return None


def _public_summary(items: list[dict[str, Any]], fields: set[str], resource: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"record_count": len(items), "field_names": sorted(fields)}
    if resource == "contacts":
        monthly_created: Counter[str] = Counter()
        for item in items:
            created = parse_utc_timestamp(item.get("created_at"))
            if created:
                monthly_created[created.strftime("%Y-%m")] += 1
        summary["contact_created_month_counts"] = dict(sorted(monthly_created.items()))
        summary["contacts_without_valid_created_at_count"] = len(items) - sum(monthly_created.values())
        summary["note"] = (
            "Created-at counts are grouped by month from the contacts currently returned; they can include "
            "imports and event registrants, may omit deleted or removed historical contacts, and are not a "
            "verified follower-growth time series. Historical growth requires periodic snapshots."
        )
    elif resource == "events":
        access_values = [item.get("access") if isinstance(item.get("access"), str) else "(missing)" for item in items]
        platform_values: list[str] = []
        for item in items:
            value = item.get("platform")
            platform_values.append(value if isinstance(value, str) else "(missing)")
        summary["access_counts"] = dict(sorted(Counter(access_values).items()))
        summary["access_by_platform"] = {
            platform: dict(
                sorted(
                    Counter(
                        item.get("access") if isinstance(item.get("access"), str) else "(missing)"
                        for item in items
                        if (item.get("platform") if isinstance(item.get("platform"), str) else "(missing)") == platform
                    ).items()
                )
            )
            for platform in sorted(set(platform_values))
        }
        summary["platform_counts"] = dict(sorted(Counter(platform_values).items()))
        summary["inbound_listed_elsewhere_count"] = sum(item.get("access") == "view" for item in items)
        summary["managed_event_count"] = sum(item.get("access") == "manage" for item in items)
        summary["events_without_access_value_count"] = sum(not isinstance(item.get("access"), str) for item in items)
        summary["event_references"] = [
            {
                "event_id": _event_id(item),
                "name": item.get("name"),
                "start_at": item.get("start_at"),
                "timezone": item.get("timezone"),
                "platform": item.get("platform"),
                "access": item.get("access") if isinstance(item.get("access"), str) else "(missing)",
                "url": item.get("url"),
                # Keep the report useful without exposing venue addresses or coordinates.
                "location_type": item.get("location_type"),
                "location_visibility": item.get("location_visibility"),
                "has_map_pin": luma_coordinate_is_valid(item.get("coordinate")) if "coordinate" in item else None,
                "has_cover": bool(item.get("cover_url")) if "cover_url" in item else None,
                "visibility": item.get("visibility"),
                "registration_open": item.get("registration_open") if "registration_open" in item else None,
                "show_guest_list": item.get("show_guest_list") if "show_guest_list" in item else None,
                "feedback_enabled": (
                    item.get("feedback_email", {}).get("enabled")
                    if isinstance(item.get("feedback_email"), dict)
                    else None
                ),
            }
            for item in items
        ]
        summary["note"] = (
            "access=view means an event is listed on this calendar but managed elsewhere; "
            "it does not count other calendars containing Ansible events. Events without an access value "
            "are unclassified and are not counted as inbound cross-posts."
        )
    elif resource == "webhooks":
        summary["event_types"] = sorted(
            {
                str(event_type)
                for item in items
                for event_type in item.get("event_types", [])
                if isinstance(event_type, str)
            }
        )
    return summary


def _search_contact_value(contacts: list[dict[str, Any]], term: str) -> dict[str, Any]:
    """Search every contact field and return only counts and matching field paths."""
    needle = term.casefold()
    matching_contacts = 0
    matched_field_counts: Counter[str] = Counter()

    def collect_paths(value: Any, path: str, paths: set[str]) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                collect_paths(child, child_path, paths)
        elif isinstance(value, list):
            for child in value:
                collect_paths(child, f"{path}[]", paths)
        elif isinstance(value, str) and needle in value.casefold():
            paths.add(path)

    for contact in contacts:
        paths: set[str] = set()
        collect_paths(contact, "", paths)
        if paths:
            matching_contacts += 1
            matched_field_counts.update(paths)
    return {
        "matching_contact_count": matching_contacts,
        "matching_field_path_counts": dict(sorted(matched_field_counts.items())),
        "matched_values_printed": False,
    }


def _guest_attribution_summary(
    client: ReadOnlyLumaClient,
    events: list[dict[str, Any]],
    selected_ids: set[str],
    *,
    include_utm_value_counts: bool = False,
) -> dict[str, Any]:
    """Summarize UTM field availability for selected managed events without showing guest data."""
    event_by_id = {_event_id(event): event for event in events if _event_id(event)}
    unknown = selected_ids - event_by_id.keys()
    if unknown:
        raise DiscoveryError(
            "Guest inspection event ID(s) are not in this calendar's managed event inventory: "
            + ", ".join(sorted(unknown))
        )

    total_guests = 0
    guests_with_attribution = 0
    attribution_key_counts: Counter[str] = Counter()
    attribution_value_counts: dict[str, Counter[str]] = {field: Counter() for field in UTM_REPORT_FIELDS}
    scanned_events = 0
    skipped_events: list[dict[str, str]] = []
    event_summaries: list[dict[str, Any]] = []
    for event_id in sorted(selected_ids):
        event = event_by_id[event_id]
        if event.get("access") != "manage":
            reason = f"not confirmed as managed (access={event.get('access', '(missing)')})"
            logger.warning("Skipping guest inspection for event %s: %s", event_id, reason)
            skipped_events.append({"event_id": event_id, "reason": reason})
            continue
        guests, _ = _paginate(
            client,
            "/v1/events/guests/list",
            params=[("event_id", event_id)],
            resource="guests",
        )
        scanned_events += 1
        total_guests += len(guests)
        event_key_counts: Counter[str] = Counter()
        event_value_counts: dict[str, Counter[str]] = {field: Counter() for field in UTM_REPORT_FIELDS}
        event_guests_with_attribution = 0
        for guest in guests:
            attribution = guest.get("attribution_params")
            if isinstance(attribution, dict) and attribution:
                guests_with_attribution += 1
                attribution_key_counts.update(str(key) for key in attribution)
                event_guests_with_attribution += 1
                event_key_counts.update(str(key) for key in attribution)
                if include_utm_value_counts:
                    for field in UTM_REPORT_FIELDS:
                        value = attribution.get(field)
                        if isinstance(value, str) and value:
                            attribution_value_counts[field][value] += 1
                            event_value_counts[field][value] += 1
        event_summaries.append(
            {
                "event_id": event_id,
                "name": event.get("name"),
                "start_at": event.get("start_at"),
                "timezone": event.get("timezone"),
                "url": event.get("url"),
                "guest_records_scanned": len(guests),
                "guests_with_attribution_params": event_guests_with_attribution,
                "attribution_param_key_counts": dict(sorted(event_key_counts.items())),
                **(
                    {
                        "attribution_value_counts": {
                            field: dict(sorted(counts.items()))
                            for field, counts in event_value_counts.items()
                            if counts
                        }
                    }
                    if include_utm_value_counts
                    else {}
                ),
            }
        )
    result = {
        "events_scanned": scanned_events,
        "events_skipped": skipped_events,
        "event_summaries": event_summaries,
        "guest_records_scanned": total_guests,
        "guests_with_attribution_params": guests_with_attribution,
        "attribution_param_key_counts": dict(sorted(attribution_key_counts.items())),
        "note": "Guest names, emails, answers, click IDs, and ticket data are never printed or saved.",
    }
    if include_utm_value_counts:
        result["attribution_value_counts"] = {
            field: dict(sorted(counts.items())) for field, counts in attribution_value_counts.items() if counts
        }
        result["note"] = (
            "Only aggregate counts for utm_source, utm_medium, utm_campaign, utm_term, and utm_content are shown. "
            "Guest names, emails, answers, click IDs, and ticket data are never printed or saved."
        )
    return result


def discover(
    *,
    api_key: str | None,
    calendar_url: str,
    include_contacts: bool,
    contact_search_terms: list[str],
    guest_event_ids: set[str],
    include_report_aggregates: bool = False,
) -> dict[str, Any]:
    """Inspect safe Luma GET endpoints and return aggregate data for the requested report mode."""
    client = ReadOnlyLumaClient(api_key)
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "read-only discovery; no API writes are made",
    }
    if not include_report_aggregates:
        spec = client.get(OPENAPI_URL, authenticated=False)
        operations = _operation_catalog(spec)
        report["api_spec"] = {
            "url": OPENAPI_URL,
            "operation_count": len(operations),
            "operations": operations,
        }
    if not api_key:
        report["api_probe"] = "skipped: LUMA_API_KEY is not set"
        report["request_count"] = client.request_count
        return report

    identity = client.get("/v1/api-keys/get-self")
    lookup = client.get("/v1/entities/lookup", params={"slug": calendar_url})
    key_calendar_id = min(luma_calendar_ids(identity), default=None)
    target_calendar_id = min(luma_calendar_ids(lookup), default=None)
    scope_matches = bool(key_calendar_id and key_calendar_id == target_calendar_id)
    report["key_scope"] = {
        "response_fields": sorted({key for item in nested_dicts(identity) for key in item}),
        "calendar_id": key_calendar_id,
    }
    report["target_calendar"] = {
        "url": calendar_url,
        "lookup_fields": sorted({key for item in nested_dicts(lookup) for key in item}),
        "calendar_id": target_calendar_id,
        "key_matches_calendar": scope_matches,
    }
    if not scope_matches:
        report["api_probe"] = "stopped: API key scope does not match the requested calendar"
        report["request_count"] = client.request_count
        return report

    event_params = [("platforms", "luma"), ("platforms", "external"), ("access", "manage"), ("access", "view")]
    events, event_fields = _paginate(client, "/v1/calendars/events/list", params=event_params, resource="events")
    report["calendar_events"] = _public_summary(events, event_fields, "events")
    report["calendar_events"]["sample_event_field_names"] = sorted({key for event in events[:3] for key in event})
    references = report["calendar_events"].get("event_references", [])
    for reference in references:
        if not isinstance(reference, dict) or reference.get("platform") != "luma":
            continue
        url = reference.get("url")
        appearance = luma_event_page_appearance(url) if isinstance(url, str) else None
        reference["page_theme"] = appearance.get("theme") if appearance else None
        reference["page_tint_color"] = appearance.get("tint_color") if appearance else None

    try:
        calendar_response = client.get("/v1/calendars/get")
        nested_calendar = calendar_response.get("calendar")
        calendar = nested_calendar if isinstance(nested_calendar, dict) else calendar_response
        report["calendar_settings"] = {
            "name": calendar.get("name"),
            "description": calendar.get("description"),
            "tint_color": calendar.get("tint_color"),
            "avatar_url": calendar.get("avatar_url"),
            "has_avatar": bool(calendar.get("avatar_url")) if "avatar_url" in calendar else None,
            "has_cover": bool(calendar.get("cover_image_url")) if "cover_image_url" in calendar else None,
            "has_social_preview": bool(calendar.get("social_image_url")) if "social_image_url" in calendar else None,
            "website": calendar.get("website"),
            "youtube_handle": calendar.get("youtube_handle"),
            "has_location": bool(calendar.get("location")) if "location" in calendar else None,
            "event_defaults": (
                calendar.get("event_defaults") if isinstance(calendar.get("event_defaults"), dict) else {}
            ),
        }
    except DiscoveryError as exc:
        report["calendar_settings"] = {"status": "unavailable", "reason": str(exc)}

    if include_contacts or contact_search_terms or include_report_aggregates:
        contacts, contact_fields = _paginate(client, "/v1/calendars/contacts/list", resource="contacts")
        if include_contacts or include_report_aggregates:
            report["calendar_contacts"] = _public_summary(contacts, contact_fields, "contacts")
        if contact_search_terms:
            report["contact_value_searches"] = [
                _search_contact_value(contacts, term) for term in dict.fromkeys(contact_search_terms)
            ]
    else:
        report["calendar_contacts"] = "skipped; pass --include-contacts to count and inspect aggregate field names"

    if not include_report_aggregates:
        try:
            webhooks, webhook_fields = _paginate(client, "/v1/webhooks/list", resource="webhooks")
            report["configured_webhooks"] = _public_summary(webhooks, webhook_fields, "webhooks")
        except DiscoveryError as exc:
            report["configured_webhooks"] = {"status": "unavailable", "reason": str(exc)}

    if include_report_aggregates:
        selected_guest_event_ids = {
            event_id
            for event in events
            if event.get("access") == "manage"
            if (event_id := _event_id(event)) is not None
        }
        report["guest_attribution_scope"] = "all calendar events with access=manage and a Luma event ID"
    else:
        selected_guest_event_ids = guest_event_ids

    if selected_guest_event_ids:
        report["guest_attribution"] = _guest_attribution_summary(
            client, events, selected_guest_event_ids, include_utm_value_counts=include_report_aggregates
        )
    else:
        report["guest_attribution"] = (
            "skipped; pass --guest-event-id EVT_ID to inspect aggregate attribution key availability"
        )
    report["request_count"] = client.request_count
    report["latest_rate_limit_headers"] = client.latest_rate_limit_headers
    return report


def main() -> int:
    """Run the read-only API inspection command and print its JSON summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--calendar-url", default=DEFAULT_CALENDAR_URL, help="Calendar URL to verify against the API key"
    )
    parser.add_argument(
        "--include-contacts",
        action="store_true",
        help="Page through contacts; only aggregate counts and field names are output",
    )
    parser.add_argument(
        "--search-contact-value",
        action="append",
        default=[],
        metavar="TEXT",
        help="Search all contact fields; output only matching record counts and field paths, never values",
    )
    parser.add_argument(
        "--guest-event-id",
        action="append",
        default=[],
        metavar="EVT_ID",
        help="Inspect UTM field availability for this managed event; repeat for multiple events",
    )
    parser.add_argument(
        "--include-report-aggregates",
        action="store_true",
        help="Collect contact totals and aggregate guest data for the combined community audit",
    )
    parser.add_argument(
        "--catalog-only", action="store_true", help="Fetch the public OpenAPI catalog without an API key"
    )
    args = parser.parse_args()
    if args.catalog_only and args.include_report_aggregates:
        parser.error("--include-report-aggregates requires LUMA_API_KEY")
    api_key = None if args.catalog_only else os.environ.get("LUMA_API_KEY")
    if not args.catalog_only and not api_key:
        parser.error("Set LUMA_API_KEY or pass --catalog-only")
    try:
        report = discover(
            api_key=api_key,
            calendar_url=args.calendar_url,
            include_contacts=args.include_contacts,
            contact_search_terms=args.search_contact_value,
            guest_event_ids=set(args.guest_event_id),
            include_report_aggregates=args.include_report_aggregates,
        )
    except DiscoveryError as exc:
        logger.error("Discovery failed: %s", exc)
        return 1
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
    raise SystemExit(main())
