#!/usr/bin/env python3
"""Fetch a CfgMgmtCamp schedule and print Ansible track talks as JSON or Markdown."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import requests

SCHEDULE_URL = "https://cfp.cfgmgmtcamp.org/ghent2027/schedule.json"
REQUEST_TIMEOUT_SECONDS = 30


def markdown_table(talks: list[dict[str, Any]], include_time_and_room: bool = True) -> str:
    """Format talks as a Markdown table for a Forum event post.

    Args:
        talks: Talk records from the schedule.
        include_time_and_room: Whether to include the start time and room columns.

    Returns:
        A Markdown table with one row per talk.
    """
    columns = ["Date"]
    if include_time_and_room:
        columns.extend(("Time", "Room"))
    columns.extend(("Talk", "Speaker(s)"))
    rows = ["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    for talk in talks:
        title = str(talk.get("title", "")).replace("|", r"\|").replace("\n", " ")
        url = str(talk.get("url", ""))
        if url:
            title = f"[{title}]({url})"
        speakers = ", ".join(str(name).replace("|", r"\|") for name in talk.get("speakers", []))
        cells = [talk.get("date", "")]
        if include_time_and_room:
            cells.extend((talk.get("start", ""), talk.get("room", "")))
        cells.extend((title, speakers))
        rows.append("| " + " | ".join(str(cell).replace("|", r"\|").replace("\n", " ") for cell in cells) + " |")
    return "\n".join(rows)


def fetch_ansible_talks(schedule_url: str = SCHEDULE_URL) -> list[dict[str, Any]]:
    """Download the schedule and return every talk assigned to the Ansible track.

    Args:
        schedule_url: URL for the schedule JSON.

    Returns:
        Talk records with schedule details, suitable for generating social posts.

    Raises:
        requests.RequestException: If the schedule cannot be downloaded.
        ValueError: If the response is not a valid CfgMgmtCamp schedule.
    """
    response = requests.get(schedule_url, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    schedule = response.json()

    if not isinstance(schedule, dict):
        raise ValueError("The schedule response must be a JSON object.")

    schedule_data = schedule.get("schedule")
    if not isinstance(schedule_data, dict):
        raise ValueError("The schedule response does not contain a schedule object.")

    conference = schedule_data.get("conference")
    if not isinstance(conference, dict):
        raise ValueError("The schedule response does not contain a conference object.")

    days = conference.get("days")
    if not isinstance(days, list):
        raise ValueError("The schedule response does not contain a conference days list.")

    talks: list[dict[str, Any]] = []
    for day in days:
        if not isinstance(day, dict):
            raise ValueError("A conference day entry is not a JSON object.")

        rooms = day.get("rooms", {})
        if not isinstance(rooms, dict):
            raise ValueError("A conference day's rooms field is not a JSON object.")

        for room_name, room_talks in rooms.items():
            if not isinstance(room_talks, list):
                raise ValueError(f"Room {room_name!r} does not contain a talks list.")

            for talk in room_talks:
                if not isinstance(talk, dict):
                    raise ValueError(f"Room {room_name!r} contains an invalid talk entry.")
                if str(talk.get("track", "")).strip().casefold() != "ansible":
                    continue

                people = talk.get("persons", [])
                if not isinstance(people, list):
                    raise ValueError("An Ansible talk's persons field is not a list.")

                speakers = [
                    name
                    for person in people
                    if isinstance(person, dict) and isinstance((name := person.get("public_name")), str) and name
                ]
                talks.append(
                    {
                        "title": talk.get("title", ""),
                        "speakers": speakers,
                        "abstract": talk.get("abstract", ""),
                        "track": talk.get("track", ""),
                        "date": day.get("date", ""),
                        "start": talk.get("start", ""),
                        "end": talk.get("end", ""),
                        "room": room_name,
                        "url": talk.get("url", ""),
                    }
                )

    return talks


def main() -> int:
    """Print Ansible talk records as JSON for downstream tools."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--schedule-url",
        default=SCHEDULE_URL,
        help=f"Schedule JSON URL (default: {SCHEDULE_URL})",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Output format (default: json)",
    )
    parser.add_argument(
        "--omit-time-and-room",
        action="store_true",
        help="Omit time and room columns from Markdown table output",
    )
    args = parser.parse_args()

    try:
        talks = fetch_ansible_talks(args.schedule_url)
    except (requests.RequestException, json.JSONDecodeError, ValueError) as exc:
        print(f"Failed to retrieve the CfgMgmtCamp schedule: {exc}", file=sys.stderr)
        return 1

    if args.format == "markdown":
        print(markdown_table(talks, include_time_and_room=not args.omit_time_and_room))
    else:
        print(json.dumps({"source": args.schedule_url, "talks": talks}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
