#!/usr/bin/env python3
"""Update registered Meetup Pro and World Map invite links to the configured expiry."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Any

from tools.common.ansible_events_lib import (
    ApiError,
    INVITE_API_USERNAME,
    INVITE_EXPIRES_AT,
    INVITE_LIST_STATUSES,
    MEETUP_INVITE_DESCRIPTION_PREFIX,
    MIGRATED_GROUP_NAME,
    WORLD_MAP_GROUP_NAME,
    WORLD_MAP_INVITE_DESCRIPTION_PREFIX,
    discourse_req,
    logger,
    run_cli,
)
from tools.common.cities import CITIES, sort_cities
from tools.common.reporting import discourse_get_json, parse_utc_timestamp, response_records


@dataclass(frozen=True)
class InviteExpiryTarget:
    """A single reusable invite link selected by its exact registered title."""

    invite_id: int
    description: str
    status: str
    current_expiry: str


def expected_invite_groups() -> dict[str, frozenset[str]]:
    """Map every exact registered invite title to its required grant set."""
    expected: dict[str, frozenset[str]] = {}
    for city in sort_cities(CITIES):
        expected[f"{MEETUP_INVITE_DESCRIPTION_PREFIX}{city.city}"] = frozenset(
            {city.attendee_group, MIGRATED_GROUP_NAME}
        )
        expected[f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{city.city}"] = frozenset(
            {city.attendee_group, WORLD_MAP_GROUP_NAME}
        )
    if len(expected) != len(CITIES) * 2:
        raise ApiError("Registered cities contain duplicate invite titles")
    return expected


def _invite_groups(invite: dict[str, Any], description: str) -> frozenset[str]:
    """Read and validate the group grants attached to one invite."""
    raw_groups = invite.get("groups")
    if not isinstance(raw_groups, list):
        raise ApiError(f"Invite {description!r} is missing its group list")
    names: set[str] = set()
    for group in raw_groups:
        name = group.get("name") if isinstance(group, dict) else group
        if not isinstance(name, str) or not name:
            raise ApiError(f"Invite {description!r} contains an invalid group")
        names.add(name)
    return frozenset(names)


def matching_invites() -> list[InviteExpiryTarget]:
    """Fetch all pending and expired links, validating exact title matches before updates."""
    expected_groups = expected_invite_groups()
    found: dict[str, InviteExpiryTarget] = {}
    seen_ids: set[int] = set()

    for status in INVITE_LIST_STATUSES:
        endpoint = f"u/{INVITE_API_USERNAME}/invited/{status}.json"
        offset = 0
        expected_count: int | None = None
        while True:
            response = discourse_get_json(endpoint, run_as=INVITE_API_USERNAME, offset=offset)
            if response.get("error") or response.get("can_see_invite_details") is not True:
                raise ApiError("Discourse did not allow access to complete invite details")
            invites = response_records(response, "invites", endpoint)
            counts = response.get("counts")
            if not isinstance(counts, dict):
                raise ApiError(f"Discourse {status} invite response is missing its counts")
            page_count = counts.get(status)
            if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 0:
                raise ApiError(f"Discourse {status} invite response has an invalid count")
            if expected_count is not None and page_count != expected_count:
                raise ApiError("Invite count changed during pagination; rerun the preview")
            expected_count = page_count

            for invite in invites:
                invite_id = invite.get("id")
                if not isinstance(invite_id, int) or isinstance(invite_id, bool) or invite_id < 1:
                    raise ApiError(f"Discourse {status} invite listing contains an invalid invite ID")
                if invite_id in seen_ids:
                    raise ApiError("Discourse invite pages overlap; rerun the preview")
                seen_ids.add(invite_id)

                description = invite.get("description")
                if not isinstance(description, str) or description not in expected_groups:
                    continue
                if description in found:
                    raise ApiError(f"Multiple pending or expired invite links match {description!r}")
                if invite.get("email") or invite.get("domain"):
                    raise ApiError(f"Invite {description!r} is not a reusable link")
                if _invite_groups(invite, description) != expected_groups[description]:
                    raise ApiError(f"Invite {description!r} has unexpected group grants; no links were updated")
                if invite.get("grants_admin") is not False or invite.get("grants_moderator") is not False:
                    raise ApiError(f"Invite {description!r} has unexpected staff-role grants; no links were updated")
                expires_at = parse_utc_timestamp(invite.get("expires_at"))
                if expires_at is None:
                    raise ApiError(f"Invite {description!r} has an invalid expiry; no links were updated")
                found[description] = InviteExpiryTarget(
                    invite_id=invite_id,
                    description=description,
                    status=status,
                    current_expiry=expires_at.date().isoformat(),
                )

            offset += len(invites)
            if not invites and offset < expected_count:
                raise ApiError(f"Discourse {status} invite pagination ended early; no links were updated")
            if offset >= expected_count:
                break

        if expected_count is None or offset != expected_count:
            raise ApiError(f"Discourse returned {offset} of {expected_count} {status} invites")

    return sorted(found.values(), key=lambda invite: invite.description.casefold())


def update_invite_expiry(invite: InviteExpiryTarget) -> None:
    """Update only the expiry and verify the API returned the requested value."""
    response = discourse_req(
        "PUT",
        f"invites/{invite.invite_id}.json",
        {"expires_at": INVITE_EXPIRES_AT},
        run_as=INVITE_API_USERNAME,
    )
    updated_at = parse_utc_timestamp(response.get("expires_at"))
    if response.get("id") != invite.invite_id or response.get("description") != invite.description:
        raise ApiError(f"Discourse did not return the expected updated invite {invite.description!r}")
    if updated_at is None or updated_at.date().isoformat() != INVITE_EXPIRES_AT:
        raise ApiError(f"Discourse did not set the requested expiry for {invite.description!r}")


def main() -> None:
    """Preview exact matches by default; update them only with --apply."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="update matching invite expiry dates (without this flag, only preview)",
    )
    args = parser.parse_args()

    invites = matching_invites()
    if not invites:
        logger.info("No registered Meetup Pro or World Map invite titles were found for %s", INVITE_API_USERNAME)
        return

    action = "Update" if args.apply else "Would update"
    for invite in invites:
        if invite.current_expiry == INVITE_EXPIRES_AT:
            logger.info("Already current: %s (%s)", invite.description, invite.current_expiry)
        else:
            logger.info(
                "%s %s invite (%s): %s -> %s",
                action,
                invite.status,
                invite.description,
                invite.current_expiry,
                INVITE_EXPIRES_AT,
            )

    to_update = [invite for invite in invites if invite.current_expiry != INVITE_EXPIRES_AT]
    if not args.apply:
        logger.info("Preview only; rerun with --apply to update %d invite(s)", len(to_update))
        return

    for invite in to_update:
        update_invite_expiry(invite)
        logger.info("Updated expiry: %s", invite.description)
    logger.info("Expiry update complete: %d invite(s) updated", len(to_update))


if __name__ == "__main__":
    run_cli(main)
