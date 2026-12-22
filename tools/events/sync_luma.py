#!/usr/bin/env python3
"""Review and synchronize Ansible Forum Events topics to the Luma calendar."""

from __future__ import annotations

import argparse
import difflib
import html
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from textwrap import wrap
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tools.common.ansible_events_lib import (
    DISCOURSE_API_KEY,
    DISCOURSE_MAX_PAGES,
    DISCOURSE_PARENT_CATEGORY_ID,
    DISCOURSE_URL,
    LUMA_CALENDAR_URL,
    LumaApiClient,
    ApiError,
    discourse_categories,
    discourse_opening_post_raw as _opening_post_raw,
    discourse_req,
    discourse_topic_is_public,
    get_city,
    luma_calendar_ids,
    iter_luma_pages,
    logger,
    nested_dicts,
    safe_discourse_url,
)

LUMA_API_KEY = os.environ.get("LUMA_API_KEY")
LUMA_CLIENT = LumaApiClient(LUMA_API_KEY)

EXCLUDED_TOPIC_TITLE = "Announcing Our Official Code Freeze Schedule & Process"
EVENTS_CATEGORY_SLUG = "events"
AGE_WINDOW = timedelta(days=30)
LUMA_API_KEY_SELF_PATH = "/v1/api-keys/get-self"
LUMA_ENTITY_LOOKUP_PATH = "/v1/entities/lookup"
LUMA_CALENDAR_EVENTS_PATH = "/v1/calendars/events/list"
LUMA_EVENT_DETAILS_PATH = "/v1/events/get"
LUMA_EVENT_CREATE_PATH = "/v1/events/create"
LUMA_EVENT_UPDATE_PATH = "/v1/events/update"
LUMA_EVENT_PLATFORMS = ("luma", "external")
LUMA_EVENT_ACCESS_LEVELS = ("manage", "view")
FOOTER_START = "<!-- luma-sync:start -->"
FOOTER_END = "<!-- luma-sync:end -->"
RECURRENCE_RE = re.compile(
    r"\b(?:recurr(?:ing|ence)|every\s+(?:(?:\d+\s+)?(?:days?|weeks?|months?|years?)|"
    r"(?:first|second|third|fourth|last)\s+\w+day|\w+day)|monthly|weekly|daily|annual(?:ly)?)\b",
    re.IGNORECASE,
)
EVENT_TAG_RE = re.compile(r"\[event\b(?P<attrs>[^\]]*)\]", re.IGNORECASE)
EVENT_BLOCK_RE = re.compile(r"\[event\b(?P<attrs>[^\]]*)\].*?\[/event\]", re.IGNORECASE | re.DOTALL)
ATTR_RE = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\]]+))")
DATE_IN_TEXT_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
VENUE_RE = re.compile(r"(?im)^\s*(?:\*\*)?venue\s*:(?:\*\*)?\s*(?P<venue>.+?)\s*$")
DESCRIPTION_URL_RE = re.compile(r"https?://[^\s)]+", re.IGNORECASE)
PRETIX_RSVP_LINK_RE = re.compile(r"\[RSVP via Pretix\]\((https://[^)\s]+)\)", re.IGNORECASE)


@dataclass(slots=True)
class ForumEvent:
    """A source Forum topic and the event details the sync can safely use."""

    topic_id: int
    post_id: int
    title: str
    event_type: str
    url: str
    raw: str
    start_at: datetime | None
    end_at: datetime | None
    timezone: str | None
    location: str | None
    recurring: bool
    can_edit: bool | None
    pretix_url: str | None = None
    luma_url: str | None = None
    luma_event_id: str | None = None
    existing_luma: dict[str, Any] | None = None
    outside_window: bool = False
    age_override_action: str | None = None
    location_json: dict[str, Any] | None = None
    source_managed: bool = False
    forum_is_public: bool | None = None
    luma_is_public: bool | None = None
    forum_category_id: int | None = None
    source_error: str | None = None
    action: str = ""
    reason: str = ""


def safe_discourse_req(method: str, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call Discourse without exposing response bodies in logs or errors."""
    return discourse_req(method, endpoint, payload, include_response_body=False)


def safe_discourse_text_req(endpoint: str) -> str:
    """Fetch a Forum text endpoint without exposing response bodies in errors."""
    response = discourse_req("GET", endpoint, include_response_body=False, response_format="text")
    if not isinstance(response, str):
        raise ApiError(f"Discourse GET {endpoint} returned an unexpected response type")
    return response


def _embedded_opening_post_raw(topic: dict[str, Any]) -> tuple[int | None, str | None]:
    """Return raw Markdown included in the topic response, when available."""
    post_stream = topic.get("post_stream")
    posts = post_stream.get("posts") if isinstance(post_stream, dict) else None
    opening_post = next(
        (post for post in posts or [] if isinstance(post, dict) and post.get("post_number") == 1),
        None,
    )
    if not isinstance(opening_post, dict):
        return None, None
    post_id = opening_post.get("id")
    raw = opening_post.get("raw")
    return post_id if isinstance(post_id, int) else None, raw if isinstance(raw, str) and raw.strip() else None


def _fetch_opening_post_raw(topic_id: int, topic: dict[str, Any]) -> str:
    """Fetch opening-post Markdown, falling back to the single-post API if /raw is empty."""
    raw_response = safe_discourse_text_req(f"/raw/{topic_id}")
    raw = _opening_post_raw(raw_response)
    if raw.strip():
        return raw

    post_id, embedded_raw = _embedded_opening_post_raw(topic)
    if embedded_raw:
        logger.warning(
            "Forum /raw/%d had no opening-post text; using raw text embedded in the topic response", topic_id
        )
        return embedded_raw
    if post_id is None:
        return raw

    try:
        post = safe_discourse_req("GET", f"/posts/{post_id}.json")
    except ApiError as exc:
        logger.warning("Forum /raw/%d was empty and opening-post fallback failed: %s", topic_id, exc)
        return raw
    post_raw = post.get("raw")
    if isinstance(post_raw, str) and post_raw.strip():
        logger.warning("Forum /raw/%d had no opening-post text; using /posts/%d.json raw text", topic_id, post_id)
        return post_raw
    return raw


def _print_inspected_text(topic_id: int, raw: str) -> None:
    """Print the Forum source text used to build a candidate."""
    print(f"\n--- Forum raw source topic_id={topic_id} ---")
    print(raw)
    print(f"--- End Forum raw source topic_id={topic_id} ---")


def luma_req(
    method: str, endpoint: str, *, params: dict[str, Any] | None = None, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Send a Luma API request with pacing, safe retries, and sanitized errors."""
    method_upper = method.upper()
    try:
        response = LUMA_CLIENT.request(method_upper, endpoint, params=params, payload=payload)
    except ApiError as exc:
        raise ApiError(f"Luma {method_upper} {endpoint} request failed: {exc}") from None
    if response.status_code not in (200, 201, 204):
        raise ApiError(
            f"Luma {method_upper} {endpoint} failed with HTTP {response.status_code}; response details suppressed"
        )
    if not response.content:
        if method_upper == "GET":
            raise ApiError(f"Luma GET {endpoint} returned an empty response")
        return {}
    try:
        data = response.json()
    except ValueError as exc:
        raise ApiError(f"Luma {method_upper} {endpoint} returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ApiError(f"Luma {method_upper} {endpoint} returned non-object JSON")
    return data


def run_preflight(
    *,
    require_forum_edit: bool = True,
    selected_topic_ids: set[int] | None = None,
    require_events_category: bool = True,
    classify_events_category: bool = False,
) -> dict[int, dict[str, Any]]:
    """Check API access, optionally validating only selected Forum topics.

    General sync is scoped to the Events category tree. Forum-first provisioning
    can disable that scope because its source draft may live in any category.
    """
    missing = [
        name for name, value in (("DISCOURSE_API_KEY", DISCOURSE_API_KEY), ("LUMA_API_KEY", LUMA_API_KEY)) if not value
    ]
    if missing:
        raise ApiError(f"Pre-flight failed: missing environment variable(s): {', '.join(missing)}")

    forum_read_mode = "selected_topics" if selected_topic_ids is not None else "category_listing"
    if require_events_category:
        category_scope = f"{DISCOURSE_PARENT_CATEGORY_ID}_and_subcategories"
    elif classify_events_category:
        category_scope = f"any_classified_against_{DISCOURSE_PARENT_CATEGORY_ID}"
    else:
        category_scope = "any"
    logger.info(
        "preflight status=checking service=discourse permission=read category_scope=%s mode=%s selected_topic_count=%s",
        category_scope,
        forum_read_mode,
        len(selected_topic_ids) if selected_topic_ids is not None else "all",
    )
    selected_topics: dict[int, dict[str, Any]] = {}
    if selected_topic_ids is None:
        topics = list_forum_topics()
    else:
        allowed_category_ids: set[int] = set()
        if require_events_category or classify_events_category:
            categories = discourse_categories(root_id=DISCOURSE_PARENT_CATEGORY_ID, include_response_body=False)
            allowed_category_ids = {category["id"] for category in categories if isinstance(category.get("id"), int)}
        for topic_id in sorted(selected_topic_ids):
            topic = safe_discourse_req("GET", f"/t/{topic_id}.json")
            if topic.get("id") != topic_id:
                raise ApiError(f"Selected Forum topic {topic_id} was not returned by Discourse")
            category_id = topic.get("category_id")
            if not isinstance(category_id, int) or isinstance(category_id, bool):
                raise ApiError(f"Selected Forum topic {topic_id} has no valid category ID")
            in_events_category = category_id in allowed_category_ids
            if require_events_category and not in_events_category:
                raise ApiError(
                    f"Selected Forum topic {topic_id} is not in Events category "
                    f"{DISCOURSE_PARENT_CATEGORY_ID} or one of its subcategories"
                )
            if classify_events_category:
                topic["_in_events_category"] = in_events_category
            selected_topics[topic_id] = topic
        topics = list(selected_topics.values())
    logger.info(
        "preflight status=pass service=discourse permission=read category_scope=%s mode=%s topic_count=%d",
        category_scope,
        forum_read_mode,
        len(topics),
    )

    if require_forum_edit:
        editable_posts: list[dict[str, Any]] = []
        if selected_topic_ids is not None:
            for topic in topics:
                posts_stream = topic.get("post_stream")
                posts = posts_stream.get("posts") if isinstance(posts_stream, dict) else None
                first_post = next(
                    (post for post in posts or [] if isinstance(post, dict) and post.get("post_number") == 1),
                    None,
                )
                if (
                    not isinstance(first_post, dict)
                    or not isinstance(first_post.get("id"), int)
                    or first_post.get("can_edit") is not True
                ):
                    topic_id = topic.get("id")
                    raise ApiError(
                        f"Pre-flight failed: Forum API user cannot edit selected topic {topic_id}'s opening post"
                    )
                editable_posts.append(first_post)

        if selected_topic_ids is None:
            for sample in topics:
                topic_id = sample.get("id")
                if not isinstance(topic_id, int):
                    continue
                topic = safe_discourse_req("GET", f"/t/{topic_id}.json")
                posts_stream = topic.get("post_stream")
                posts = posts_stream.get("posts") if isinstance(posts_stream, dict) else None
                first_post = next(
                    (post for post in posts or [] if isinstance(post, dict) and post.get("post_number") == 1),
                    None,
                )
                if (
                    isinstance(first_post, dict)
                    and isinstance(first_post.get("id"), int)
                    and first_post.get("can_edit") is True
                ):
                    editable_posts.append(first_post)
                    break
            if not editable_posts:
                raise ApiError(
                    "Pre-flight failed: Forum API user cannot confirm permission to edit an Events opening post"
                )
        for post in editable_posts:
            logger.info("preflight status=pass service=discourse permission=edit opening_post_id=%s", post["id"])

    logger.info("preflight status=checking service=luma permission=calendar_key")
    identity = luma_req("GET", LUMA_API_KEY_SELF_PATH)
    scope_ids = luma_calendar_ids(identity)
    if not identity or not scope_ids:
        raise ApiError("Pre-flight failed: Luma API key is valid but its calendar scope could not be confirmed")
    expected_calendar = luma_req("GET", LUMA_ENTITY_LOOKUP_PATH, params={"slug": LUMA_CALENDAR_URL})
    expected_ids = luma_calendar_ids(expected_calendar)
    if not expected_ids:
        raise ApiError("Pre-flight failed: could not resolve the Ansible Community Luma calendar ID")
    if not (scope_ids & expected_ids):
        raise ApiError("Pre-flight failed: Luma API key is scoped to a different calendar than Ansible Community")
    logger.info("preflight status=pass service=luma permission=key_scope calendar_url=%s", LUMA_CALENDAR_URL)

    # Calendar API keys grant access to their scoped calendar; listing events checks that scope is usable.
    list_luma_events()
    logger.info("preflight status=pass service=luma permission=event_inventory_read")
    logger.info(
        "preflight status=pass service=luma permission=create_update basis=calendar_scoped_api_key "
        "note=write_permissions_cannot_be_probed_without_mutating_an_event"
    )
    return selected_topics


def list_forum_topics(
    category_id: int = DISCOURSE_PARENT_CATEGORY_ID, category_slug: str = EVENTS_CATEGORY_SLUG
) -> list[dict[str, Any]]:
    """Fetch a category's topics, including descendants, following Discourse pagination."""
    topics: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    endpoint = f"/c/{category_slug}/{category_id}.json"
    seen_pages: set[str] = set()
    page_count = 0
    expected_topic_count: int | None = None
    for _ in range(DISCOURSE_MAX_PAGES):
        page_count += 1
        if endpoint in seen_pages:
            raise ApiError(f"Forum category {category_id} pagination returned a repeated page URL")
        seen_pages.add(endpoint)
        response = safe_discourse_req("GET", endpoint)
        topic_list = response.get("topic_list")
        if not isinstance(topic_list, dict):
            raise ApiError(f"Forum category {category_id} response is missing topic_list")
        rows = topic_list.get("topics")
        if not isinstance(rows, list):
            raise ApiError(f"Forum category {category_id} response is missing topics")
        reported_topic_count = topic_list.get("topic_count")
        if reported_topic_count is not None:
            if (
                not isinstance(reported_topic_count, int)
                or isinstance(reported_topic_count, bool)
                or reported_topic_count < 0
            ):
                raise ApiError(f"Forum category {category_id} response contains an invalid topic count")
            if expected_topic_count is not None and reported_topic_count != expected_topic_count:
                raise ApiError(f"Forum category {category_id} topic count changed during pagination; rerun the sync")
            expected_topic_count = reported_topic_count
        for row in rows:
            if not isinstance(row, dict):
                raise ApiError(f"Forum category {category_id} response contains an invalid topic")
            topic_id = row.get("id")
            if not isinstance(topic_id, int) or isinstance(topic_id, bool) or topic_id < 1:
                raise ApiError(f"Forum category {category_id} response contains a topic without a valid ID")
            if topic_id in seen_ids:
                raise ApiError(f"Forum category {category_id} pages overlap; rerun the sync")
            topics.append(row)
            seen_ids.add(topic_id)
        more_url = topic_list.get("more_topics_url")
        if more_url is None or more_url == "":
            if expected_topic_count is not None and len(topics) != expected_topic_count:
                raise ApiError(
                    f"Forum category {category_id} pagination returned {len(topics)} of {expected_topic_count} topics"
                )
            break
        if not isinstance(more_url, str):
            raise ApiError(f"Forum category {category_id} response contains an invalid next-page URL")
        endpoint = _safe_forum_endpoint(more_url)
    else:
        raise ApiError(
            f"Forum category {category_id} pagination exceeded the safety limit of {DISCOURSE_MAX_PAGES} pages"
        )
    logger.info(
        "pagination service=discourse category_id=%d topic_count=%d pages=%d",
        category_id,
        len(topics),
        page_count,
    )
    return topics


def _safe_forum_endpoint(value: str) -> str:
    """Normalize a Discourse pagination URL and reject any non-Forum host."""
    parsed = urlparse(safe_discourse_url(value))
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


def list_luma_events() -> list[dict[str, Any]]:
    """Fetch the complete Luma calendar event inventory using cursor pagination."""
    events: list[dict[str, Any]] = []
    params = {"platforms": list(LUMA_EVENT_PLATFORMS), "access": list(LUMA_EVENT_ACCESS_LEVELS)}
    page_count = 0
    for response in iter_luma_pages(
        lambda request_params: luma_req("GET", LUMA_CALENDAR_EVENTS_PATH, params=request_params),
        params,
        resource="calendar events",
    ):
        page_count += 1
        events.extend(_luma_event_entries(response))
    logger.info("pagination service=luma endpoint=calendar_events event_count=%d pages=%d", len(events), page_count)
    return events


def _luma_event_entries(response: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate and flatten event list entries, preserving outer metadata."""
    rows = response.get("entries", response.get("events"))
    if not isinstance(rows, list):
        raise ApiError("Luma event list response is missing entries")
    events: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ApiError("Luma event list contains an invalid entry")
        event = {key: value for key, value in row.items() if key != "event"}
        nested_event = row.get("event")
        if isinstance(nested_event, dict):
            event.update(nested_event)
        events.append(event)
    return events


def _event_metadata(topic: dict[str, Any], post: dict[str, Any], raw: str) -> dict[str, Any]:
    """Extract event fields from Discourse Calendar data or the Forum raw event block."""
    metadata: dict[str, Any] = {}
    for source in (topic, post):
        for key in ("event", "calendar_event"):
            event = source.get(key)
            if isinstance(event, dict):
                metadata.update(event)
        custom_fields = source.get("custom_fields")
        if isinstance(custom_fields, dict) and isinstance(custom_fields.get("event"), dict):
            metadata.update(custom_fields["event"])
    block = EVENT_TAG_RE.search(raw)
    if block:
        metadata.update({key: value for key, value in _parse_attrs(block.group("attrs")).items()})
    return metadata


def _parse_attrs(text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for match in ATTR_RE.finditer(text):
        parsed[match.group(1).lower()] = next(value for value in match.groups()[1:] if value is not None)
    return parsed


def _parse_datetime(value: Any, timezone: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip() or not re.search(r"\d{2}:\d{2}", value):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None and timezone:
        try:
            zone = ZoneInfo(timezone)
            first = parsed.replace(tzinfo=zone, fold=0)
            second = parsed.replace(tzinfo=zone, fold=1)
        except (OverflowError, ValueError, ZoneInfoNotFoundError):
            return None
        try:
            round_trip = first.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        except OverflowError:
            return None
        if round_trip != parsed or first.utcoffset() != second.utcoffset():
            return None
        parsed = first
    return parsed


def _topic_event(row: dict[str, Any], topic: dict[str, Any], raw: str) -> ForumEvent | None:
    """Load the opening post and assemble a plan candidate."""
    topic_id = row.get("id")
    if not isinstance(topic_id, int):
        return None
    post_stream = topic.get("post_stream")
    posts = post_stream.get("posts") if isinstance(post_stream, dict) else None
    post = next((item for item in posts or [] if isinstance(item, dict) and item.get("post_number") == 1), None)
    title = str(topic.get("title") or row.get("title") or "(untitled topic)")
    slug = str(topic.get("slug") or row.get("slug") or "")
    url = f"{DISCOURSE_URL}/t/{slug}/{topic_id}" if slug else f"{DISCOURSE_URL}/t/{topic_id}"
    tags = topic.get("tags", row.get("tags", []))
    tag_values: set[str] = set()
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, str):
                tag_values.add(tag.casefold())
            elif isinstance(tag, dict) and isinstance(tag.get("name"), str):
                tag_values.add(tag["name"].casefold())
    recurring = bool(RECURRENCE_RE.search(f"{title}\n{topic.get('fancy_title', '')}"))
    event_type = (
        "recurring"
        if recurring
        else next(
            (kind for kind in ("meetup", "conference", "meeting") if kind in tag_values),
            "virtual event" if "virtual-event" in tag_values else "other",
        )
    )
    if not isinstance(post, dict) or not isinstance(post.get("id"), int):
        return ForumEvent(
            topic_id=topic_id,
            post_id=0,
            title=title,
            event_type=event_type,
            url=url,
            raw="",
            start_at=None,
            end_at=None,
            timezone=None,
            location=None,
            recurring=recurring,
            can_edit=None,
            action="skip",
            reason="opening post unavailable",
        )
    metadata = _event_metadata(topic, post, raw)
    timezone = metadata.get("timezone", metadata.get("time_zone"))
    timezone = timezone.strip() if isinstance(timezone, str) else None
    start = metadata.get("start", metadata.get("start_at", metadata.get("starts_at", metadata.get("start_time"))))
    end = metadata.get("end", metadata.get("end_at", metadata.get("ends_at", metadata.get("end_time"))))
    start_at = _parse_datetime(start, timezone)
    end_at = _parse_datetime(end, timezone)
    source_error = None
    saved_luma_url: str | None = None
    end_provided = end is not None and (not isinstance(end, str) or bool(end.strip()))
    if end_provided and end_at is None:
        source_error = "event end date/time is invalid or falls in a DST gap/fold"
    location_json = metadata.get("geo_address_json")
    if not isinstance(location_json, dict):
        location_json = None
    location = metadata.get("location", metadata.get("geo_address", metadata.get("venue", metadata.get("meeting_url"))))
    location = location.strip() if isinstance(location, str) and location.strip() else None
    if location is None:
        venue = VENUE_RE.search(raw)
        if venue:
            location = venue.group("venue").strip()
    recurring = bool(RECURRENCE_RE.search(f"{title}\n{raw}"))
    if recurring:
        event_type = "recurring"
    source_managed = "<!-- meetup-event-meta:v1 " in raw
    rsvp_match = PRETIX_RSVP_LINK_RE.search(raw)
    pretix_url = rsvp_match.group(1) if rsvp_match else None
    if source_managed:
        try:
            from tools.events.create_event import parse_event_metadata

            metadata = parse_event_metadata(raw)
            city_slug = metadata.get("city")
            city = get_city(city_slug) if isinstance(city_slug, str) else None
            if city is None:
                source_error = "event metadata has an unknown city slug"
            raw_luma_url = metadata.get("luma_url")
            if isinstance(raw_luma_url, str) and raw_luma_url.strip():
                parsed_luma_url = urlparse(raw_luma_url.strip())
                if (
                    parsed_luma_url.scheme != "https"
                    or _normalized_luma_url(raw_luma_url) is None
                    or not parsed_luma_url.path.strip("/")
                    or parsed_luma_url.query
                    or parsed_luma_url.fragment
                ):
                    source_error = source_error or "event metadata has an invalid Luma URL"
                else:
                    saved_luma_url = raw_luma_url.strip()
        except ApiError as exc:
            source_error = str(exc)
    return ForumEvent(
        topic_id=topic_id,
        post_id=post["id"],
        title=title,
        event_type=event_type,
        url=url,
        raw=raw,
        start_at=start_at,
        end_at=end_at,
        timezone=timezone,
        location=location,
        recurring=recurring,
        can_edit=post.get("can_edit") if isinstance(post.get("can_edit"), bool) else None,
        pretix_url=pretix_url,
        location_json=location_json,
        source_managed=source_managed,
        luma_url=saved_luma_url,
        source_error=source_error,
    )


def _forum_link_from_description(event: dict[str, Any]) -> str:
    value = event.get("description_md", event.get("description", ""))
    return value if isinstance(value, str) else ""


def _description_links_topic(event: dict[str, Any], topic_id: int) -> bool:
    description = _forum_link_from_description(event)
    return bool(re.search(rf"https://forum\.ansible\.com/t/(?:[^/\s)]+/)?{topic_id}(?:[/\s)]|$)", description))


def _event_id(event: dict[str, Any]) -> str | None:
    for key in ("api_id", "event_id", "id"):
        value = event.get(key)
        if isinstance(value, str) and value.startswith("evt-"):
            return value
    return None


def _event_url(event: dict[str, Any], event_id: str | None) -> str | None:
    for key in ("url", "event_url"):
        value = event.get(key)
        if isinstance(value, str) and value.startswith("https://"):
            return value
    slug = event.get("slug", event.get("event_slug"))
    if isinstance(slug, str) and slug.strip("/"):
        return f"https://luma.com/{slug.strip('/')}"
    return f"https://luma.com/event/{event_id}" if event_id else None


def _normalized_luma_url(value: Any) -> str | None:
    """Normalize a public Luma URL for comparison with calendar inventory entries."""
    if not isinstance(value, str):
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"luma.com", "www.luma.com", "lu.ma"}:
        return None
    path = parsed.path.rstrip("/")
    return f"luma.com{path}".casefold() if path else None


def _event_matches_url(event: dict[str, Any], url: str) -> bool:
    """Match a Forum backlink to a public URL or slug present in the Luma inventory."""
    expected = _normalized_luma_url(url)
    if expected is None:
        return False
    parsed_url = urlparse(url.strip())
    event_id_match = re.fullmatch(r"/event/(evt-[A-Za-z0-9_-]+)", parsed_url.path.rstrip("/"))
    if event_id_match and _event_id(event) == event_id_match.group(1):
        return True
    for key in ("url", "event_url", "public_url"):
        if _normalized_luma_url(event.get(key)) == expected:
            return True
    slug = event.get("slug", event.get("event_slug"))
    return isinstance(slug, str) and _normalized_luma_url(f"https://luma.com/{slug}") == expected


def _lookup_luma_by_url(url: str, inventory: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve a saved public Luma URL, then restrict the result to our calendar inventory."""
    response = luma_req("GET", LUMA_ENTITY_LOOKUP_PATH, params={"slug": url})
    resolved = next((item for item in nested_dicts(response) if _event_id(item)), None)
    resolved_id = _event_id(resolved) if resolved else None
    if resolved_id is None:
        return None
    return next((event for event in inventory if _event_id(event) == resolved_id), None)


def _linked_luma_url(raw: str) -> str | None:
    block = _footer_content(raw)
    if not block:
        return None
    match = re.search(r"https://luma\.com/[^\s)\]>]+", block)
    return match.group(0) if match else None


def _footer_content(raw: str) -> str:
    start = raw.find(FOOTER_START)
    end = raw.find(FOOTER_END)
    if start < 0 or end < start:
        return ""
    return raw[start + len(FOOTER_START) : end]


def _replace_footer(raw: str, luma_url: str) -> str:
    footer = f"{FOOTER_START}\n\nAlso listed on Luma: [View the event]({luma_url})\n\n{FOOTER_END}"
    start = raw.find(FOOTER_START)
    end = raw.find(FOOTER_END)
    if start >= 0 and end >= start:
        return raw[:start] + footer + raw[end + len(FOOTER_END) :]
    return raw.rstrip() + "\n\n" + footer + "\n"


def _visible_description(raw: str, forum_url: str, pretix_url: str | None = None) -> str:
    text = EVENT_BLOCK_RE.sub("", raw)
    text = EVENT_TAG_RE.sub("", text).strip()
    text = re.sub(r"<!--\s*meetup-event-meta:v1\s+.*?\s*-->", "", text, flags=re.DOTALL).strip()
    text = re.sub(r"!\[([^\]]*)\]\((https?://[^)]+)\)", r"[\1](\2)", text)
    footer_start = text.find(FOOTER_START)
    if footer_start >= 0:
        text = text[:footer_start].rstrip()
    # Luma can flatten Markdown headings in descriptions. Bold every heading line
    # instead so section titles remain visually distinct in the published event.
    text = re.sub(r"(?m)^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", r"**\1**", text)
    rsvp_url = pretix_url
    if rsvp_url is None:
        pretix_match = PRETIX_RSVP_LINK_RE.search(text)
        rsvp_url = pretix_match.group(1) if pretix_match else None
    if rsvp_url:
        event_links = (
            f"**RSVP via Pretix:** [Register for this event]({rsvp_url})  \n"
            f"**Updates and discussion:** [Ansible Forum event post]({forum_url})"
        )
        return f"{event_links}\n\n---\n\n{text}\n\n---\n\n{event_links}"

    raise ApiError("Forum event description cannot be published to Luma without a visible Pretix RSVP link")


def _date_for_window(event: ForumEvent) -> datetime | None:
    if event.start_at:
        return event.start_at.astimezone(UTC)
    match = DATE_IN_TEXT_RE.search(event.title)
    if match:
        try:
            return datetime.fromisoformat(match.group(1)).replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def build_candidates(
    *,
    now: datetime | None = None,
    selected_topic_ids: set[int] | None = None,
    selected_topics: dict[int, dict[str, Any]] | None = None,
    verbose: bool = False,
    allow_private_forum_topics: bool = False,
    luma_is_public: bool | None = None,
) -> list[ForumEvent]:
    """Load Forum topics, Luma inventory, and calculate the proposed action for each."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = now_utc - AGE_WINDOW
    topic_cache = dict(selected_topics or {})
    if selected_topic_ids is None:
        forum_rows = list_forum_topics()
    else:
        for topic_id in sorted(selected_topic_ids - topic_cache.keys()):
            topic_cache[topic_id] = safe_discourse_req("GET", f"/t/{topic_id}.json")
        forum_rows = [topic_cache[topic_id] for topic_id in sorted(selected_topic_ids) if topic_id in topic_cache]
    unique_rows: dict[int, dict[str, Any]] = {row["id"]: row for row in forum_rows if isinstance(row.get("id"), int)}
    forum_rows = list(unique_rows.values())
    luma_events = list_luma_events()
    candidates: list[ForumEvent] = []
    for row in forum_rows:
        title = row.get("title")
        topic_id = row.get("id")
        if not isinstance(topic_id, int):
            continue
        if title == EXCLUDED_TOPIC_TITLE:
            slug = str(row.get("slug") or "")
            candidates.append(
                ForumEvent(
                    topic_id=topic_id,
                    post_id=0,
                    title=str(title),
                    event_type="excluded",
                    url=f"{DISCOURSE_URL}/t/{slug}/{topic_id}" if slug else f"{DISCOURSE_URL}/t/{topic_id}",
                    raw="",
                    start_at=None,
                    end_at=None,
                    timezone=None,
                    location=None,
                    recurring=False,
                    can_edit=False,
                    action="skip",
                    reason="excluded by configured title rule",
                )
            )
            continue
        topic = topic_cache.get(topic_id)
        if topic is None:
            topic = safe_discourse_req("GET", f"/t/{topic_id}.json")
        raw = _fetch_opening_post_raw(topic_id, topic)
        if verbose:
            _print_inspected_text(topic_id, raw)
        candidate = _topic_event(row, topic, raw)
        if candidate is None:
            continue
        category_id = row.get("category_id")
        candidate.forum_category_id = category_id if isinstance(category_id, int) else None
        if not raw.strip():
            candidate.action, candidate.reason = "skip", "opening post content is empty or unavailable"
            candidates.append(candidate)
            continue
        if candidate.source_error:
            candidate.action, candidate.reason = "skip", candidate.source_error
            candidates.append(candidate)
            continue
        if (
            candidate.pretix_url is None
            and not candidate.recurring
            and candidate.timezone is not None
            and _valid_timezone(candidate.timezone)
            and candidate.start_at is not None
            and (candidate.end_at is None or candidate.end_at > candidate.start_at)
            and candidate.can_edit is True
        ):
            candidate.action, candidate.reason = "skip", "Forum post has no visible Pretix RSVP link"
            candidates.append(candidate)
            continue
        candidate.forum_is_public = discourse_topic_is_public(candidate.topic_id) if luma_is_public is None else None
        candidate.luma_is_public = luma_is_public
        if candidate.forum_is_public is not None:
            logger.info(
                "forum public_read topic_id=%d status=%s",
                candidate.topic_id,
                "yes" if candidate.forum_is_public else "no",
            )
        else:
            logger.info("forum public_read topic_id=%d status=not_checked release_signal=category", candidate.topic_id)
        footer_luma_url = _linked_luma_url(candidate.raw)
        if (
            candidate.luma_url
            and footer_luma_url
            and _normalized_luma_url(candidate.luma_url) != _normalized_luma_url(footer_luma_url)
        ):
            candidate.action, candidate.reason = "skip", "Forum Luma metadata and footer identify different events"
            candidates.append(candidate)
            continue
        candidate.luma_url = footer_luma_url or candidate.luma_url
        matches = [item for item in luma_events if _description_links_topic(item, candidate.topic_id)]
        if len(matches) > 1:
            candidate.action, candidate.reason = "skip", "multiple Luma events link to this Forum topic"
            candidates.append(candidate)
            continue
        url_matches = [
            item for item in luma_events if candidate.luma_url and _event_matches_url(item, candidate.luma_url)
        ]
        if len(url_matches) > 1:
            candidate.action, candidate.reason = "skip", "multiple Luma calendar events match the Forum backlink URL"
            candidates.append(candidate)
            continue
        if matches and url_matches and _event_id(matches[0]) != _event_id(url_matches[0]):
            candidate.action, candidate.reason = "skip", "Forum backlink and Luma description identify different events"
            candidates.append(candidate)
            continue
        candidate.existing_luma = matches[0] if matches else (url_matches[0] if url_matches else None)
        if not matches and not candidate.luma_url:
            same_title = [item for item in luma_events if item.get("name") == candidate.title]
            if same_title:
                candidate.action, candidate.reason = (
                    "skip",
                    "same-title Luma event exists without a Forum backlink; review manually",
                )
                candidates.append(candidate)
                continue
        if candidate.existing_luma:
            candidate.luma_event_id = _event_id(candidate.existing_luma)
            candidate.luma_url = candidate.luma_url or _event_url(candidate.existing_luma, candidate.luma_event_id)
        elif candidate.luma_url:
            candidate.existing_luma = _lookup_luma_by_url(candidate.luma_url, luma_events)
            if candidate.existing_luma:
                candidate.luma_event_id = _event_id(candidate.existing_luma)
            else:
                candidate.action, candidate.reason = "skip", "Forum link points to a Luma event that could not be found"
                candidates.append(candidate)
                continue

        if not candidate.forum_is_public and not allow_private_forum_topics and candidate.existing_luma is None:
            candidate.action, candidate.reason = "skip", "Forum topic is not publicly readable yet"
            candidates.append(candidate)
            continue

        event_date = _date_for_window(candidate)
        candidate.outside_window = bool(selected_topic_ids is None and event_date and event_date < cutoff)
        if candidate.recurring:
            candidate.action, candidate.reason = "skip", "recurring during test phase"
        elif candidate.timezone is None:
            candidate.action, candidate.reason = "skip", "missing start date/time or timezone"
        elif not _valid_timezone(candidate.timezone):
            candidate.action, candidate.reason = "skip", "invalid IANA timezone"
        elif candidate.start_at is None:
            candidate.action, candidate.reason = "skip", "missing start date/time or timezone"
        elif candidate.end_at and candidate.end_at <= candidate.start_at:
            candidate.action, candidate.reason = "skip", "event end must be after its start"
        elif candidate.can_edit is not True:
            candidate.action, candidate.reason = "skip", "Forum opening post is not editable by API user"
        elif candidate.existing_luma is None:
            base_action, base_reason = "create", "no linked Luma event found"
            if candidate.outside_window:
                candidate.action, candidate.reason = "skip", "outside date window"
                candidate.age_override_action = base_action
            else:
                candidate.action, candidate.reason = base_action, base_reason
        elif candidate.existing_luma.get("access") == "view":
            candidate.action, candidate.reason = "skip", "Luma event is listed but managed by another calendar"
        elif not candidate.luma_event_id:
            candidate.action, candidate.reason = "skip", "linked Luma event ID is unavailable"
        else:
            candidate.existing_luma = _luma_event_details(candidate.luma_event_id)
            differences = _luma_event_changes(candidate, candidate.existing_luma)
            schedule_changed = any(change.partition(":")[0] in {"Start", "End", "Timezone"} for change in differences)
            visibility_changed = any(change.partition(":")[0] == "Visibility" for change in differences)
            if not differences:
                if not candidate.luma_url:
                    candidate.luma_url = _event_url(candidate.existing_luma, candidate.luma_event_id)
                if not _footer_content(candidate.raw) or _linked_luma_url(candidate.raw) != candidate.luma_url:
                    base_action, base_reason = "link", "Luma details match; Forum backlink footer is missing"
                else:
                    base_action, base_reason = "no-op", "Luma event already matches"
            else:
                changed_fields = ", ".join(change.split(":", 1)[0] for change in differences)
                base_action, base_reason = "update", f"Luma fields differ: {changed_fields}"
            if (
                candidate.outside_window
                and base_action in {"create", "update", "link"}
                and not (base_action == "update" and (schedule_changed or visibility_changed))
            ):
                candidate.action, candidate.reason = "skip", "outside date window"
                candidate.age_override_action = base_action
            else:
                candidate.action, candidate.reason = base_action, base_reason
        candidates.append(candidate)
    for candidate in candidates:
        logger.info(
            "plan action=%s event_type=%s forum_topic_id=%d luma_event_id=%s reason=%s",
            candidate.action,
            candidate.event_type,
            candidate.topic_id,
            candidate.luma_event_id or "none",
            candidate.reason,
        )
    return candidates


def _valid_timezone(value: str) -> bool:
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        return False
    return True


def _short_value(value: Any, *, limit: int = 120) -> str:
    if value is None or value == "":
        return "(not set)"
    text = " ".join(str(value).split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return f"“{text}”"


def _format_event_time(value: datetime | None) -> str:
    return value.isoformat() if value else "(not set)"


def _luma_location_label(event: dict[str, Any]) -> str:
    location = event.get("geo_address_json")
    if isinstance(location, dict):
        address = location.get("address")
        if isinstance(address, str) and address:
            return address
        place_id = location.get("place_id")
        if isinstance(place_id, str) and place_id:
            return f"Google place {place_id}"
        return str(location.get("type") or "in-person location")
    meeting_url = event.get("meeting_url")
    return meeting_url if isinstance(meeting_url, str) and meeting_url else "(not set)"


def _description_display(value: Any) -> str:
    """Render Markdown as stable readable text while retaining absolute link targets."""
    if not isinstance(value, str):
        return ""
    text = html.unescape(value)

    def replace_link(match: re.Match[str]) -> str:
        label, destination = match.group(1), match.group(2).strip()
        parsed = urlparse(destination.strip("<>"))
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            return f"{label} ({_canonical_description_url(destination)})"
        return label

    text = re.sub(r"!?\[([^\]]*)\]\(([^)]*)\)", replace_link, text)
    text = re.sub(r"(?<!\S)(?:(?:-\s*){3,}|(?:_\s*){3,}|(?:\*\s*){3,})(?!\S)", "", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"(?m)^\s{0,3}(?:[-*+]|\d+[.)])\s+", "", text)
    text = re.sub(r"(?m)^\s*>\s?", "", text)
    text = re.sub(r"\*\*(.*?)\*\*|__(.*?)__", lambda match: match.group(1) or match.group(2), text)
    text = re.sub(r"~~(.*?)~~", r"\1", text)
    text = re.sub(r"\x60+([^\x60]+)\x60+", r"\1", text)
    text = re.sub(r"(?<!\*)\*(\S(?:.*?\S)?)\*(?!\*)", r"\1", text)
    text = re.sub(r"(?<!_)_(\S(?:.*?\S)?)_(?!_)", r"\1", text)
    text = re.sub(r"(?<=\s)\*(?=\s+[A-Z])", "", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _canonical_description_url(value: str) -> str:
    """Normalize URL scheme and host while preserving the case-sensitive path."""
    parsed = urlparse(value.strip("<>"))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return value
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}"
    if parsed.query:
        normalized += f"?{parsed.query}"
    if parsed.fragment:
        normalized += f"#{parsed.fragment}"
    return normalized


def _description_comparison_key(value: Any) -> str:
    """Compare prose exactly while normalizing absolute URL scheme and host."""
    display = _description_display(value)
    pieces = DESCRIPTION_URL_RE.split(display)
    urls = DESCRIPTION_URL_RE.findall(display)
    normalized_pieces: list[str] = []
    for index, piece in enumerate(pieces):
        normalized_pieces.append(piece)
        if index < len(urls):
            normalized_pieces.append(_canonical_description_url(urls[index]))
    return "".join(normalized_pieces)


def _description_diff(current: Any, proposed: Any) -> list[str]:
    """Return a compact unified diff of readable description content."""
    current_lines = wrap(_description_display(current), width=100) or ["(empty)"]
    proposed_lines = wrap(_description_display(proposed), width=100) or ["(empty)"]
    diff = list(
        difflib.unified_diff(
            current_lines,
            proposed_lines,
            fromfile="Luma",
            tofile="Forum",
            lineterm="",
            n=1,
        )
    )
    maximum_lines = 40
    if len(diff) > maximum_lines:
        return [*diff[:maximum_lines], "... diff truncated ..."]
    return diff


def _luma_event_changes(source: ForumEvent, target: dict[str, Any]) -> list[str]:
    """Describe each source value that would change the existing Luma event."""
    if source.start_at is None or source.timezone is None:
        return ["Event start date/time or timezone is missing from the Forum post"]
    expected = _create_payload(source)
    changes: list[str] = []
    if target.get("name") != expected["name"]:
        changes.append(f"Title: {_short_value(target.get('name'))} → {_short_value(expected['name'])}")

    target_start = _parse_datetime(target.get("start_at"), source.timezone)
    if target_start is None or target_start.astimezone(UTC) != source.start_at.astimezone(UTC):
        changes.append(f"Start: {_format_event_time(target_start)} → {_format_event_time(source.start_at)}")
    if source.end_at:
        target_end = _parse_datetime(target.get("end_at"), source.timezone)
        if target_end is None or target_end.astimezone(UTC) != source.end_at.astimezone(UTC):
            changes.append(f"End: {_format_event_time(target_end)} → {_format_event_time(source.end_at)}")
    if target.get("timezone") != source.timezone:
        changes.append(f"Timezone: {_short_value(target.get('timezone'))} → {_short_value(source.timezone)}")

    if source.location_json:
        if target.get("geo_address_json") != source.location_json:
            desired_location = {"geo_address_json": source.location_json}
            changes.append(
                f"Location: {_short_value(_luma_location_label(target))} → "
                f"{_short_value(_luma_location_label(desired_location))}"
            )
    elif source.location and source.location.startswith(("https://", "http://")):
        if target.get("meeting_url") != source.location:
            changes.append(f"Location: {_short_value(_luma_location_label(target))} → {_short_value(source.location)}")
    elif source.location and not source.location_json:
        current_location = target.get("geo_address_json")
        if not isinstance(current_location, dict) or current_location.get("address") != source.location:
            changes.append(f"Location: {_short_value(_luma_location_label(target))} → {_short_value(source.location)}")

    current_description = target.get("description_md")
    proposed_description = expected["description_md"]
    if _description_comparison_key(current_description) != _description_comparison_key(proposed_description):
        changes.append("Description: content differs (see readable diff)")
    for key, label in (("visibility", "Visibility"), ("registration_open", "Registration open")):
        if target.get(key) != expected[key]:
            changes.append(f"{label}: {_short_value(target.get(key))} → {_short_value(expected[key])}")
    return changes


def _print_plan(
    candidates: list[ForumEvent], selected: set[int] | None, age_overrides: set[int], *, apply_requested: bool
) -> None:
    cutoff_date = (datetime.now(UTC) - AGE_WINDOW).date().isoformat()
    if selected is None:
        print(f"\nForum → Luma sync plan (age window starts {cutoff_date})")
    else:
        print("\nForum → Luma sync plan (age window bypassed for selected topics)")
    mode = "APPLY REQUESTED — confirmation required" if apply_requested else "PLAN ONLY — no changes will be made"
    print(f"Mode: {mode}")
    for event in candidates:
        action = event.action
        reason = event.reason
        if selected is not None and event.topic_id not in selected:
            action, reason = "not selected", ""
        elif event.topic_id in age_overrides and event.reason == "outside date window" and event.age_override_action:
            action = event.age_override_action
            reason = "selected with age override"
        print(f"\n## {event.topic_id} — {event.title}")
        print(f"Type: {event.event_type}")
        print(f"Action: {action}")
        if event.luma_url:
            print(f"Luma URL: {event.luma_url}")
        if reason:
            print(f"Reason: {reason}")
        if action == "create":
            payload = _create_payload(event)
            print("Would create Luma event with:")
            print(f"  Title: {payload['name']}")
            print(f"  Start: {event.start_at.isoformat() if event.start_at else '(not set)'}")
            if event.end_at:
                print(f"  End: {event.end_at.isoformat()}")
            print(f"  Timezone: {event.timezone}")
            print(f"  Location: {_short_value(_luma_location_label(payload))}")
            print("  Description: Forum post content with a link back to the Forum post")
            print(f"  Visibility: {payload['visibility']}")
            print(f"  Registration open: {payload['registration_open']}")
        elif action == "update" and event.existing_luma:
            changes = _luma_event_changes(event, event.existing_luma)
            print("Would change:")
            for change in changes:
                print(f"  - {change}")
            if any(change.startswith("Description:") for change in changes):
                expected = _create_payload(event)["description_md"]
                print("  Description diff (Luma → Forum; Markdown formatting normalized):")
                for line in _description_diff(event.existing_luma.get("description_md"), expected):
                    print(f"    {line}")
        elif action == "link":
            print(f"Would update Forum opening post {event.post_id} with the Luma event link.")
        elif action == "no-op":
            print("No changes needed.")
    eligible = 0
    for event in candidates:
        selected_for_apply = selected is None or event.topic_id in selected
        age_approved = event.reason != "outside date window" or event.topic_id in age_overrides
        action = event.action in {"create", "update", "link"} or (
            event.action == "skip" and event.topic_id in age_overrides and event.age_override_action is not None
        )
        if selected_for_apply and age_approved and action:
            eligible += 1
    print(f"\nSelected eligible actions: {eligible}")


def _parse_topic_ids(values: list[str] | None) -> set[int] | None:
    if not values:
        return None
    ids: set[int] = set()
    for value in values:
        for part in value.split(","):
            try:
                topic_id = int(part)
            except ValueError as exc:
                raise ApiError(f"Invalid Forum topic ID in --select: {part!r}") from exc
            if topic_id <= 0:
                raise ApiError(f"Invalid Forum topic ID in --select: {part!r}")
            ids.add(topic_id)
    return ids


def _confirm_old_selection(candidates: list[ForumEvent], selected: set[int] | None) -> set[int]:
    if selected is None:
        return set()
    old = {event.topic_id for event in candidates if event.topic_id in selected and event.outside_window}
    if not old:
        return set()
    older = [event for event in candidates if event.topic_id in old]
    print("\nWARNING: selected event(s) are older than the normal 30-day window:")
    now = datetime.now(UTC)
    for event in older:
        event_date = _date_for_window(event)
        age_days = (now - event_date).days if event_date else "unknown"
        print(f"  - {event.title} ({age_days} days old)")
    if any(event.topic_id in old and event.age_override_action is None for event in candidates):
        print("Some selected older topics may still be skipped if required date/time or timezone metadata is missing.")
    if not sys.stdin.isatty():
        logger.warning("Age override requires an interactive terminal; older selected events will remain skipped")
        return set()
    answer = input("Continue with these older selected events? [y/N] ").strip().lower()
    return old if answer == "y" else set()


def _confirm_apply() -> bool:
    if not sys.stdin.isatty():
        raise ApiError("Applying changes requires an interactive terminal; run without --apply for a dry-run plan")
    return input("\nApply the selected plan to Luma and update Forum posts? [y/N] ").strip().lower() == "y"


def _create_payload(event: ForumEvent) -> dict[str, Any]:
    if event.start_at is None or event.timezone is None:
        raise ApiError(f"Forum topic {event.topic_id} has no usable start date/time and timezone")
    payload: dict[str, Any] = {
        "name": event.title,
        "start_at": event.start_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "timezone": event.timezone,
        "description_md": _visible_description(event.raw, event.url, event.pretix_url),
        "visibility": "public"
        if (event.luma_is_public if event.luma_is_public is not None else event.forum_is_public)
        else "private",
        "registration_open": False,
    }
    if event.end_at:
        payload["end_at"] = event.end_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if event.location_json:
        payload["geo_address_json"] = event.location_json
    elif event.location and event.location.startswith(("https://", "http://")):
        payload["meeting_url"] = event.location
    elif event.location:
        payload["geo_address_json"] = {"type": "manual", "address": event.location}
    return payload


def _luma_event_details(event_id: str) -> dict[str, Any]:
    response = luma_req("GET", LUMA_EVENT_DETAILS_PATH, params={"event_id": event_id})
    details = response.get("event")
    return details if isinstance(details, dict) else response


def _apply_one(event: ForumEvent) -> str:
    """Create/update one Luma event and maintain its Forum backlink footer."""
    started = time.monotonic()
    if event.luma_is_public is not None:
        latest_topic = safe_discourse_req("GET", f"/t/{event.topic_id}.json")
        if latest_topic.get("category_id") != event.forum_category_id:
            raise ApiError(f"Forum topic {event.topic_id} category changed after the plan; rebuild the sync plan")
    else:
        if event.forum_is_public is None:
            raise ApiError(f"Forum topic {event.topic_id} has no verified public-read status; rebuild the sync plan")
        if discourse_topic_is_public(event.topic_id) != event.forum_is_public:
            raise ApiError(
                f"Forum topic {event.topic_id} public-read status changed after the plan; rebuild the sync plan"
            )
    if event.action == "create":
        result = luma_req("POST", LUMA_EVENT_CREATE_PATH, payload=_create_payload(event))
        created = result.get("event")
        created_event = created if isinstance(created, dict) else result
        event_id = _event_id(created_event)
        luma_url = _event_url(created_event, event_id)
        if not luma_url:
            raise ApiError(f"Luma create for Forum topic {event.topic_id} succeeded but response lacked an event URL")
        event.luma_event_id = event_id
        event.luma_url = luma_url
    elif event.action == "update" and event.luma_event_id:
        payload = _create_payload(event)
        payload["event_id"] = event.luma_event_id
        luma_req("POST", LUMA_EVENT_UPDATE_PATH, payload=payload)
        event.luma_url = event.luma_url or _event_url(event.existing_luma or {}, event.luma_event_id)
    elif event.action in {"link", "no-op"} and event.luma_url:
        pass
    else:
        raise ApiError(f"Forum topic {event.topic_id} has no safe Luma action")

    if not event.luma_url:
        raise ApiError(f"Luma event for Forum topic {event.topic_id} has no recoverable public URL")
    new_raw = _replace_footer(event.raw, event.luma_url)
    if event.source_managed:
        from tools.events.create_event import update_event_metadata

        new_raw = update_event_metadata(new_raw, luma_url=event.luma_url)
    forum_status = "already contains the current Luma link"
    if new_raw != event.raw:
        safe_discourse_req(
            "PUT",
            f"/posts/{event.post_id}.json",
            {"post": {"raw": new_raw, "edit_reason": "Add or refresh the linked Luma event"}, "bypass_bump": True},
        )
        forum_status = "opening post updated with Luma link"
    logger.info(
        "sync action=%s status=success forum_topic_id=%d luma_event_id=%s "
        "luma_url=%s forum_post_status=%s duration_ms=%d",
        event.action,
        event.topic_id,
        event.luma_event_id or "unknown",
        event.luma_url,
        forum_status,
        int((time.monotonic() - started) * 1000),
    )
    return forum_status


def sync_selected_topic(
    topic_id: int,
    *,
    selected_topics: dict[int, dict[str, Any]] | None = None,
    luma_is_public: bool | None = None,
) -> str:
    """Create or reconcile one Luma event for the Forum-first creation flow."""
    selected = {topic_id}
    topic_cache = selected_topics or run_preflight(selected_topic_ids=selected)
    candidates = build_candidates(
        selected_topic_ids=selected,
        selected_topics=topic_cache,
        allow_private_forum_topics=True,
        luma_is_public=luma_is_public,
    )
    if len(candidates) != 1:
        raise ApiError(f"Forum topic {topic_id} did not produce exactly one Luma candidate")
    event = candidates[0]
    if event.action == "skip":
        raise ApiError(f"Forum topic {topic_id} cannot be synced to Luma: {event.reason}")
    if event.action not in {"create", "update", "link", "no-op"}:
        raise ApiError(f"Forum topic {topic_id} has unsupported Luma action {event.action!r}")
    _apply_one(event)
    if not event.luma_url:
        raise ApiError(f"Luma sync for Forum topic {topic_id} did not return an event URL")
    return event.luma_url


def main() -> None:
    """Run permission preflight, show the plan, and optionally apply selected actions."""
    parser = argparse.ArgumentParser(
        description="Review and sync Forum Events topics to the Ansible Community Luma calendar."
    )
    parser.add_argument("--apply", action="store_true", help="Apply the reviewed plan (otherwise read-only dry run)")
    parser.add_argument(
        "--select",
        nargs="+",
        metavar="TOPIC_ID",
        help="Limit the plan and apply to topic IDs; comma-separated IDs also work",
    )
    parser.add_argument(
        "--preflight-only", action="store_true", help="Check required credentials and API permissions, then exit"
    )
    parser.add_argument("--verbose", action="store_true", help="Print the Forum raw text inspected for each topic")
    args = parser.parse_args()

    selected = _parse_topic_ids(args.select)
    preflight_topics = run_preflight(selected_topic_ids=selected)
    if args.preflight_only:
        print("Pre-flight passed. No sync plan built and no changes made.")
        return

    candidates = build_candidates(selected_topic_ids=selected, selected_topics=preflight_topics, verbose=args.verbose)
    topic_ids = {event.topic_id for event in candidates}
    if selected is not None:
        unknown = selected - topic_ids
        if unknown:
            raise ApiError(
                "Selected topic ID(s) were not found or are not editable event topics: "
                + ", ".join(map(str, sorted(unknown)))
            )
    age_overrides = _confirm_old_selection(candidates, selected)
    _print_plan(candidates, selected, age_overrides, apply_requested=args.apply)
    if not args.apply:
        print("\nDry run complete. No changes made. Use --apply to sync after reviewing the plan.")
        return

    for event in candidates:
        if event.topic_id in age_overrides and event.reason == "outside date window" and event.age_override_action:
            event.action = event.age_override_action
            event.reason = "selected with age override"
    actions = [
        event
        for event in candidates
        if event.action in {"create", "update", "link"} and (selected is None or event.topic_id in selected)
    ]
    if not actions:
        print("\nNo eligible actions. No changes made.")
        return
    if not _confirm_apply():
        print("\nCancelled. No changes made.")
        return

    succeeded = 0
    failed = 0
    for event in actions:
        started = time.monotonic()
        try:
            forum_status = _apply_one(event)
            succeeded += 1
            print(f"  Luma event: {event.luma_url}")
            print(f"  Forum post {event.post_id}: {forum_status}")
        except ApiError as exc:
            failed += 1
            logger.error(
                "sync action=%s status=error forum_topic_id=%d duration_ms=%d error=%s",
                event.action,
                event.topic_id,
                int((time.monotonic() - started) * 1000),
                exc,
            )
            if event.luma_url:
                print(f"  Luma event: {event.luma_url}")
                print(f"  Forum post {event.post_id}: link update not confirmed; inspect before retrying")
    print(f"\nSync finished. Succeeded: {succeeded}; failed: {failed}. Luma events are never deleted by this tool.")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except ApiError as exc:
        logger.error("❌ %s", exc)
        raise SystemExit(1) from exc
