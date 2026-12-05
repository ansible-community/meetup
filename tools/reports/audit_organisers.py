#!/usr/bin/env python3
"""Build organiser account and security-review tables for the community report."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from urllib.parse import quote

from tools.common.ansible_events_lib import (
    BADGE_MEETUP_ATTENDEE,
    BADGE_MEETUP_ORGANIZER,
    BADGE_MEETUP_SPEAKER,
    ApiError,
    ORGANIZERS_GROUP_RE,
)
from tools.common.reporting import (
    REPORT_ICON_NEGATIVE,
    REPORT_ICON_POSITIVE,
    ReportRow,
    discourse_get_json as get_json,
    user_badge_awards,
)

SYSTEM_GROUPS = {
    "everyone",
    "admins",
    "moderators",
    "staff",
    *(f"trust_level_{level}" for level in range(5)),
}

FIELDNAMES = [
    "Username",
    "Organiser groups",
    "2FA",
    "Badges (speaker / organiser / attendee)",
    "Account created",
    "Last seen",
    "Other groups",
]

REVIEW_FIELDNAMES = [
    "User ID",
    "Username",
    "Organiser groups",
    "Activated",
    "Staged",
    "Suspended at",
    "Suspended until",
    "Currently suspended",
    "Silenced until",
    "Currently silenced",
    "2FA",
    "Review reasons",
]

MEMBERSHIP_COLUMNS = (
    "group_id",
    "group_name",
    "user_id",
    "username",
    "active",
    "staged",
    "suspended_at",
    "suspended_till",
    "silenced_till",
    "is_currently_suspended",
    "is_currently_silenced",
)
REVIEW_COLUMNS = (
    "user_id",
    "username",
    "organiser_group_names",
    "active",
    "staged",
    "suspended_at",
    "suspended_till",
    "silenced_till",
    "is_currently_suspended",
    "is_currently_silenced",
    "second_factor_enabled",
    "review_reasons",
)


def _user_id(value: Any, context: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ApiError(f"{context} returned an invalid user ID")
    return value


def organizer_memberships(membership_rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Map each organiser user ID to its username and all matching organiser groups."""
    organisers: dict[int, dict[str, Any]] = {}
    seen_pairs: set[tuple[int, int]] = set()
    for row in membership_rows:
        group_name = row.get("group_name")
        if not isinstance(group_name, str) or not ORGANIZERS_GROUP_RE.fullmatch(group_name):
            continue
        user_id = _user_id(row.get("user_id"), "Meetup group membership query")
        group_id = row.get("group_id")
        if not isinstance(group_id, int) or isinstance(group_id, bool):
            raise ApiError("Meetup group membership query returned an invalid group ID")
        username = row.get("username")
        if not isinstance(username, str) or not username:
            raise ApiError("Meetup group membership query returned a member without a username")
        pair = (group_id, user_id)
        if pair in seen_pairs:
            raise ApiError("Meetup group membership query returned a duplicate group/user pair")
        seen_pairs.add(pair)
        organiser = organisers.setdefault(user_id, {"username": username, "groups": set()})
        if organiser["username"] != username:
            raise ApiError(f"Meetup group membership query returned inconsistent usernames for user ID {user_id}")
        organiser["groups"].add(group_name)
    return organisers


def other_group_memberships(membership_rows: list[dict[str, Any]], organiser_user_ids: set[int]) -> dict[int, set[str]]:
    """Map organiser users to their other non-system group names from query 37."""
    memberships: dict[int, set[str]] = defaultdict(set)
    for row in membership_rows:
        user_id = row.get("user_id")
        group_name = row.get("group_name")
        if (
            not isinstance(user_id, int)
            or isinstance(user_id, bool)
            or user_id not in organiser_user_ids
            or not isinstance(group_name, str)
            or group_name in SYSTEM_GROUPS
            or ORGANIZERS_GROUP_RE.fullmatch(group_name)
        ):
            continue
        memberships[user_id].add(group_name)
    return memberships


def _as_text(value: Any) -> str:
    """Convert an optional text value to display text."""
    if isinstance(value, str):
        return value.strip() or "Unknown"
    return "Unknown"


def _as_yes_no(value: Any) -> str:
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    return "Unknown"


def _two_factor_icon(value: Any) -> str:
    if value is True:
        return REPORT_ICON_POSITIVE
    if value is False:
        return REPORT_ICON_NEGATIVE
    return "Unknown"


def _profile_fields(username: str, expected_user_id: int) -> dict[str, Any]:
    """Fetch only the creation and last-seen values absent from queries 37 and 38."""
    endpoint = f"u/{quote(username, safe='')}.json"
    data = get_json(endpoint)
    user = data.get("user")
    if not isinstance(user, dict) or user.get("username") != username or user.get("id") != expected_user_id:
        raise ApiError(f"Discourse profile response for {username!r} has invalid identity data")
    return {
        "Account created": _as_text(user.get("created_at")),
        "Last seen": _as_text(user.get("last_seen_at")),
    }


def build_report(
    membership_rows: list[dict[str, Any]], review_rows: list[dict[str, Any]]
) -> tuple[list[ReportRow], list[ReportRow]]:
    """Build the organiser roster and the separate status/security review table."""
    organisers = organizer_memberships(membership_rows)
    other_groups = other_group_memberships(membership_rows, set(organisers))
    reviews_by_id: dict[int, dict[str, Any]] = {}
    for row in review_rows:
        user_id = _user_id(row.get("user_id"), "Meetup organiser review query")
        if user_id in reviews_by_id:
            raise ApiError(f"Meetup organiser review query returned duplicate user ID {user_id}")
        reviews_by_id[user_id] = row

    organiser_rows: list[ReportRow] = []
    for user_id in sorted(organisers, key=lambda value: organisers[value]["username"].casefold()):
        organiser = organisers[user_id]
        review = reviews_by_id.get(user_id)
        # Query 38 returns only users with at least one review flag. An organiser
        # absent from its complete result therefore has 2FA enabled and no flags.
        second_factor = review.get("second_factor_enabled") if review else True
        profile = _profile_fields(organiser["username"], user_id)
        badge_ids = set(user_badge_awards(organiser["username"]))
        organiser_rows.append(
            {
                "Username": organiser["username"],
                "Organiser groups": sorted(organiser["groups"], key=str.casefold),
                "2FA": _two_factor_icon(second_factor),
                "Badges (speaker / organiser / attendee)": "".join(
                    REPORT_ICON_POSITIVE if badge_id in badge_ids else REPORT_ICON_NEGATIVE
                    for badge_id in (BADGE_MEETUP_SPEAKER, BADGE_MEETUP_ORGANIZER, BADGE_MEETUP_ATTENDEE)
                ),
                **profile,
                "Other groups": sorted(other_groups.get(user_id, set()), key=str.casefold),
            }
        )

    review_report_rows: list[ReportRow] = []
    for user_id, row in sorted(reviews_by_id.items(), key=lambda item: str(item[1].get("username", "")).casefold()):
        username = row.get("username")
        if not isinstance(username, str) or not username:
            raise ApiError("Meetup organiser review query returned a user without a username")
        if row.get("review_reasons") is None:
            raise ApiError(f"Meetup organiser review query returned no review reasons for {username!r}")
        review_report_rows.append(
            {
                "User ID": str(user_id),
                "Username": username,
                "Organiser groups": _as_text(row.get("organiser_group_names")),
                "Activated": _as_yes_no(row.get("active")),
                "Staged": _as_yes_no(row.get("staged")),
                "Suspended at": _as_text(row.get("suspended_at")),
                "Suspended until": _as_text(row.get("suspended_till")),
                "Currently suspended": _as_yes_no(row.get("is_currently_suspended")),
                "Silenced until": _as_text(row.get("silenced_till")),
                "Currently silenced": _as_yes_no(row.get("is_currently_silenced")),
                "2FA": _two_factor_icon(row.get("second_factor_enabled")),
                "Review reasons": _as_text(row.get("review_reasons")),
            }
        )
    return organiser_rows, review_report_rows
