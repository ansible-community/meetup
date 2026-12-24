#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tools.common.ansible_events_lib import (
    ApiError,
    ALL_ORGANISERS_GROUP,
    CODE_OF_CONDUCT_URL,
    CITY_SLUG_RE,
    DEFAULT_ITEM_NAME,
    DEFAULT_QUOTA_NAME,
    DISCOURSE_URL,
    ORGANISER_PERMISSIONS,
    ORGANIZER_SLUG,
    MONTH_SLUGS,
    PRETIX_CHECKOUT_SSO_SETTING,
    PRETIX_DIRECT_CHECKOUT_SETTING,
    PRETIX_DEFAULT_ITEM_SETTINGS,
    PRETIX_MEETUP_EVENT_SETTINGS,
    PRETIX_DISCOURSE_AUTH_PLUGIN,
    PRETIX_URL,
    CITIES,
    TEMPLATE_SLUG,
    check_event_exists,
    discourse_req,
    discourse_opening_post_raw,
    discourse_user_in_group,
    get_city,
    logger,
    pre_flight_checks,
    pretix_list_all,
    pretix_req,
    run_cli,
    safe_discourse_url,
)

EVENT_METADATA_PREFIX = "<!-- meetup-event-meta:v1 "
EVENT_METADATA_SUFFIX = " -->"
FORUM_WELCOME_URL = "https://forum.ansible.com/t/welcome-to-the-ansible-community/5"
FORUM_HELP_URL = "https://forum.ansible.com/c/help/6/none"
FORUM_PROJECT_UPDATES_URL = "https://forum.ansible.com/c/project/7"
FORUM_BULLHORN_URL = "https://forum.ansible.com/c/news/bullhorn/17"
VALIDATION_VALUE_MAX_LENGTH = 240
LUMA_MANUAL_CHECKS = (
    "Per event — location: check the HTML report for a public map pin on in-person events; if flagged, "
    "open Edit Event → Location, select the correct result in Luma's location picker, and leave Restrict "
    "Location to Guests off for public venues.",
    "Per event — display mode: leave it on Auto so each attendee's preference is respected.",
    "Per event — visibility: review the event and links; publish new events manually when ready. "
    "Sync preserves existing visibility.",
    "Per calendar — cover and social preview: the HTML report checks that both images exist; review the "
    "actual artwork in Calendar Settings → Display (cover) and Sharing (social preview).",
    "Per event — artwork: the HTML report checks for a cover image; confirm the Ansible logo is used unless "
    "the event has an approved city-specific logo.",
)
EVENT_BLOCK_RE = re.compile(r"\[event\b(?P<attrs>[^\]]*)\].*?\[/event\]", re.IGNORECASE | re.DOTALL)
EVENT_ATTR_RE = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\]]+))")


def _event_block_attributes(raw: str) -> dict[str, str]:
    blocks = list(EVENT_BLOCK_RE.finditer(raw))
    if len(blocks) != 1:
        raise ApiError("Forum post must contain exactly one Discourse Event block")
    attributes: dict[str, str] = {}
    for match in EVENT_ATTR_RE.finditer(blocks[0].group("attrs")):
        attributes[match.group(1).lower()] = html.unescape(
            next(value for value in match.groups()[1:] if value is not None)
        )
    return attributes


def _forum_topic_id(topic_url: str) -> int:
    """Validate a Forum topic URL and return its numeric topic ID."""
    try:
        normalized = safe_discourse_url(topic_url)
    except ApiError as exc:
        raise ApiError("Forum topic URL must use HTTPS on forum.ansible.com") from exc
    parsed = urlparse(normalized)
    match = re.fullmatch(r"/t/(?:[^/]+/)?(?P<id>[1-9][0-9]*)", parsed.path.rstrip("/"))
    if not match or parsed.query or parsed.fragment:
        raise ApiError("Forum topic URL must identify a topic with /t/{id} or /t/{slug}/{id}")
    return int(match.group("id"))


def _validation_value(value: object) -> str:
    """Format one actual value compactly for a validation failure."""
    if value is None:
        return "(missing)"
    formatted = (" ".join(value.split()) or "(empty)") if isinstance(value, str) else str(value)
    if len(formatted) > VALIDATION_VALUE_MAX_LENGTH:
        formatted = formatted[: VALIDATION_VALUE_MAX_LENGTH - 1].rstrip() + "…"
    return f'"{formatted}"'


def _got_expected(got: object, expected: str, *, reason: str | None = None) -> str:
    """Build multiline validation detail with the actual and required values."""
    lines = [reason] if reason else []
    lines.extend((f"Got: {_validation_value(got)}", f"Expected: {expected}"))
    return "\n".join(lines)


def _print_validation_checks(title: str, checks: list[tuple[str, bool | None, str]]) -> None:
    """Print Forum-source results grouped by outcome."""
    print(f"\n{title}:")
    for status, heading in ((True, "Passed"), (False, "Failed"), (None, "Skipped")):
        matching = [(name, detail) for name, passed, detail in checks if passed is status]
        if matching:
            print(f"  {heading}:")
            for name, detail in matching:
                marker = "PASS" if status is True else "FAIL" if status is False else "SKIP"
                lines = detail.splitlines() or [""]
                print(f"    [{marker}] {name}: {lines[0]}")
                for line in lines[1:]:
                    print(f"      {line}")


def _print_luma_manual_checks() -> None:
    """Print Luma settings that still require an organizer's UI review."""
    print("Manual Luma checks:")
    for check in LUMA_MANUAL_CHECKS:
        print(f"❓ {check}")


def load_forum_event(topic_url: str) -> dict[str, Any]:
    """Read and validate event data and editable metadata from a Forum topic."""
    topic_id = _forum_topic_id(topic_url)
    topic = discourse_req("GET", f"t/{topic_id}.json", include_response_body=False)
    if not isinstance(topic, dict) or topic.get("id") != topic_id:
        raise ApiError("Forum topic response did not match the requested topic")
    checks: list[tuple[str, bool | None, str]] = [("Forum topic URL and topic ID", True, "valid")]

    raw_response = discourse_req("GET", f"raw/{topic_id}", include_response_body=False, response_format="text")
    if not isinstance(raw_response, str):
        raise ApiError("Forum raw topic endpoint returned an unexpected response")
    raw = discourse_opening_post_raw(raw_response)
    try:
        attributes = _event_block_attributes(raw)
    except ApiError as exc:
        block_count = len(EVENT_BLOCK_RE.findall(raw))
        checks.append(
            (
                "Event block",
                False,
                _got_expected(block_count, "exactly one complete Discourse Event block", reason=str(exc)),
            )
        )
        _print_validation_checks("Forum source validation", checks)
        raise
    missing = [key for key in ("name", "start", "end", "timezone") if not attributes.get(key, "").strip()]
    if missing:
        actual = ", ".join(
            f"{key}={_validation_value(attributes.get(key))}" for key in ("name", "start", "end", "timezone")
        )
        detail = _got_expected(
            actual, "non-empty name, start, end, and timezone attributes", reason="missing: " + ", ".join(missing)
        )
        checks.append(("Event block", False, detail))
        _print_validation_checks("Forum source validation", checks)
        raise ApiError("Discourse Event block is missing: " + ", ".join(missing))
    try:
        start = _local_datetime(attributes["start"], "Event start")
        end = _local_datetime(attributes["end"], "Event end")
    except ApiError as exc:
        schedule = f"start={attributes.get('start')!r}, end={attributes.get('end')!r}"
        checks.append(
            (
                "Event block schedule",
                False,
                _got_expected(schedule, "local YYYY-MM-DDTHH:MM date-times without UTC offsets", reason=str(exc)),
            )
        )
        _print_validation_checks("Forum source validation", checks)
        raise
    timezone = attributes["timezone"].strip()
    if end <= start:
        checks.append(
            (
                "Event block schedule",
                False,
                _got_expected(
                    f"start={start}, end={end}",
                    "an end date/time later than the start",
                    reason="end must be later than start",
                ),
            )
        )
        _print_validation_checks("Forum source validation", checks)
        raise ApiError("Event end must be later than its start")
    try:
        _validate_local_schedule(start, end, timezone)
    except ApiError as exc:
        checks.append(
            (
                "Event block timezone",
                False,
                _got_expected(timezone, "a valid IANA timezone with an unambiguous local schedule", reason=str(exc)),
            )
        )
        _print_validation_checks("Forum source validation", checks)
        raise
    checks.append(("Event block name, local schedule, timezone, and DST validity", True, "valid"))
    try:
        metadata = parse_event_metadata(raw)
    except ApiError as exc:
        checks.append(
            (
                "Hidden event metadata",
                False,
                _got_expected(
                    "missing or invalid metadata comment",
                    "one valid meetup-event-meta:v1 JSON comment",
                    reason=str(exc),
                ),
            )
        )
        _print_validation_checks("Forum source validation", checks)
        raise
    failures: list[str] = []
    city_slug = metadata.get("city")
    city = get_city(city_slug) if isinstance(city_slug, str) else None
    if city is None or city not in CITIES:
        checks.append(
            (
                "City slug",
                False,
                _got_expected(
                    city_slug, "a city slug in the registered city list", reason="does not match a registered city"
                ),
            )
        )
        failures.append("City slug")
    else:
        checks.append(("Registered city slug", True, "matches the city registry"))

    capacity = metadata.get("capacity")
    capacity_valid = isinstance(capacity, int) and not isinstance(capacity, bool) and capacity > 0
    if not capacity_valid:
        checks.append(
            (
                "Capacity",
                False,
                _got_expected(capacity, "a positive integer in hidden event metadata"),
            )
        )
        failures.append("Capacity")
    else:
        checks.append(("Positive capacity", True, "hidden metadata contains a positive integer"))

    organiser = metadata.get("organiser")
    organiser_username = (
        organiser if isinstance(organiser, str) and re.fullmatch(r"[a-zA-Z0-9_.-]+", organiser) is not None else None
    )
    if organiser_username is None:
        checks.append(
            (
                "Organizer",
                False,
                _got_expected(organiser, "a valid Forum username in hidden event metadata"),
            )
        )
        failures.append("Organizer")
    required_groups = [
        ("Organizer group", ALL_ORGANISERS_GROUP),
        ("City organizer group", city.organiser_group if city is not None else None),
    ]
    for check_name, group_name in required_groups:
        if organiser_username is None:
            checks.append((check_name, None, "cannot check membership without a valid username"))
            continue
        if group_name is None:
            checks.append((check_name, None, "cannot check membership without a registered city"))
            continue
        try:
            group_valid = discourse_user_in_group(organiser_username, group_name)
        except ApiError:
            checks.append(
                (
                    check_name,
                    False,
                    _got_expected(f"membership lookup failed for @{organiser_username}", f"membership in {group_name}"),
                )
            )
            failures.append(check_name)
        else:
            if group_valid:
                checks.append((check_name, True, f"@{organiser_username} belongs to {group_name}"))
            else:
                checks.append(
                    (
                        check_name,
                        False,
                        _got_expected(
                            f"@{organiser_username} is not a member", f"@{organiser_username} belongs to {group_name}"
                        ),
                    )
                )
                failures.append(check_name)

    post_stream = topic.get("post_stream")
    posts = post_stream.get("posts") if isinstance(post_stream, dict) else None
    opening_post = next(
        (post for post in posts or [] if isinstance(post, dict) and post.get("post_number") == 1),
        None,
    )
    post_id = opening_post.get("id") if isinstance(opening_post, dict) else None
    if not isinstance(post_id, int) or isinstance(post_id, bool):
        checks.append(
            (
                "Opening post",
                False,
                _got_expected(post_id, "a positive integer opening-post ID from the Forum topic response"),
            )
        )
        failures.append("Opening post")
    author_matches = bool(
        isinstance(opening_post, dict)
        and isinstance(organiser, str)
        and re.fullmatch(r"[a-zA-Z0-9_.-]+", organiser) is not None
        and opening_post.get("username") == organiser
    )
    if not author_matches:
        if isinstance(organiser, str) and re.fullmatch(r"[a-zA-Z0-9_.-]+", organiser) is not None:
            author = opening_post.get("username") if isinstance(opening_post, dict) else None
            checks.append(
                (
                    "Opening-post author",
                    False,
                    _got_expected(
                        author, f"the organizer username @{organiser}", reason="does not match hidden metadata"
                    ),
                )
            )
            failures.append("Opening-post author")
        else:
            checks.append(("Opening-post author", None, "cannot compare without a valid organizer username"))
    else:
        checks.append(("Opening-post author", True, "matches the organizer in hidden metadata"))
    if topic.get("title") != attributes["name"].strip():
        checks.append(
            (
                "Forum topic title",
                False,
                _got_expected(
                    topic.get("title"),
                    f"the Event block name {_validation_value(attributes['name'].strip())}",
                    reason="does not match the Event block name",
                ),
            )
        )
        failures.append("Forum topic title")
    else:
        checks.append(("Forum topic title", True, "matches the Event block name"))
    failures.extend(
        validate_forum_event_content(
            raw,
            event_name=attributes["name"].strip(),
            pretix_url=metadata.get("pretix_url"),
            collect_failures=True,
            validation_checks=checks,
        )
        or []
    )
    _print_validation_checks("Forum source validation", checks)
    if failures:
        failed_checks = ", ".join(dict.fromkeys(failures))
        raise ApiError(f"Forum source validation failed for: {failed_checks}. Fix the failed checks above and rerun")
    if city is None or not isinstance(capacity, int) or isinstance(capacity, bool) or not isinstance(organiser, str):
        raise ApiError("Forum source validation did not produce all required values")
    if not isinstance(post_id, int) or isinstance(post_id, bool):
        raise ApiError("Forum source validation did not find a valid opening-post ID")
    slug = topic.get("slug")
    canonical_url = (
        f"{DISCOURSE_URL}/t/{slug}/{topic_id}" if isinstance(slug, str) and slug else f"{DISCOURSE_URL}/t/{topic_id}"
    )
    return {
        "topic_id": topic_id,
        "post_id": post_id,
        "topic": topic,
        "raw": raw,
        "url": canonical_url,
        "attributes": attributes,
        "metadata": metadata,
        "city": city,
        "capacity": capacity,
        "organiser": organiser,
        "name": attributes["name"].strip(),
        "start": start,
        "end": end,
        "timezone": timezone,
    }


def _local_datetime(value: str, label: str) -> datetime:
    """Parse a local date-time without an offset."""
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ApiError(f"{label} must use YYYY-MM-DDTHH:MM format, for example 2030-05-05T18:00") from exc
    if parsed.tzinfo is not None:
        raise ApiError(f"{label} must be local time without a timezone offset")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?", value.strip()):
        raise ApiError(f"{label} must use YYYY-MM-DDTHH:MM local time, for example 2030-05-05T18:00")
    return parsed


def validate_forum_event_content(
    raw: str,
    *,
    event_name: str,
    pretix_url: object,
    collect_failures: bool = False,
    validation_checks: list[tuple[str, bool | None, str]] | None = None,
) -> list[str] | None:
    """Validate reviewed content, optionally returning failures for an aggregate report."""
    checks: list[tuple[str, bool | None, str]] = []
    title = re.search(r"(?m)^## (.+?)\s*$", raw)
    title_matches = bool(title and title.group(1) == event_name)
    checks.append(
        (
            "Post heading",
            title_matches,
            "matches the Event block name"
            if title_matches
            else _got_expected(
                title.group(1) if title else None,
                f"the Event block name {_validation_value(event_name)}",
                reason="heading does not match the Event block name",
            ),
        )
    )

    content_failures: list[str] = []
    section = None
    for marker, heading in (("###", "Call for proposals"), ("##", "Share your story")):
        section = re.search(
            rf"(?ims)^{re.escape(marker)} {re.escape(heading)}\s*$(.*?)(?=^#{{2,3}} |\Z)",
            raw,
        )
        if section is not None:
            break
    content = section.group(1).strip() if section else ""
    minimum_length = 24
    valid = len(content) >= minimum_length and not re.search(
        r"(?i)\b(add(?:ed|ing)?|update(?:d|s|ing)?|tbd|to be confirmed)\b",
        content,
    )
    guidance = (
        "specific content found"
        if valid
        else _got_expected(
            content or None,
            f"reviewed call for proposals content, at least {minimum_length} characters, with no placeholder text",
            reason="replace the empty or placeholder text",
        )
    )
    checks.append(("Call for proposals", valid, guidance))
    if not valid:
        content_failures.append("Call for proposals")

    rsvp_section = re.search(r"(?ims)^#{2,3} RSVP\s*$(.*?)(?=^#{2,3} |\Z)", raw)
    rsvp_content = rsvp_section.group(1) if rsvp_section else ""
    rsvp_link = re.search(r"\[RSVP via Pretix\]\((https://[^)]+)\)", rsvp_content)
    pending_placeholder = "Pretix registration link will be added after review." in rsvp_content
    if isinstance(pretix_url, str) and pretix_url:
        rsvp_valid = bool(rsvp_link and rsvp_link.group(1) == pretix_url)
        rsvp_guidance = (
            "matches the URL in hidden metadata"
            if rsvp_valid
            else _got_expected(
                rsvp_link.group(1) if rsvp_link else None,
                f"the Pretix URL stored in hidden metadata ({pretix_url})",
                reason="visible RSVP link does not match hidden metadata",
            )
        )
    else:
        rsvp_valid = not rsvp_link and pending_placeholder
        rsvp_guidance = (
            "reviewed placeholder is present"
            if rsvp_valid
            else _got_expected(
                rsvp_content.strip() or None,
                "the reviewed placeholder: Pretix registration link will be added after review.",
                reason="no Pretix URL is recorded yet",
            )
        )
    checks.append(("RSVP", rsvp_valid, rsvp_guidance))
    if not rsvp_valid:
        content_failures.append("RSVP")

    if not title_matches:
        content_failures.insert(0, "Post heading")
    failures = list(dict.fromkeys(content_failures))
    if validation_checks is not None:
        validation_checks.extend(checks)
    else:
        _print_validation_checks("Forum post content", checks)
    if failures and not collect_failures:
        failed = ", ".join(failures)
        raise ApiError(f"Forum source validation failed for {failed}; fix the failed checks above and rerun")
    return failures if collect_failures else None


def _valid_iana_timezone(value: str) -> bool:
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        return False
    return True


def _validate_local_schedule(start: datetime, end: datetime, timezone: str) -> None:
    """Reject nonexistent or ambiguous wall times before publishing an event."""
    if not _valid_iana_timezone(timezone):
        raise ApiError(f"Invalid IANA timezone {timezone!r}")
    zone = ZoneInfo(timezone)
    for label, value in (("Start", start), ("End", end)):
        first = value.replace(tzinfo=zone, fold=0)
        second = value.replace(tzinfo=zone, fold=1)
        first_round_trip = first.astimezone(ZoneInfo("UTC")).astimezone(zone).replace(tzinfo=None)
        if first_round_trip != value:
            raise ApiError(f"{label} is a nonexistent local time in {timezone}")
        if first.utcoffset() != second.utcoffset():
            raise ApiError(f"{label} is ambiguous in {timezone}; choose a different local time")


def event_metadata(
    *,
    city: str,
    capacity: int,
    organiser: str,
    pretix_url: str | None = None,
    luma_url: str | None = None,
) -> str:
    """Serialize the editable, non-rendered event operations metadata."""
    return (
        EVENT_METADATA_PREFIX
        + json.dumps(
            {
                "city": city.strip().lower(),
                "capacity": capacity,
                "organiser": organiser,
                "pretix_url": pretix_url,
                "luma_url": luma_url,
            },
            separators=(",", ":"),
        )
        + EVENT_METADATA_SUFFIX
    )


def parse_event_metadata(raw: str) -> dict[str, object]:
    """Read exactly one supported event metadata comment from Forum Markdown."""
    matches = list(
        re.finditer(re.escape(EVENT_METADATA_PREFIX) + r"(?P<data>.*?)" + re.escape(EVENT_METADATA_SUFFIX), raw)
    )
    if len(matches) != 1:
        raise ApiError("Forum post must contain exactly one meetup-event-meta:v1 metadata comment")
    try:
        metadata = json.loads(
            matches[0].group("data"),
            object_pairs_hook=lambda pairs: _unique_json_object(pairs),
        )
    except json.JSONDecodeError as exc:
        raise ApiError("Forum event metadata is not valid JSON") from exc
    if not isinstance(metadata, dict):
        raise ApiError("Forum event metadata must be a JSON object")
    city = metadata.get("city")
    if isinstance(city, str):
        metadata["city"] = city.strip().lower()
    return metadata


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys in editable event metadata instead of guessing."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ApiError(f"Forum event metadata contains duplicate key {key!r}")
        result[key] = value
    return result


def update_event_metadata(raw: str, **changes: object) -> str:
    """Replace selected values in the single event metadata comment."""
    metadata = parse_event_metadata(raw)
    metadata.update(changes)
    return re.sub(
        re.escape(EVENT_METADATA_PREFIX) + r".*?" + re.escape(EVENT_METADATA_SUFFIX),
        lambda _: EVENT_METADATA_PREFIX + json.dumps(metadata, separators=(",", ":")) + EVENT_METADATA_SUFFIX,
        raw,
        count=1,
    )


def build_forum_draft_markdown(
    *,
    city: str,
    event_name: str,
    start: datetime,
    end: datetime,
    timezone: str,
    capacity: int,
    organiser: str,
    venue: str,
    agenda: str,
    cfp: str,
) -> str:
    """Build raw Forum Markdown from organizer-supplied details."""
    city = city.strip().lower()
    city_info = get_city(city)
    if city_info is None or city_info not in CITIES:
        raise ApiError(f"Unknown city {city!r}; choose a city in the canonical city registry")
    if not event_name.strip() or "\n" in event_name or "\r" in event_name:
        raise ApiError("Event name must be a non-empty single line")
    event_name_attr = html.escape(event_name, quote=True)
    event_block = (
        f'[event start="{start:%Y-%m-%dT%H:%M:%S}" end="{end:%Y-%m-%dT%H:%M:%S}" '
        f'timezone="{timezone}" minimal="true" name="{event_name_attr}"]\n[/event]'
    )
    return f"""{event_block}

{event_metadata(city=city, capacity=capacity, organiser=organiser)}

---

## {event_name}

Join the Ansible community in {city_info.city} to learn from practical examples, ask questions, and meet local automation practitioners. People at different experience levels are welcome; check the agenda below for the level and any prerequisites for each session.

Looking for another meetup? [Browse upcoming Ansible Community events in the Forum](https://forum.ansible.com/c/events/8).

**Venue:** {venue or "To be announced"}

### Agenda

{agenda or "The agenda is in progress. We’ll add confirmed sessions and timings here."}

<!--
Add a timed run of show. Example:
- 18:00 Doors open and welcome
- 18:15 First session and questions
- 19:00 Break
- 19:15 Second session and questions
- 20:00 Informal discussion and close

For every confirmed talk or workshop, copy this example and replace the prompts:
### {{Practical session title}} — {{Speaker name}}
**Speaker bio:** {{short bio approved by the speaker; role and organisation are optional}}
**Forum account:** {{@username or public profile link, if the speaker wants to share it}}
{{What practical problem will this session address?}}
**You’ll learn:** {{two or three concrete takeaways}}
**Who it’s for:** {{audience and experience level}}
**Prerequisites:** {{none, or what attendees should know or bring}}
**Format and duration:** {{talk, demo, workshop; minutes; Q&A}}
-->

### Call for proposals

{cfp or "Have a practical lesson, demo, or question to share for this or a future meetup? Reply with a working title and one sentence about what attendees might learn. Rough ideas are welcome; you do not need a polished abstract. The organiser will help shape the session and follow up here."}

### RSVP

<!-- Pretix registration link will be added after review. -->
<!-- Example after provisioning: **[RSVP via Pretix](https://rsvp.ansible.com/...)** -->
Since January 2026, most Ansible Community events have moved from Meetup Pro to the Ansible Forum for event updates and discussion. Follow the RSVP link to Pretix; if prompted, sign in to your Forum account and Pretix will bring you back to finish reserving your place.

### Accessibility and getting there

For general arrival questions, reply to this topic. For personal accessibility needs, use the private organiser contact link in Questions and discussion below; please keep personal details out of this public topic. We’ll add confirmed entrance and travel information here.
<!-- Add confirmed entrance and travel directions, accessibility information, and the best contact for access questions. Do not guess; say when details will be updated if they are not confirmed yet. -->

### Questions and discussion

Questions about the agenda or getting here? Reply in this topic and we’ll get back to you. Would you like to share your story at this or a future meetup? Reply with a rough idea and we’ll help shape it. For a private question, use the link below; please keep personal details out of public replies.
<!-- organiser message link pending -->

### Slides and resources

Find slides from previous Ansible Community events in the [event slides topic](https://forum.ansible.com/tag/event-slides/440). After this event, we’ll add speaker-approved slides, demos, notes, and recordings here if they’re available. We’ll also reply with context and a question to keep the conversation going.

### Code of Conduct

[Code of Conduct]({CODE_OF_CONDUCT_URL})
"""


def _prompt_value(label: str, default: str | None = None) -> str:
    prompt = f"{label} [{default}]: " if default else f"{label}: "
    value = input(prompt).strip()
    return value or (default or "")


def draft_forum_post(args: argparse.Namespace) -> None:
    """Prompt for event details and print raw Forum Markdown without posting it."""
    if not sys.stdin.isatty():
        raise ApiError("Draft mode requires an interactive terminal")
    organiser = args.organiser or _prompt_value("Organizer's Forum username")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", organiser):
        raise ApiError("Organizer must be a valid Forum username")
    city_slug = (args.city or _prompt_value("City slug (choose a registered city)")).strip().lower()
    city = get_city(city_slug)
    if city is None or not CITY_SLUG_RE.fullmatch(city_slug) or city not in CITIES:
        raise ApiError(f"Unknown city {city_slug!r}; choose a city in the canonical city registry")

    event_name = _prompt_value("Event name", city.event_name)
    start_value = args.date or _prompt_value("Local start date/time (YYYY-MM-DDTHH:MM)")
    start = _local_datetime(start_value, "Start")
    end_default = (start + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    end = _local_datetime(_prompt_value("Local end date/time (YYYY-MM-DDTHH:MM)", end_default), "End")
    timezone = _prompt_value("IANA timezone", city.timezone)
    if end <= start:
        raise ApiError("End date/time must be later than start date/time")
    _validate_local_schedule(start, end, timezone)
    capacity_value = str(args.capacity) if args.capacity is not None else _prompt_value("Capacity")
    try:
        capacity = int(capacity_value)
    except ValueError as exc:
        raise ApiError("Capacity must be a positive integer") from exc
    if capacity <= 0:
        raise ApiError("Capacity must be a positive integer")
    venue = args.venue or _prompt_value("Venue (or 'To be announced')", "To be announced")
    agenda = _prompt_value("Agenda (optional; add speaker blocks in the generated Markdown)")
    cfp = _prompt_value("CFP instructions (optional; can be edited in the Forum post)")
    markdown = build_forum_draft_markdown(
        city=city_slug,
        event_name=event_name,
        start=start,
        end=end,
        timezone=timezone,
        capacity=capacity,
        organiser=organiser,
        venue=venue,
        agenda=agenda,
        cfp=cfp,
    )
    print("\nRaw Forum Markdown (not posted):\n")
    print(markdown)


def _remove_share_sections(raw: str) -> str:
    """Remove obsolete generated social-share sections from an existing post."""
    pattern = r"(?ms)^### (?:Share|Share this event)\s*$.*?(?=^### |^---\s*$|^<!-- luma-sync:start -->\s*$|\Z)"
    cleaned = re.sub(pattern, "", raw)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).rstrip()
    return cleaned + "\n"


def _organiser_message_url(city_slug: str, event_slug: str) -> str:
    """Build the private organiser message link for a provisioned city event."""
    city = get_city(city_slug)
    if city is None or city not in CITIES:
        raise ApiError(f"Unknown city {city_slug!r}; cannot build an organiser message link")
    if not re.fullmatch(r"[a-z0-9-]+", event_slug):
        raise ApiError(f"Invalid Pretix event slug {event_slug!r}; cannot build an organiser message link")
    title = f"{city.city} — Meetup planning"
    body = (
        f"Please add @{city.organiser_group} as a recipient so the local organisers can follow up.\n\n"
        f"I have a private question about access or arrival for {event_slug}. "
        "I will share the details in this message."
    )
    query = urlencode({"groupname": "meetup-admins", "title": title, "body": body})
    return f"{DISCOURSE_URL.rstrip('/')}/new-message?{query}"


def _update_forum_post(*, post_id: int, raw: str, run_as: str, pretix_url: str, luma_url: str | None = None) -> str:
    """Write downstream RSVP and Luma URLs into the source Forum post."""
    metadata_changes: dict[str, object] = {"pretix_url": pretix_url}
    if luma_url is not None:
        metadata_changes["luma_url"] = luma_url
    updated = update_event_metadata(raw, **metadata_changes)
    if "<!-- organiser message link pending -->" in updated:
        city_slug = parse_event_metadata(raw).get("city")
        if not isinstance(city_slug, str):
            raise ApiError("Forum event metadata is missing its city for the organiser message link")
        pretix_path = urlparse(pretix_url).path.rstrip("/")
        event_slug = pretix_path.rsplit("/", maxsplit=1)[-1]
        message_url = _organiser_message_url(city_slug, event_slug)
        updated = re.sub(
            r"(?im)^<!--\s*organiser message link pending\s*-->$",
            f"[Message the organisers privately]({message_url})",
            updated,
        )
    updated = re.sub(
        r"(?im)^Pretix registration link will be added after review\.$",
        f"**[RSVP via Pretix]({pretix_url})**",
        updated,
    )
    updated = re.sub(
        r"(?im)^<!--\s*Pretix registration link will be added after review\.\s*-->$",
        f"**[RSVP via Pretix]({pretix_url})**",
        updated,
    )
    updated = re.sub(r"(?im)^<!--\s*Example after provisioning:.*?-->\s*\n?", "", updated)
    updated = re.sub(r"(?im)^\*\[RSVP link pending\.\.\.\]\*$", f"**[RSVP via Pretix]({pretix_url})**", updated)
    updated = _remove_share_sections(updated)
    if luma_url is not None:
        from tools.events.sync_luma import _replace_footer

        updated = _replace_footer(updated, luma_url)
    if updated != raw:
        discourse_req(
            "PUT",
            f"posts/{post_id}.json",
            {"post": {"raw": updated, "edit_reason": "Add verified event links"}},
            include_response_body=False,
            run_as=run_as,
        )
    return updated


def _pretix_event_matches_forum(topic_url: str) -> list[dict[str, Any]]:
    """Find Pretix events carrying this Forum backlink in their metadata."""
    matches = []
    for event in pretix_list_all("events"):
        metadata = event.get("meta_data")
        if isinstance(metadata, dict) and metadata.get("forum_topic_url") == topic_url:
            matches.append(event)
    return matches


def _preflight_pretix_template() -> None:
    """Require the clone source to keep the attendee checkout flow configured."""
    logger.info(
        "preflight status=checking service=pretix permission=template_checkout_settings template=%s",
        TEMPLATE_SLUG,
    )
    template = pretix_req("GET", f"events/{TEMPLATE_SLUG}")
    if not isinstance(template, dict) or template.get("slug") != TEMPLATE_SLUG:
        raise ApiError(f"Pretix template {TEMPLATE_SLUG!r} could not be verified")
    plugins = template.get("plugins")
    if not isinstance(plugins, list) or PRETIX_DISCOURSE_AUTH_PLUGIN not in plugins:
        raise ApiError(
            f"Pretix template {TEMPLATE_SLUG!r} is missing {PRETIX_DISCOURSE_AUTH_PLUGIN!r}; "
            "run the Pretix environment provisioner before creating events"
        )
    settings = pretix_req("GET", f"events/{TEMPLATE_SLUG}/settings")
    if not isinstance(settings, dict) or settings.get(PRETIX_CHECKOUT_SSO_SETTING) is not True:
        raise ApiError(
            f"Pretix template {TEMPLATE_SLUG!r} does not require Forum SSO checkout; "
            "run the Pretix environment provisioner before creating events"
        )
    if settings.get(PRETIX_DIRECT_CHECKOUT_SETTING) is not True:
        raise ApiError(
            f"Pretix template {TEMPLATE_SLUG!r} does not redirect directly to checkout after adding a product; "
            "run the Pretix environment provisioner before creating events"
        )
    logger.info(
        "preflight status=pass service=pretix permission=template_checkout_settings template=%s",
        TEMPLATE_SLUG,
    )


def _reconcile_pretix_event(source: dict[str, Any], event_slug: str) -> None:
    """Reconcile Forum-owned event fields and checkout SSO on an existing clone."""
    event_timezone = ZoneInfo(source["timezone"])

    def as_aware(value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=event_timezone)

    def utc_timestamp(value: datetime) -> str:
        return as_aware(value).astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")

    def timestamp_matches(actual: Any, expected: datetime) -> bool:
        if not isinstance(actual, str):
            return False
        try:
            parsed = datetime.fromisoformat(actual.replace("Z", "+00:00"))
        except ValueError:
            return False
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=event_timezone)
        return parsed.astimezone(UTC) == as_aware(expected).astimezone(UTC)

    desired_event = {
        "name": {"en": source["name"]},
        "date_from": utc_timestamp(source["start"]),
        "date_to": utc_timestamp(source["end"]),
        "timezone": source["timezone"],
    }
    event = pretix_req("GET", f"events/{event_slug}")
    if not isinstance(event, dict) or event.get("slug") != event_slug:
        raise ApiError(f"Pretix event {event_slug!r} could not be verified before reconciliation")
    plugins = event.get("plugins")
    if not isinstance(plugins, list) or any(not isinstance(plugin, str) for plugin in plugins):
        raise ApiError(f"Pretix event {event_slug!r} returned an invalid plugin list")
    event_changes = {}
    for field, value in desired_event.items():
        if field == "name":
            current_name = event.get("name")
            if not isinstance(current_name, dict) or current_name.get("en") != source["name"]:
                existing_translations = current_name if isinstance(current_name, dict) else {}
                event_changes[field] = {**existing_translations, "en": source["name"]}
        elif field in {"date_from", "date_to"}:
            if not timestamp_matches(event.get(field), source["start"] if field == "date_from" else source["end"]):
                event_changes[field] = value
        elif event.get(field) != value:
            event_changes[field] = value
    if PRETIX_DISCOURSE_AUTH_PLUGIN not in plugins:
        event_changes["plugins"] = sorted({*plugins, PRETIX_DISCOURSE_AUTH_PLUGIN})
    if event_changes:
        logger.info(
            "pretix event reconcile status=updating event_slug=%s fields=%s",
            event_slug,
            ",".join(sorted(event_changes)),
        )
        pretix_req("PATCH", f"events/{event_slug}", event_changes)
        event = pretix_req("GET", f"events/{event_slug}")
        if not isinstance(event, dict):
            raise ApiError(f"Pretix event {event_slug!r} returned invalid data after reconciliation")
        failed_fields = []
        for field in event_changes:
            if field == "name":
                actual_name = event.get("name")
                if not isinstance(actual_name, dict) or actual_name.get("en") != source["name"]:
                    failed_fields.append(f"name.en (expected {source['name']!r}, got {actual_name!r})")
            elif field in {"date_from", "date_to"}:
                expected = source["start"] if field == "date_from" else source["end"]
                if not timestamp_matches(event.get(field), expected):
                    failed_fields.append(f"{field} (expected {desired_event[field]!r}, got {event.get(field)!r})")
            elif field == "plugins":
                actual_plugins = event.get("plugins")
                if not isinstance(actual_plugins, list) or PRETIX_DISCOURSE_AUTH_PLUGIN not in actual_plugins:
                    failed_fields.append(f"plugins (required {PRETIX_DISCOURSE_AUTH_PLUGIN!r}, got {actual_plugins!r})")
            elif event.get(field) != desired_event[field]:
                failed_fields.append(f"{field} (expected {desired_event[field]!r}, got {event.get(field)!r})")
        if failed_fields:
            raise ApiError(f"Pretix event {event_slug!r} did not retain: " + "; ".join(failed_fields))
    else:
        logger.info("pretix event reconcile status=already_current event_slug=%s", event_slug)

    from tools.environment.provision_environment import reconcile_pretix_event_settings

    event_date = source["start"]
    city = source["city"]
    organiser_message_url = _organiser_message_url(city.slug, event_slug)
    success_text = (
        f"Thanks for registering! We’re happy you’re coming. See you at **{source['name']}** on **{event_date.day} "
        f"{event_date.strftime('%B %Y')}**.\n\n"
        f"- **Join in:** [Reply to the event post]({source['url']}). What would you like to learn about Ansible?\n"
        "- **Would you like to speak?** Share an Ansible tip, demo, or short talk for this or a future meetup. "
        "Rough ideas are welcome; reply to the post and we’ll help shape them.\n"
        f"- **Invite others:** [Share the event post]({source['url']}).\n\n"
        f"New to Ansible or a long-time user? You’re welcome. Check the event post for each session’s level and "
        f"prerequisites. For personal access needs, [message the organisers privately]({organiser_message_url}).\n\n"
        "New to the Ansible Forum?\n\n"
        f"- [Read the welcome post]({FORUM_WELCOME_URL})\n"
        f"- [Get help with Ansible]({FORUM_HELP_URL})\n"
        f"- [Follow Ansible project updates]({FORUM_PROJECT_UPDATES_URL})\n"
        f"- [Read the Bullhorn newsletter]({FORUM_BULLHORN_URL})"
    )
    reconcile_pretix_event_settings(
        event_slug,
        {
            **PRETIX_MEETUP_EVENT_SETTINGS,
            PRETIX_CHECKOUT_SSO_SETTING: True,
            "checkout_success_text": {"en": success_text},
        },
    )


def _provision_pretix_from_forum(source: dict[str, Any]) -> str:
    """Create or recover and configure the Pretix event represented by a Forum post."""
    _preflight_pretix_template()
    city = source["city"]
    start: datetime = source["start"]
    end: datetime = source["end"]
    topic_url: str = source["url"]
    event_name: str = source["name"]
    capacity: int = source["capacity"]
    timezone: str = source["timezone"]
    target_slug = f"{city.slug}-{MONTH_SLUGS[start.month - 1]}-{start.year}"

    if not check_event_exists(TEMPLATE_SLUG):
        raise ApiError(f"Pretix template {TEMPLATE_SLUG!r} is unavailable to this API token")
    team_name = city.team_name
    teams = pretix_list_all("teams")
    team = next((row for row in teams if row.get("name") == team_name), None)
    if team is None:
        raise ApiError(f"Pretix team {team_name!r} does not exist; provision the city first")

    matches = _pretix_event_matches_forum(topic_url)
    if len(matches) > 1:
        raise ApiError(f"Multiple Pretix events already link to Forum topic {topic_url}; resolve them manually")
    if matches:
        event = matches[0]
        final_slug = event.get("slug")
        if not isinstance(final_slug, str) or not final_slug:
            raise ApiError("Matching Pretix event does not have a valid slug")
    else:
        if check_event_exists(target_slug):
            raise ApiError(
                f"Pretix slug {target_slug!r} already exists without this Forum backlink; inspect before retrying"
            )
        event = pretix_req(
            "POST",
            f"events?clone_from={TEMPLATE_SLUG}",
            {
                "name": {"en": event_name},
                "slug": target_slug,
                "date_from": start.strftime("%Y-%m-%dT%H:%M:%S"),
                "date_to": end.strftime("%Y-%m-%dT%H:%M:%S"),
                "timezone": timezone,
                "meta_data": {"forum_topic_url": topic_url},
            },
        )
        if not isinstance(event, dict) or not isinstance(event.get("slug"), str):
            raise ApiError("Pretix did not return a valid event after creation")
        final_slug = event["slug"]

    _reconcile_pretix_event(source, final_slug)

    event_url = f"{PRETIX_URL}/{ORGANIZER_SLUG}/{final_slug}/"
    quotas = pretix_list_all(f"events/{final_slug}/quotas")
    if quotas:
        quota_id = quotas[0].get("id")
        if not isinstance(quota_id, int) or isinstance(quota_id, bool):
            raise ApiError(f"Pretix returned an invalid quota ID for {final_slug!r}")
        if quotas[0].get("size") != capacity:
            pretix_req("PATCH", f"events/{final_slug}/quotas/{quota_id}", {"size": capacity})
    else:
        items = pretix_list_all(f"events/{final_slug}/items")
        if items:
            item_id = items[0].get("id")
        else:
            item = pretix_req(
                "POST",
                f"events/{final_slug}/items",
                PRETIX_DEFAULT_ITEM_SETTINGS,
            )
            item_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(item_id, int) or isinstance(item_id, bool):
            raise ApiError(f"Pretix could not provide an admission item for {final_slug!r}")
        pretix_req(
            "POST",
            f"events/{final_slug}/quotas",
            {"name": DEFAULT_QUOTA_NAME, "size": capacity, "items": [item_id]},
        )

    # Explicitly enable ticket generation for the RSVP product, so that the
    # enabled PDF output can include the ticket-secret QR code used at check-in.
    items = pretix_list_all(f"events/{final_slug}/items")
    rsvp_items = [
        item for item in items if isinstance(item.get("name"), dict) and item["name"].get("en") == DEFAULT_ITEM_NAME
    ]
    if len(rsvp_items) != 1:
        raise ApiError(f"Pretix event {final_slug!r} must have exactly one {DEFAULT_ITEM_NAME!r} item")
    item_id = rsvp_items[0].get("id")
    if not isinstance(item_id, int) or isinstance(item_id, bool):
        raise ApiError(f"Pretix event {final_slug!r} RSVP item has an invalid ID")
    from tools.environment.provision_environment import reconcile_pretix_mapping

    reconcile_pretix_mapping(
        f"events/{final_slug}/items/{item_id}",
        f"Pretix event {final_slug} RSVP item",
        PRETIX_DEFAULT_ITEM_SETTINGS,
        rsvp_items[0],
    )

    pretix_req("PATCH", f"events/{final_slug}", {"live": True})

    full_team = pretix_req("GET", f"teams/{team['id']}")
    if not isinstance(full_team, dict):
        raise ApiError(f"Could not read Pretix team {team_name!r}")
    permitted_events = full_team.get("limit_events", [])
    if not isinstance(permitted_events, list):
        raise ApiError(f"Pretix team {team_name!r} returned an invalid event permission list")
    if final_slug not in permitted_events:
        permitted_events.append(final_slug)
    pretix_req(
        "PATCH",
        f"teams/{team['id']}",
        {
            "limit_events": permitted_events,
            "all_event_permissions": False,
            "limit_event_permissions": ORGANISER_PERMISSIONS,
        },
    )
    return event_url


def create_from_forum(topic_url: str, *, apply: bool) -> None:
    """Validate a Forum topic, then provision Pretix and Luma from it."""
    pre_flight_checks(require_discourse=True)
    _preflight_pretix_template()
    source = load_forum_event(topic_url)
    from tools.events.sync_luma import run_preflight

    preflight_topics = run_preflight(
        selected_topic_ids={source["topic_id"]},
        require_events_category=False,
        classify_events_category=True,
    )
    metadata = source["metadata"]
    topic = preflight_topics[source["topic_id"]]
    category_id = topic["category_id"]
    in_events_category = topic["_in_events_category"]
    print("\nForum → Pretix + Luma plan")
    print(f"Forum: {source['url']}")
    print(f"Pretix target: {PRETIX_URL.rstrip('/')}")
    phase = "RELEASED (Events category)" if in_events_category else "DRAFT / TEST (outside Events category)"
    print(f"Forum phase: {phase}")
    print(f"Forum category (info): {category_id} (any category is allowed)")
    logger.info(
        "preflight status=info service=discourse phase=%s topic_id=%d category_id=%s",
        "released" if in_events_category else "draft_or_test",
        source["topic_id"],
        category_id,
    )
    logger.info("preflight status=info service=pretix target=%s", PRETIX_URL.rstrip("/"))
    print(f"Forum topic in Events category tree: {'yes' if in_events_category else 'no'}")
    if not in_events_category:
        print("Release gate: keep the topic outside Events until Pretix and Luma links are reviewed.")
    else:
        print("Release state: this topic is in Events; moving it there may notify Forum users.")
    print(f"City: {source['city'].city}")
    print(f"Event: {source['name']}")
    print(f"When: {source['start']}–{source['end']} {source['timezone']}")
    print(f"Capacity: {source['capacity']}")
    print(f"Pretix URL already recorded: {metadata.get('pretix_url') or '(no)'}")
    print(f"Luma URL already recorded: {metadata.get('luma_url') or '(no)'}")
    print("Pretix checkout: Forum SSO required; attendee name fields required; invoice address disabled")
    print("Luma visibility: private (a human publishes it after reviewing the Forum and Pretix links)")
    print("Luma registration: always closed; RSVP is via Pretix")
    _print_luma_manual_checks()
    if not apply:
        print("Plan only. Review the post, then rerun with --apply.")
        return
    if (
        not sys.stdin.isatty()
        or input("Create/reconcile Pretix and Luma from this Forum post? [y/N] ").strip().lower() != "y"
    ):
        print("Cancelled; no changes made.")
        return

    latest_source = load_forum_event(topic_url)
    if latest_source["raw"] != source["raw"]:
        raise ApiError("Forum post changed after the plan was shown; review it again before provisioning")
    source = latest_source

    pretix_url = _provision_pretix_from_forum(source)
    updated_raw = _update_forum_post(
        post_id=source["post_id"],
        raw=source["raw"],
        run_as=source["organiser"],
        pretix_url=pretix_url,
    )
    source["raw"] = updated_raw
    from tools.events import sync_luma

    luma_url = sync_luma.sync_selected_topic(
        source["topic_id"],
        selected_topics=preflight_topics,
        luma_is_public=in_events_category,
    )
    refreshed_topic = discourse_req("GET", f"t/{source['topic_id']}.json", include_response_body=False)
    refreshed_raw_response = discourse_req(
        "GET", f"raw/{source['topic_id']}", include_response_body=False, response_format="text"
    )
    if not isinstance(refreshed_topic, dict) or not isinstance(refreshed_raw_response, str):
        raise ApiError("Could not re-read the Forum post after Luma creation")
    source["raw"] = discourse_opening_post_raw(refreshed_raw_response)
    _update_forum_post(
        post_id=source["post_id"],
        raw=source["raw"],
        run_as=source["organiser"],
        pretix_url=pretix_url,
        luma_url=luma_url,
    )
    print("\nEvent resources reconciled and Forum post updated.")
    print(f"Pretix: {pretix_url}")
    print(f"Luma: {luma_url}")
    print("Luma registration remains closed. A human controls when the Luma listing becomes public.")


def main() -> None:
    """Print a Forum event draft or provision from a reviewed Forum topic."""
    parser = argparse.ArgumentParser(description="Draft or provision an Ansible Community Forum event.")
    parser.add_argument("--draft", action="store_true", help="Prompt for event details and print Forum Markdown")
    parser.add_argument("--forum-topic", help="Validate and provision from a Forum topic URL")
    parser.add_argument("--apply", action="store_true", help="Apply the reviewed Forum source plan")
    parser.add_argument("--city", help="Registered city slug, e.g. london")
    parser.add_argument("--date", help="Local event start time (e.g., '2026-10-31T18:00:00')")
    parser.add_argument("--capacity", type=int, help="Positive attendee capacity")
    parser.add_argument("--organiser", help="Discourse username of the local organizer")
    parser.add_argument("--venue", help="Venue name or address")
    args = parser.parse_args()

    if args.draft:
        if args.forum_topic or args.apply:
            parser.error("--draft cannot be combined with --forum-topic or --apply")
        draft_forum_post(args)
        return
    if not args.forum_topic:
        parser.error("choose --draft to print a Forum post or --forum-topic to provision from one")
    if any(value is not None for value in (args.organiser, args.city, args.date, args.capacity, args.venue)):
        parser.error("--forum-topic uses the Forum post as input; remove draft-only event-detail options")
    create_from_forum(args.forum_topic, apply=args.apply)


if __name__ == "__main__":
    run_cli(main)
