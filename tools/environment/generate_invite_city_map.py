#!/usr/bin/env python3
"""Print a JavaScript map from Forum invite codes to canonical city names."""

from __future__ import annotations

import json
import sys
from typing import Any
from urllib.parse import urlparse

from tools.common.ansible_events_lib import (
    ApiError,
    INVITE_API_USERNAME,
    MEETUP_INVITE_DESCRIPTION_PREFIX,
    MIGRATED_GROUP_NAME,
    WORLD_MAP_GROUP_NAME,
    WORLD_MAP_INVITE_DESCRIPTION_PREFIX,
    normalize_discourse_invite_url,
    run_cli,
)
from tools.common.cities import CITIES, sort_cities
from tools.common.reporting import discourse_get_json, response_records

PAGE_SIZE = 100
THEME_EDITOR_URL = "https://forum.ansible.com/admin/customize/themes/20/common/js/edit"


def expected_invites() -> dict[str, tuple[str, frozenset[str]]]:
    """Return registered invite titles and their city and expected groups."""
    expected: dict[str, tuple[str, frozenset[str]]] = {}
    for city in sort_cities(CITIES):
        expected[f"{MEETUP_INVITE_DESCRIPTION_PREFIX}{city.city}"] = (
            city.city,
            frozenset({city.attendee_group, MIGRATED_GROUP_NAME}),
        )
        expected[f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{city.city}"] = (
            city.city,
            frozenset({city.attendee_group, WORLD_MAP_GROUP_NAME}),
        )
    if len(expected) != len(CITIES) * 2:
        raise ApiError("Canonical city registry contains duplicate invite descriptions")
    return expected


def invite_groups(invite: dict[str, Any], description: str) -> frozenset[str]:
    """Read the group names attached to an invite."""
    groups = invite.get("groups")
    if not isinstance(groups, list):
        raise ApiError(f"Invite {description!r} is missing its group list")
    names: set[str] = set()
    for group in groups:
        name = group.get("name") if isinstance(group, dict) else None
        if not isinstance(name, str) or not name:
            raise ApiError(f"Invite {description!r} contains an invalid group")
        names.add(name)
    return frozenset(names)


def fetch_invite_city_map() -> dict[str, str]:
    """Fetch all pending registered invites and return code-to-city pairs."""
    expected = expected_invites()
    found: dict[str, str] = {}
    found_descriptions: set[str] = set()
    seen_ids: set[int] = set()
    offset = 0
    expected_count: int | None = None
    endpoint = f"u/{INVITE_API_USERNAME}/invited/pending.json"

    while expected_count is None or offset < expected_count:
        response = discourse_get_json(endpoint, run_as=INVITE_API_USERNAME, offset=offset, limit=PAGE_SIZE)
        if response.get("error") or response.get("can_see_invite_details") is not True:
            raise ApiError("Discourse did not allow access to complete pending invite details")
        invites = response_records(response, "invites", endpoint)
        counts = response.get("counts")
        page_count = counts.get("pending") if isinstance(counts, dict) else None
        if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 0:
            raise ApiError("Discourse pending invite response has an invalid count")
        if expected_count is not None and page_count != expected_count:
            raise ApiError("Pending invite count changed during pagination; rerun the script")
        expected_count = page_count

        if offset + len(invites) > expected_count:
            raise ApiError("Pending invite page exceeds the reported count")
        if not invites and offset < expected_count:
            raise ApiError("Pending invite pagination ended before all records were read")

        for invite in invites:
            invite_id = invite.get("id")
            if not isinstance(invite_id, int) or isinstance(invite_id, bool) or invite_id < 1:
                raise ApiError("Discourse pending invite listing contains an invalid invite ID")
            if invite_id in seen_ids:
                raise ApiError("Pending invite pages overlap; rerun the script")
            seen_ids.add(invite_id)

            description = invite.get("description")
            if not isinstance(description, str) or description not in expected:
                continue
            if description in found_descriptions:
                raise ApiError(f"Multiple pending invite links match {description!r}")
            if invite.get("email") or invite.get("domain"):
                raise ApiError(f"Invite {description!r} is not a reusable link")
            city, expected_groups = expected[description]
            if invite_groups(invite, description) != expected_groups:
                raise ApiError(f"Invite {description!r} has unexpected group grants")
            if invite.get("grants_admin") is not False or invite.get("grants_moderator") is not False:
                raise ApiError(f"Invite {description!r} has unexpected staff-role grants")
            invite_url = normalize_discourse_invite_url(invite.get("link"))
            if invite_url is None:
                raise ApiError(f"Invite {description!r} has an invalid Forum invite URL")
            code = urlparse(invite_url).path.rstrip("/").rsplit("/", 1)[-1]
            if code in found and found[code] != city:
                raise ApiError("Two registered invite links use the same code for different cities")
            found[code] = city
            found_descriptions.add(description)

        offset += len(invites)

    if expected_count is None or offset != expected_count:
        raise ApiError(f"Discourse returned {offset} of {expected_count} pending invites")
    missing = expected.keys() - found_descriptions
    if missing:
        raise ApiError(f"Missing {len(missing)} registered Meetup Pro or World Map pending invite(s)")
    return found


def render_javascript(invite_city_map: dict[str, str]) -> str:
    """Format the invite map for pasting into the Forum theme JavaScript."""
    lines = ["const INVITE_CITY_MAP = {"]
    lines.extend(
        f"  {json.dumps(code)}: {json.dumps(city, ensure_ascii=False)}," for code, city in invite_city_map.items()
    )
    lines.extend(["};", f"// Update this theme JavaScript at {THEME_EDITOR_URL}"])
    return "\n".join(lines)


def main() -> None:
    """Print the complete, validated map for all currently pending invites."""
    sys.stdout.write(render_javascript(fetch_invite_city_map()) + "\n")


if __name__ == "__main__":
    run_cli(main)
