#!/usr/bin/env python3
"""Build the attendee group membership, account age, and invite-link report."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin, urlparse

from tools.common.ansible_events_lib import (
    ATTENDEE_GROUP_PREFIX,
    CITIES,
    DISCOURSE_URL,
    INVITE_API_USERNAME,
    INVITE_LIST_STATUSES,
    MIGRATED_GROUP_NAME,
    MEETUP_INVITE_DESCRIPTION_PREFIX,
    MEETUP_PRO_INVITE_SOURCE,
    WORLD_MAP_GROUP_NAME,
    WORLD_MAP_INVITE_SOURCE,
    WORLD_MAP_INVITE_DESCRIPTION_PREFIX,
    ApiError,
    logger,
)
from tools.common.reporting import (
    ReportLink,
    ReportRow,
    REPORT_ICON_NEGATIVE,
    REPORT_ICON_POSITIVE,
    REPORT_INVITE_STATUS_ACTIVE,
    discourse_get_json as get_json,
    group_members_by_name,
    MEETUP_USER_AUDIT_BADGE_COUNT_COLUMNS,
    membership_user_ids_by_username,
    parse_utc_timestamp,
    response_records,
    run_data_explorer_query,
    usernames_for_groups,
)

ACCOUNT_AGE_DAYS = (1, 2, 3, 4, 5, 10)
ACCOUNT_CREATION_WINDOW = dt.timedelta(hours=24)
INVITE_REDEMPTIONS_QUERY_ID = 34

FIELDNAMES = [
    "Attendee group",
    "Members",
    *(f"Accounts created in past {days} day(s)" for days in ACCOUNT_AGE_DAYS),
    "Meetup Pro invite-link members",
    "Meetup Pro invite-link members (%)",
    "World Map invite-link members",
    "World Map invite-link members (%)",
]

BADGE_AWARD_FIELDNAMES = ["Meetup attendee badge awards", "Meetup migrated badge awards"]
BADGE_FIELDNAMES = ["Group", "Members", *BADGE_AWARD_FIELDNAMES]


def classify_account_date(redeemed_at: dt.datetime, account_created_at: dt.datetime | None) -> tuple[str, str]:
    """Return the graph category and diagnostic reason for one account date."""
    if account_created_at is None:
        return "unknown", "account_created_at is null or could not be parsed"
    difference = abs(redeemed_at - account_created_at)
    if difference <= ACCOUNT_CREATION_WINDOW:
        return "new", "account_created_at is within 24 hours of redeemed_at"
    if account_created_at > redeemed_at:
        return "unknown", "account_created_at is more than 24 hours after redeemed_at"
    return "existing", "account was created more than 24 hours before redemption"


@dataclass(frozen=True)
class InviteRedemptionEvent:
    """A matched source-specific invite redemption with account creation context."""

    invitee: str
    redeemed_at: dt.datetime
    account_created_at: dt.datetime | None
    source: str


@dataclass(frozen=True)
class InviteRedemptionReport:
    """Invite report data, source attribution, and optional progress-graph context."""

    users_by_group: dict[str, set[str]]
    rows: list[ReportRow]
    events: list[InviteRedemptionEvent]
    timeline_available: bool
    timeline_issue: str | None = None
    users_by_source: dict[str, dict[str, set[str]]] = field(default_factory=dict)

    def __iter__(self) -> Iterator[Any]:
        """Preserve the original two-value unpacking interface."""
        yield self.users_by_group
        yield self.rows


WORLD_MAP_GROUP_FIELDNAMES = [
    "Tracking group",
    "Status",
    "Members",
    "Members who redeemed a World Map invite",
    "World Map invite-link members (%)",
]

UNKNOWN_INVITE_SOURCE = "Unknown"


def attendee_group_names(groups: list[dict[str, Any]]) -> list[str]:
    """Select every group named meetup-attendee-<lowercase-city>."""
    names: set[str] = set()
    prefix = f"{ATTENDEE_GROUP_PREFIX}-"
    for group in groups:
        name = group.get("name")
        if isinstance(name, str) and name.startswith(prefix):
            slug = name.removeprefix(prefix)
            if slug and slug.isascii() and slug.isalpha() and slug.islower():
                names.add(name)
    return sorted(names)


def _invite_key(invite: dict[str, Any]) -> str | None:
    """Get an invite key from an invite record for internal lookup."""
    key = invite.get("invite_key")
    if isinstance(key, str) and key:
        return key
    link = invite.get("link")
    if isinstance(link, str):
        path_parts = [part for part in urlparse(link).path.split("/") if part]
        if len(path_parts) >= 2 and path_parts[-2] == "invites":
            return path_parts[-1]
    return None


def _invite_url(invite: dict[str, Any], key: str) -> str:
    """Return the invite URL from the API, or its canonical Forum URL."""
    expected_path = f"/invites/{quote(key, safe='')}"
    invite_link = invite.get("link")
    if isinstance(invite_link, str) and invite_link:
        parsed_link = urlparse(invite_link)
        forum_url = urlparse(DISCOURSE_URL)
        if parsed_link.path.rstrip("/") == expected_path:
            if parsed_link.scheme == forum_url.scheme and parsed_link.netloc == forum_url.netloc:
                return invite_link
            if not parsed_link.scheme and not parsed_link.netloc:
                return urljoin(DISCOURSE_URL, invite_link)
    return f"{DISCOURSE_URL}{expected_path}"


def invite_metadata_by_key() -> dict[str, dict[str, Any]]:
    """Look up gundalow's pending and expired invite links by key."""
    metadata_by_key: dict[str, dict[str, Any]] = {}
    seen_invite_ids: set[int] = set()
    for status in INVITE_LIST_STATUSES:
        offset = 0
        expected_count: int | None = None
        endpoint = f"u/{INVITE_API_USERNAME}/invited/{status}.json"
        while True:
            data = get_json(endpoint, run_as=INVITE_API_USERNAME, offset=offset)
            if data.get("error") or data.get("can_see_invite_details") is not True:
                raise ApiError("Discourse did not allow access to complete invite metadata")
            invites = response_records(data, "invites", endpoint)
            counts = data.get("counts")
            if not isinstance(counts, dict):
                raise ApiError("Discourse invite response is missing its pagination counts")
            page_count = counts.get(status)
            if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 0:
                raise ApiError(f"Discourse invite response has an invalid {status} count")
            if expected_count is not None and page_count != expected_count:
                raise ApiError("Discourse invite count changed during pagination; rerun the report")
            expected_count = page_count
            if not invites and offset < expected_count:
                raise ApiError("Discourse invite pagination ended before all records were read")

            for invite in invites:
                invite_id = invite.get("id")
                if not isinstance(invite_id, int) or isinstance(invite_id, bool) or invite_id < 1:
                    raise ApiError("Discourse invite response contains an invalid invite ID")
                if invite_id in seen_invite_ids:
                    raise ApiError("Discourse invite pages overlapped; rerun the report")
                seen_invite_ids.add(invite_id)
                if invite.get("email"):
                    # Email-targeted invites are not reusable campaign links.
                    continue
                key = _invite_key(invite)
                if key is None:
                    # Email invitations do not have a reusable invite key.
                    continue
                raw_groups = invite.get("groups")
                if not isinstance(raw_groups, list):
                    raise ApiError("Discourse invite response is missing its group list")
                group_names: set[str] = set()
                for group in raw_groups:
                    name = group.get("name") if isinstance(group, dict) else group
                    if not isinstance(name, str) or not name:
                        raise ApiError("Discourse invite response contains an invalid group")
                    group_names.add(name)
                description = invite.get("description")
                if key in metadata_by_key:
                    raise ApiError("Discourse returned a duplicate invite key")
                metadata_by_key[key] = {
                    "description": description if isinstance(description, str) else "Unnamed invite",
                    "url": _invite_url(invite, key),
                    "groups": group_names,
                    "list_status": status,
                    "created_at": parse_utc_timestamp(invite.get("created_at")),
                    "expires_at": parse_utc_timestamp(invite.get("expires_at")),
                    "max_redemptions_allowed": invite.get("max_redemptions_allowed"),
                    "redemption_count": invite.get("redemption_count"),
                    "expired": invite.get("expired"),
                    "domain": invite.get("domain"),
                    "grants_admin": invite.get("grants_admin"),
                    "grants_moderator": invite.get("grants_moderator"),
                }
            offset += len(invites)
            if offset >= expected_count:
                break
        if offset != expected_count:
            raise ApiError(f"Discourse returned {offset} {status} invites, expected {expected_count}")
    return metadata_by_key


def invite_link_redemptions(
    group_names: list[str],
    *,
    now: dt.datetime | None = None,
) -> InviteRedemptionReport:
    """Attribute redemptions and validate gundalow's attendee invite links."""
    report_time = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    records = run_data_explorer_query(
        INVITE_REDEMPTIONS_QUERY_ID,
        ("invitee", "inviter", "invite_key", "redeemed_at", "account_created_at"),
    )
    link_metadata = invite_metadata_by_key()
    wanted_groups = set(group_names)
    users_by_group = {group_name: set() for group_name in group_names}
    users_by_source: dict[str, dict[str, set[str]]] = {
        source: {group_name: set() for group_name in group_names}
        for source in (MEETUP_PRO_INVITE_SOURCE, WORLD_MAP_INVITE_SOURCE)
    }
    registered_invites = {
        f"{MEETUP_INVITE_DESCRIPTION_PREFIX}{city.city}": (MEETUP_PRO_INVITE_SOURCE, city.attendee_group)
        for city in CITIES
    }
    registered_invites.update(
        {
            f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{city.city}": (WORLD_MAP_INVITE_SOURCE, city.attendee_group)
            for city in CITIES
        }
    )
    users_by_invite: dict[str, set[str]] = {}
    events: list[InviteRedemptionEvent] = []
    unmatched_invitees: set[str] = set()
    unmatched_invite_rows = 0
    invalid_redemption_timestamps = 0
    timeline_available = True
    timeline_issue: str | None = None
    inviter_name = INVITE_API_USERNAME.casefold()
    for row in records:
        invitee = row["invitee"]
        inviter = row["inviter"]
        invite_key = row["invite_key"]
        if not all(isinstance(value, str) for value in (invitee, inviter, invite_key)):
            raise ApiError("Discourse invite-redemption query returned invalid invite data")
        if inviter.casefold() != inviter_name:
            continue
        metadata = link_metadata.get(invite_key)
        if metadata is None:
            unmatched_invitees.add(invitee.casefold())
            unmatched_invite_rows += 1
            continue
        users_by_invite.setdefault(invite_key, set()).add(invitee.casefold())
        invite_groups = metadata["groups"]
        for group_name in wanted_groups.intersection(invite_groups):
            users_by_group[group_name].add(invitee.casefold())
        description = metadata["description"]
        registered_source = registered_invites.get(description)
        if registered_source is not None:
            redeemed_at = parse_utc_timestamp(row["redeemed_at"])
            if redeemed_at is None:
                invalid_redemption_timestamps += 1
            else:
                events.append(
                    InviteRedemptionEvent(
                        invitee=invitee,
                        redeemed_at=redeemed_at,
                        account_created_at=parse_utc_timestamp(row["account_created_at"]),
                        source=registered_source[0],
                    )
                )
        if registered_source is not None:
            source, attendee_group = registered_source
            if attendee_group in wanted_groups.intersection(invite_groups):
                users_by_source[source][attendee_group].add(invitee.casefold())

    if unmatched_invite_rows:
        logger.warning("%d redeemed invite record(s) had no active or expired invite metadata", unmatched_invite_rows)
        if timeline_available and timeline_issue is None:
            timeline_issue = (
                f"{unmatched_invite_rows} redemption row(s) could not be matched to available invite metadata and "
                "were excluded from the graph and period counts."
            )
    if invalid_redemption_timestamps:
        timeline_available = False
        timeline_issue = (
            f"The graph and period counts are unavailable because {invalid_redemption_timestamps} matched "
            "migration or World Map redemption row(s) had a missing or invalid redeemed_at timestamp."
        )

    invite_rows: list[ReportRow] = []
    city_by_slug = {city.slug: city for city in CITIES}
    for invite_key, metadata in link_metadata.items():
        all_invite_groups = sorted(metadata["groups"], key=str.casefold)
        if not wanted_groups.intersection(all_invite_groups) and metadata["description"] not in registered_invites:
            continue

        max_uses = metadata["max_redemptions_allowed"]
        used = metadata["redemption_count"]
        usage_valid = (
            isinstance(max_uses, int)
            and not isinstance(max_uses, bool)
            and max_uses > 0
            and isinstance(used, int)
            and not isinstance(used, bool)
            and 0 <= used <= max_uses
        )
        remaining = max_uses - used if usage_valid else None
        expires_at = metadata["expires_at"]
        if (
            metadata["list_status"] == "expired"
            or metadata["expired"] is True
            or (expires_at is not None and expires_at <= report_time)
        ):
            link_status = f"{REPORT_ICON_NEGATIVE} Expired"
        elif not usage_valid:
            link_status = f"{REPORT_ICON_NEGATIVE} Usage limit unavailable"
        elif remaining == 0:
            link_status = f"{REPORT_ICON_NEGATIVE} No uses remaining"
        elif metadata["list_status"] == "pending" and expires_at is not None:
            link_status = REPORT_INVITE_STATUS_ACTIVE
        else:
            link_status = f"{REPORT_ICON_NEGATIVE} Expiry unavailable"

        # Migration links should add exactly the city's attendee group and the
        # migration tracking group, with no staff role grants.
        attendee_groups = [name for name in all_invite_groups if name.startswith(f"{ATTENDEE_GROUP_PREFIX}-")]
        expected_description = None
        source = invite_source(metadata["description"])
        expected_groups: set[str] | None = None
        if len(attendee_groups) == 1:
            city_slug = attendee_groups[0].removeprefix(f"{ATTENDEE_GROUP_PREFIX}-")
            city = city_by_slug.get(city_slug)
            if city is not None:
                if source == WORLD_MAP_INVITE_SOURCE:
                    expected_description = f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{city.city}"
                    expected_groups = {attendee_groups[0], WORLD_MAP_GROUP_NAME}
                elif source == MEETUP_PRO_INVITE_SOURCE:
                    expected_description = f"{MEETUP_INVITE_DESCRIPTION_PREFIX}{city.city}"
                    expected_groups = {attendee_groups[0], MIGRATED_GROUP_NAME}
        configuration_valid = (
            len(attendee_groups) == 1
            and expected_groups == set(all_invite_groups)
            and metadata["description"] == expected_description
            and not metadata.get("domain")
            and metadata["grants_admin"] is False
            and metadata["grants_moderator"] is False
        )
        invite_rows.append(
            {
                "Invite": ReportLink(metadata["description"], metadata["url"]),
                "Source": source,
                "Created (UTC)": metadata["created_at"].strftime("%Y-%m-%d %H:%M:%S")
                if metadata["created_at"] is not None
                else "Unknown",
                "Expires (UTC)": expires_at.strftime("%Y-%m-%d %H:%M:%S") if expires_at is not None else "Unknown",
                "Groups": all_invite_groups,
                "Link status (API)": link_status,
                "Group / role check": (
                    f"{REPORT_ICON_POSITIVE} Correct"
                    if configuration_valid
                    else f"{REPORT_ICON_NEGATIVE} Check configuration"
                ),
                "Redemptions / limit": f"{used} / {max_uses}" if usage_valid else "Unknown",
                "Remaining uses": str(remaining) if remaining is not None else "Unknown",
                "Unique redemptions": str(len(users_by_invite.get(invite_key, set()))),
            }
        )
    invite_rows.sort(key=lambda row: (str(row["Invite"]).casefold(), str(row["Created (UTC)"])))
    if unmatched_invite_rows:
        invite_rows.append(
            {
                "Source": UNKNOWN_INVITE_SOURCE,
                "Invite": "Unmatched redemption rows (link may be exhausted or unavailable)",
                "Created (UTC)": "—",
                "Expires (UTC)": "Unknown",
                "Groups": ["Unknown"],
                "Link status (API)": "? Not validated",
                "Group / role check": "? Not validated",
                "Redemptions / limit": "Unknown",
                "Remaining uses": "Unknown",
                "Unique redemptions": str(len(unmatched_invitees)),
            }
        )
    return InviteRedemptionReport(
        users_by_group,
        invite_rows,
        events,
        timeline_available,
        timeline_issue,
        users_by_source,
    )


def invite_source(description: Any) -> str:
    """Classify a reusable invite by its stable source-specific description."""
    if not isinstance(description, str):
        return UNKNOWN_INVITE_SOURCE
    if description.startswith(WORLD_MAP_INVITE_DESCRIPTION_PREFIX):
        return WORLD_MAP_INVITE_SOURCE
    if description.startswith(MEETUP_INVITE_DESCRIPTION_PREFIX):
        return MEETUP_PRO_INVITE_SOURCE
    return UNKNOWN_INVITE_SOURCE


def user_audit_by_id(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Validate Query 39 rows and index them by stable Forum user ID."""
    audit_by_id: dict[int, dict[str, Any]] = {}
    usernames: dict[str, int] = {}
    for row in rows:
        user_id = row.get("user_id")
        username = row.get("username")
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            raise ApiError("Meetup user audit query returned an invalid user ID")
        if not isinstance(username, str) or not username:
            raise ApiError("Meetup user audit query returned a user without a username")
        if user_id in audit_by_id:
            raise ApiError(f"Meetup user audit query returned duplicate user ID {user_id}")
        if username.casefold() in usernames:
            raise ApiError(f"Meetup user audit query returned duplicate username {username!r}")
        usernames[username.casefold()] = user_id

        normalized = dict(row)
        for timestamp_field in ("created_at", "last_seen_at"):
            raw_value = row.get(timestamp_field)
            parsed_value = parse_utc_timestamp(raw_value)
            if raw_value is not None and parsed_value is None:
                raise ApiError(f"Meetup user audit query returned an invalid {timestamp_field} for {username!r}")
            normalized[timestamp_field] = parsed_value
        for badge_count_field in MEETUP_USER_AUDIT_BADGE_COUNT_COLUMNS:
            value = row.get(badge_count_field)
            if isinstance(value, str) and value.isdecimal():
                value = int(value)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ApiError(f"Meetup user audit query returned an invalid {badge_count_field} for {username!r}")
            normalized[badge_count_field] = value
        audit_by_id[user_id] = normalized
    return audit_by_id


def user_audit_for_memberships(
    membership_rows: list[dict[str, Any]], audit_by_id: dict[int, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Join Query 39 profile rows to Query 37 users and reject missing identities."""
    audit_by_username: dict[str, dict[str, Any]] = {}
    for username, user_id in membership_user_ids_by_username(membership_rows).items():
        audit = audit_by_id.get(user_id)
        if audit is None:
            raise ApiError(f"Meetup user audit query omitted current member {username!r} (user ID {user_id})")
        if str(audit.get("username", "")).casefold() != username.casefold():
            raise ApiError(f"Meetup user audit query returned mismatched identity for user ID {user_id}")
        audit_by_username[username] = audit
    return audit_by_username


def _account_age_counts(
    usernames: set[str], created_at_by_username: dict[str, dt.datetime | None], *, now: dt.datetime
) -> tuple[dict[int, int], int]:
    """Count members created within each rolling UTC window and count unknown dates."""
    cutoffs = {days: now - dt.timedelta(days=days) for days in ACCOUNT_AGE_DAYS}
    counts = {days: 0 for days in ACCOUNT_AGE_DAYS}
    unknown = 0
    for username in sorted(usernames, key=str.casefold):
        created_at = created_at_by_username.get(username)
        if created_at is None:
            unknown += 1
            continue
        if created_at > now:
            unknown += 1
            continue
        for days, cutoff in cutoffs.items():
            if created_at >= cutoff:
                counts[days] += 1
    return counts, unknown


def build_report(
    groups: list[str],
    invite_link_users: set[str] | dict[str, set[str]],
    *,
    invite_users_by_source: dict[str, dict[str, set[str]]] | None = None,
    now: dt.datetime | None = None,
    members_by_group: dict[str, set[str]] | None = None,
    user_audit_by_username: dict[str, dict[str, Any]] | None = None,
) -> list[ReportRow]:
    """Build one aggregate row for each attendee group."""
    report_time = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    if members_by_group is None:
        members_by_group = group_members_by_name(groups)
    if user_audit_by_username is None:
        raise ApiError("Meetup user audit data from Data Explorer query 39 is required")
    all_usernames = usernames_for_groups(groups, members_by_group)
    created_at_by_username: dict[str, dt.datetime | None] = {}
    for username in sorted(all_usernames, key=str.casefold):
        audit = user_audit_by_username.get(username)
        if audit is None:
            raise ApiError(f"Meetup user audit data is missing for current member {username!r}")
        created_at = audit.get("created_at")
        if created_at is not None and not isinstance(created_at, dt.datetime):
            raise ApiError(f"Meetup user audit data has an invalid created_at for {username!r}")
        created_at_by_username[username] = created_at

    rows: list[ReportRow] = []
    for group_name in groups:
        usernames = members_by_group[group_name]
        ages, unknown_dates = _account_age_counts(usernames, created_at_by_username, now=report_time)
        member_count = len(usernames)
        meetup_pro_source_users = (invite_users_by_source or {}).get(MEETUP_PRO_INVITE_SOURCE)
        if meetup_pro_source_users is not None:
            invite_users = {username.casefold() for username in meetup_pro_source_users.get(group_name, set())}
            invite_link_count = sum(username.casefold() in invite_users for username in usernames)
        elif isinstance(invite_link_users, dict):
            invite_users = {username.casefold() for username in invite_link_users.get(group_name, set())}
            invite_link_count = sum(username.casefold() in invite_users for username in usernames)
        else:
            invite_link_count = len(usernames & invite_link_users)
        world_map_users = {
            username.casefold()
            for username in (invite_users_by_source or {}).get(WORLD_MAP_INVITE_SOURCE, {}).get(group_name, set())
        }
        world_map_count = sum(username.casefold() in world_map_users for username in usernames)
        invite_link_percentage = f"{invite_link_count / member_count * 100:.1f}%" if member_count else "N/A"
        world_map_percentage = f"{world_map_count / member_count * 100:.1f}%" if member_count else "N/A"
        row = {
            "Attendee group": [group_name],
            "Members": str(member_count),
            **{f"Accounts created in past {days} day(s)": str(ages[days]) for days in ACCOUNT_AGE_DAYS},
            "Meetup Pro invite-link members": str(invite_link_count),
            "Meetup Pro invite-link members (%)": invite_link_percentage,
            "World Map invite-link members": str(world_map_count),
            "World Map invite-link members (%)": world_map_percentage,
        }
        if unknown_dates:
            logger.warning("%s: %d member account creation date(s) unavailable", group_name, unknown_dates)
        rows.append(row)
    return rows


def build_badges_report(
    groups: list[str],
    *,
    members_by_group: dict[str, set[str]] | None = None,
    user_audit_by_username: dict[str, dict[str, Any]] | None = None,
) -> list[ReportRow]:
    """Count attendee and migrated badge awards among members of each group."""
    if members_by_group is None:
        members_by_group = group_members_by_name(groups)
    if user_audit_by_username is None:
        raise ApiError("Meetup user audit data from Data Explorer query 39 is required")
    all_usernames = usernames_for_groups(groups, members_by_group)
    missing_users = sorted(all_usernames - user_audit_by_username.keys(), key=str.casefold)
    if missing_users:
        raise ApiError(f"Meetup user audit data is missing current member {missing_users[0]!r}")

    rows: list[ReportRow] = []
    for group_name in groups:
        usernames = members_by_group[group_name]
        rows.append(
            {
                "Group": [group_name],
                "Members": str(len(usernames)),
                "Meetup attendee badge awards": str(
                    sum(user_audit_by_username[username]["attendee_badge_award_count"] for username in usernames)
                ),
                "Meetup migrated badge awards": str(
                    sum(user_audit_by_username[username]["migrated_badge_award_count"] for username in usernames)
                ),
            }
        )
    return rows


def build_world_map_group_report(
    members: set[str], redeemed_users: set[str], *, is_provisioned: bool = True
) -> ReportRow:
    """Summarize the World Map tracking group, flagging when it is not provisioned."""
    if not is_provisioned:
        return {
            "Tracking group": [WORLD_MAP_GROUP_NAME],
            "Status": "⚠ Not provisioned",
            "Members": "—",
            "Members who redeemed a World Map invite": "—",
            "World Map invite-link members (%)": "N/A",
        }

    redeemed = {username.casefold() for username in redeemed_users}
    redeemed_members = sum(username.casefold() in redeemed for username in members)
    percentage = f"{redeemed_members / len(members) * 100:.1f}%" if members else "N/A"
    return {
        "Tracking group": [WORLD_MAP_GROUP_NAME],
        "Status": "✅ Provisioned",
        "Members": str(len(members)),
        "Members who redeemed a World Map invite": str(redeemed_members),
        "World Map invite-link members (%)": percentage,
    }
