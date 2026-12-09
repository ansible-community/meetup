#!/usr/bin/env python3
"""Explain why migration invite redeemers are classified as unavailable."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import Any

from tools.common.ansible_events_lib import (
    INVITE_API_USERNAME,
    MIGRATED_GROUP_NAME,
    ApiError,
    discourse_req,
    pre_flight_checks,
    run_cli,
)
from tools.common.reporting import DATA_EXPLORER_RESULT_LIMIT as INVITE_QUERY_RESULT_LIMIT
from tools.common.reporting import parse_utc_timestamp as parse_created_at
from tools.reports.audit_attendees import (
    INVITE_REDEMPTIONS_QUERY_ID,
    classify_account_date,
    invite_metadata_by_key,
)


REQUIRED_COLUMNS = ("invitee", "inviter", "invite_key", "redeemed_at", "account_created_at")


def _write_lines(*lines: str) -> None:
    """Write CLI output without using print()."""
    sys.stdout.write("\n".join(lines) + "\n")


def first_migration_redemptions() -> tuple[list[dict[str, Any]], int, int, int]:
    """Return each invitee's first matched redemption and data-quality counters."""
    endpoint = f"admin/plugins/explorer/queries/{INVITE_REDEMPTIONS_QUERY_ID}/run.json"
    result = discourse_req(
        "POST",
        endpoint,
        {"params": "{}", "limit": INVITE_QUERY_RESULT_LIMIT},
    )
    if result.get("success") is not True or result.get("errors"):
        raise ApiError(f"Data Explorer query {INVITE_REDEMPTIONS_QUERY_ID} failed: {result.get('errors')!r}")

    columns = result.get("columns")
    rows = result.get("rows")
    if not isinstance(columns, list) or any(not isinstance(column, str) for column in columns):
        raise ApiError("Invite-redemption query returned invalid columns")
    if not isinstance(rows, list):
        raise ApiError("Invite-redemption query returned invalid rows")
    missing = [column for column in REQUIRED_COLUMNS if column not in columns]
    if missing:
        raise ApiError(f"Query {INVITE_REDEMPTIONS_QUERY_ID} is missing columns: {', '.join(missing)}")
    result_count = result.get("result_count")
    if isinstance(result_count, int) and not isinstance(result_count, bool) and result_count > len(rows):
        raise ApiError(
            f"Query returned {len(rows)} of {result_count} rows; increase its {INVITE_QUERY_RESULT_LIMIT:,} row limit"
        )

    indices = {column: columns.index(column) for column in REQUIRED_COLUMNS}
    metadata_by_key = invite_metadata_by_key()
    matched: list[dict[str, Any]] = []
    unmatched_invite_rows = 0
    invalid_redemption_dates = 0
    inviter_name = INVITE_API_USERNAME.casefold()

    for row in rows:
        if not isinstance(row, list) or len(row) < len(columns):
            raise ApiError("Invite-redemption query returned a malformed row")
        invitee, inviter, invite_key = (row[indices[name]] for name in REQUIRED_COLUMNS[:3])
        if not all(isinstance(value, str) for value in (invitee, inviter, invite_key)):
            raise ApiError("Invite-redemption query returned invalid invite identity data")
        if inviter.casefold() != inviter_name:
            continue
        metadata = metadata_by_key.get(invite_key)
        if metadata is None:
            unmatched_invite_rows += 1
            continue
        if MIGRATED_GROUP_NAME not in metadata["groups"]:
            continue

        redeemed_raw = row[indices["redeemed_at"]]
        account_raw = row[indices["account_created_at"]]
        redeemed_at = parse_created_at(redeemed_raw)
        if redeemed_at is None:
            invalid_redemption_dates += 1
            continue
        matched.append(
            {
                "invitee": invitee,
                "invite_key": invite_key,
                "redeemed_raw": redeemed_raw,
                "account_raw": account_raw,
                "redeemed_at": redeemed_at,
                "account_created_at": parse_created_at(account_raw),
            }
        )

    matched.sort(key=lambda record: record["redeemed_at"])
    first_by_invitee: dict[str, dict[str, Any]] = {}
    for record in matched:
        first_by_invitee.setdefault(record["invitee"].casefold(), record)
    return list(first_by_invitee.values()), len(matched), unmatched_invite_rows, invalid_redemption_dates


def main() -> None:
    """Print account-date categories and details for unavailable rows."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="maximum unavailable rows to print (default: 100; use 0 for none)",
    )
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit must be zero or greater")
    pre_flight_checks(require_discourse=True, require_pretix=False)

    records, matched_rows, unmatched_rows, invalid_redemption_dates = first_migration_redemptions()
    totals = {"new": 0, "existing": 0, "unknown": 0}
    unavailable: list[tuple[dict[str, Any], str, float | None]] = []
    created_after_redemption: list[tuple[dict[str, Any], str, float]] = []
    for record in records:
        category, reason = classify_account_date(record["redeemed_at"], record["account_created_at"])
        totals[category] += 1
        created_at = record["account_created_at"]
        delta_ms = (created_at - record["redeemed_at"]).total_seconds() * 1000 if created_at is not None else None
        if category == "unknown":
            unavailable.append((record, reason, delta_ms))
        elif created_at is not None and created_at > record["redeemed_at"]:
            created_after_redemption.append((record, reason, delta_ms or 0.0))

    _write_lines(
        f"Matched migration redemption rows: {matched_rows}",
        f"Unique first redeemers: {len(records)}",
        f"New account: {totals['new']}",
        f"Existing account: {totals['existing']}",
        f"Account date unavailable: {totals['unknown']}",
        f"Unmatched invite rows excluded: {unmatched_rows}",
        f"Rows with invalid redemption dates excluded: {invalid_redemption_dates}",
    )

    reasons: dict[str, int] = {}
    for _, reason, _ in unavailable:
        reasons[reason] = reasons.get(reason, 0) + 1
    for reason, count in sorted(reasons.items()):
        _write_lines(f"  {reason}: {count}")

    def print_details(title: str, entries: Sequence[tuple[dict[str, Any], str, float | None]]) -> None:
        if not args.limit or not entries:
            return
        lines = [
            f"\n{title}:",
            "invitee | invite_key | redeemed_at raw | account_created_at raw | delta ms | reason",
        ]
        for record, reason, delta_ms in entries[: args.limit]:
            delta = f"{delta_ms:+.1f}" if delta_ms is not None else "n/a"
            lines.append(
                f"{record['invitee']} | {record['invite_key']} | {record['redeemed_raw']!r} | "
                f"{record['account_raw']!r} | {delta} | {reason}"
            )
        if len(entries) > args.limit:
            lines.append(f"... {len(entries) - args.limit} more rows omitted; raise --limit to show them")
        _write_lines(*lines)

    print_details("Unavailable first-redemption details", unavailable)
    print_details("Accounts created after redemption (within the 24-hour new-account window)", created_after_redemption)


if __name__ == "__main__":
    run_cli(main)
