#!/usr/bin/env python3
"""Export group membership counts from the Ansible Meetup Pro Network."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import logging
from pathlib import Path
from typing import Any

from tools.common.reporting import MEETUP_GROUP_SNAPSHOT_PATH, write_private_text
from tools.meetup_pro.meetup_pro_lib import (
    PRO_NETWORK,
    MeetupGraphQLClient,
    get_access_token,
    logger,
    pre_flight_checks,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

GROUP_FIELDNAMES = ["id", "name", "urlname", "city", "country", "members", "timezone"]


def fetch_all_groups(client: MeetupGraphQLClient) -> list[dict[str, Any]]:
    """Fetch every group in the configured Meetup Pro network.

    Args:
        client: Authenticated Meetup GraphQL client.

    Returns:
        Group records with location, membership, and timezone data.
    """
    query = """
    query ($urlname: ID!, $cursor: String) {
      proNetwork(urlname: $urlname) {
        groupsSearch(input: { first: 200, after: $cursor, filter: {} }) {
          totalCount
          pageInfo { endCursor hasNextPage }
          edges { node {
            id name urlname
            city country
            memberships { totalCount }
            timezone
          } }
        }
      }
    }
    """
    groups: list[dict[str, Any]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    seen_group_ids: set[str] = set()
    expected_count: int | None = None

    while True:
        data = client.graphql(query, {"urlname": PRO_NETWORK, "cursor": cursor})
        network = data.get("data", {}).get("proNetwork")
        if network is None:
            raise RuntimeError(f"Meetup Pro Network '{PRO_NETWORK}' was not found or is not accessible")
        search = network.get("groupsSearch")
        if search is None:
            raise RuntimeError("Meetup did not return a group search result")
        page_count = search.get("totalCount")
        edges = search.get("edges")
        page_info = search.get("pageInfo")
        if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 0:
            raise RuntimeError("Meetup returned an invalid total group count")
        if expected_count is not None and page_count != expected_count:
            raise RuntimeError("Meetup group count changed during pagination; rerun the export")
        expected_count = page_count
        if not isinstance(edges, list) or not isinstance(page_info, dict):
            raise RuntimeError("Meetup returned malformed group pagination data")

        for edge in edges:
            if not isinstance(edge, dict):
                raise RuntimeError("Meetup returned an invalid group edge")
            node = edge.get("node", {})
            if not isinstance(node, dict):
                raise RuntimeError("Meetup returned a group without a valid group record")
            name = node.get("name")
            group_id = node.get("id")
            memberships = node.get("memberships")
            member_count = memberships.get("totalCount") if isinstance(memberships, dict) else None
            if not isinstance(name, str) or not name:
                raise RuntimeError("Meetup returned a group without a valid name")
            if not isinstance(group_id, str) or not group_id or group_id in seen_group_ids:
                raise RuntimeError("Meetup returned a missing or repeated group record")
            seen_group_ids.add(group_id)
            if not isinstance(member_count, int) or isinstance(member_count, bool) or member_count < 0:
                raise RuntimeError(f"Meetup returned an invalid member count for group {name!r}")
            groups.append(
                {
                    "id": node.get("id", ""),
                    "name": name,
                    "urlname": node.get("urlname", ""),
                    "city": node.get("city") or "",
                    "country": node.get("country") or "",
                    "members": member_count,
                    "timezone": node.get("timezone") or "",
                }
            )

        has_next_page = page_info.get("hasNextPage")
        if not isinstance(has_next_page, bool):
            raise RuntimeError("Meetup returned invalid group page information")
        if has_next_page:
            next_cursor = page_info.get("endCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                raise RuntimeError("Meetup indicated another group page but returned no cursor")
            if next_cursor in seen_cursors:
                raise RuntimeError("Meetup returned a repeated group cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            break

    if len(groups) != expected_count:
        raise RuntimeError(f"Meetup returned {len(groups)} of {expected_count} groups")
    if not groups:
        raise RuntimeError(f"No groups were returned for Pro Network '{PRO_NETWORK}'; check network access and name")

    return groups


def main() -> None:
    """Fetch Meetup Pro groups and write a private CSV and aggregate JSON snapshot."""
    parser = argparse.ArgumentParser(description="Export groups in the Ansible Meetup Pro network")
    parser.add_argument("--output", type=Path, default=Path("tmp/meetup-groups.csv"), help="CSV output path")
    parser.add_argument(
        "--json-output",
        type=Path,
        default=MEETUP_GROUP_SNAPSHOT_PATH,
        help="JSON snapshot path used by community reports",
    )
    args = parser.parse_args()
    if args.output.resolve() == args.json_output.resolve():
        parser.error("--output and --json-output must refer to different files")

    pre_flight_checks()

    logger.info("Authenticating with Meetup API...")
    client = MeetupGraphQLClient(get_access_token())

    logger.info("Fetching groups from Pro Network '%s'...", PRO_NETWORK)
    groups = fetch_all_groups(client)
    logger.info("Found %d groups", len(groups))

    csv_output = io.StringIO(newline="")
    writer = csv.DictWriter(csv_output, fieldnames=GROUP_FIELDNAMES)
    writer.writeheader()
    for group in sorted(groups, key=lambda g: g["name"]):
        writer.writerow(group)
    write_private_text(csv_output.getvalue(), args.output, overwrite=True)
    logger.info("Wrote groups CSV to %s", args.output)

    snapshot = {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "network": PRO_NETWORK,
        "groups": sorted(groups, key=lambda group: group["name"].casefold()),
    }
    json_content = json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n"
    write_private_text(json_content, args.json_output, overwrite=True)
    logger.info("Wrote Meetup Pro JSON snapshot to %s", args.json_output)


if __name__ == "__main__":
    main()
