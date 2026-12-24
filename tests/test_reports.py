from __future__ import annotations

import datetime as dt
import stat
from pathlib import Path

import pytest

from tools.common.ansible_events_lib import (
    ApiError,
    MIGRATED_GROUP_NAME,
    WORLD_MAP_GROUP_NAME,
)
from tools.common.cities import ARCHIVED_CITIES, CITIES
from tools.common import reporting
from tools.meetup_pro import meetup_list_groups
from tools.reports import audit_attendees, audit_organisers, generate_all, inspect_luma_api, luma


def test_luma_event_report_flags_missing_public_map_pin_and_bad_defaults() -> None:
    report = {
        "status": "available",
        "calendar_events": {
            "event_references": [
                {
                    "name": "In person",
                    "location_type": "offline",
                    "has_map_pin": False,
                    "location_visibility": "guests-only",
                    "has_cover": False,
                    "visibility": "private",
                    "registration_open": False,
                    "show_guest_list": True,
                    "feedback_enabled": True,
                },
                {"name": "Online", "location_type": "zoom", "has_map_pin": False},
            ]
        },
        "calendar_settings": {
            "tint_color": "#000000",
            "has_cover": True,
            "has_social_preview": False,
            "event_defaults": {
                "visibility": "public",
                "show_guest_list": True,
                "feedback_email": {"enabled": True},
            },
        },
    }

    event_rows = luma._luma_event_report_rows(report)
    assert "Location: " + reporting.REPORT_ICON_NEGATIVE + " No map pin" in event_rows[0]["Setup checks"]
    assert "Guest list: " + reporting.REPORT_ICON_NEGATIVE + " Visible" in event_rows[0]["Setup checks"]
    assert "Location: " + reporting.REPORT_ICON_POSITIVE + " Online" in event_rows[1]["Setup checks"]
    setup_rows = {row["Setting"]: row["Status"] for row in luma._luma_calendar_setup_rows(report)}
    assert setup_rows["Tint"].startswith(reporting.REPORT_ICON_NEGATIVE)
    assert setup_rows["Social preview"] == reporting.REPORT_ICON_NEGATIVE + " Missing"
    assert setup_rows["Default visibility"].startswith(reporting.REPORT_ICON_NEGATIVE)
    assert setup_rows["Display mode"].startswith("❓")


def test_luma_event_report_keeps_omitted_location_fields_unknown() -> None:
    rows = luma._luma_event_report_rows(
        {
            "status": "available",
            "calendar_events": {
                "event_references": [
                    {"name": "No location fields", "location_type": "offline"},
                    {"name": "Pin only", "location_type": "offline", "has_map_pin": True},
                ]
            },
        }
    )

    assert "Location: ❓ Map pin status not returned" in rows[0]["Setup checks"]
    assert "Location: ❓ Venue visibility not returned" in rows[1]["Setup checks"]

    setup = {row["Setting"]: row["Status"] for row in luma._luma_calendar_setup_rows({"calendar_settings": {}})}
    assert setup["Calendar location"] == "❓ Not returned"
    assert setup["Cover image"] == "❓ Not returned"


def test_luma_api_event_summary_keeps_location_status_without_coordinates() -> None:
    summary = inspect_luma_api._public_summary(
        [
            {
                "id": "evt-safe",
                "name": "Venue event",
                "coordinate": {"latitude": 51.5, "longitude": -0.1},
                "geo_address_json": {"city": "London", "address": "Private venue details"},
                "location_type": "offline",
                "location_visibility": "public",
                "cover_url": "https://images.lumacdn.com/event-cover.png",
                "feedback_email": {"enabled": False},
            }
        ],
        {"coordinate", "geo_address_json", "location_type", "location_visibility"},
        "events",
    )

    event = summary["event_references"][0]
    assert event["has_map_pin"] is True
    assert event["location_type"] == "offline"
    assert event["feedback_enabled"] is False
    assert "coordinate" not in event
    assert "geo_address_json" not in event
    assert "Private venue details" not in str(summary)


def test_city_coverage_counts_only_active_registry_groups() -> None:
    london = next(city for city in CITIES if city.slug == "london")
    nova = next(city for city in CITIES if city.slug == "nova")
    archived = next(city for city in ARCHIVED_CITIES if city.slug == "brisbane")

    organiser_rows = [
        {"Organiser groups": [london.organiser_group, archived.organiser_group]},
        {"Organiser groups": [london.organiser_group, nova.organiser_group]},
    ]
    attendee_rows = [
        {"Attendee group": [london.attendee_group], "Members": "3"},
        {"Attendee group": [nova.attendee_group], "Members": "0"},
        {"Attendee group": [archived.attendee_group], "Members": "7"},
    ]

    assert generate_all._city_organiser_coverage(organiser_rows) == (2, len(CITIES))
    assert generate_all._city_attendee_coverage(attendee_rows) == (1, len(CITIES))


def test_progress_overview_labels_coverage_as_registered_cities() -> None:
    overview = generate_all.progress_overview_html(
        organiser_coverage=(7, len(CITIES)),
        member_coverage=(15, len(CITIES)),
        attendee_group_members=24,
        migrated_members=0,
        events=[],
        timeline_available=False,
        timeline_issue="No timeline data.",
        generated_at=dt.datetime(2026, 12, 5, tzinfo=dt.UTC),
    )

    assert "Cities with 1+ organiser" in overview
    assert "Cities with attendee group members" in overview
    assert "Members in attendee groups" in overview
    assert "24" in overview
    assert "Sum across meetup-attendee-* groups" in overview
    assert '<span class="metric-breakdown-label">Day</span>' in overview
    assert '<strong class="metric-breakdown-value">N/A</strong>' in overview
    assert '<span class="metric-breakdown-label">Week</span>' in overview
    assert '<span class="metric-breakdown-label">Month</span>' in overview
    assert overview.count('<p class="metric-label">Meetup Pro redeemers</p>') == 1
    assert "of registered cities" in overview
    assert "Meetup Pro source groups" not in overview


def test_progress_overview_shows_redeemer_period_labels_and_values_in_columns() -> None:
    overview = generate_all.progress_overview_html(
        organiser_coverage=(7, len(CITIES)),
        member_coverage=(15, len(CITIES)),
        attendee_group_members=24,
        migrated_members=3,
        events=[],
        timeline_available=True,
        timeline_issue=None,
        generated_at=dt.datetime(2026, 12, 5, tzinfo=dt.UTC),
    )

    assert (
        '<span class="metric-breakdown-label">Day</span><strong class="metric-breakdown-value">0</strong>' in overview
    )
    assert (
        '<span class="metric-breakdown-label">Week</span><strong class="metric-breakdown-value">0</strong>' in overview
    )
    assert (
        '<span class="metric-breakdown-label">Month</span><strong class="metric-breakdown-value">0</strong>' in overview
    )


def test_luma_contact_growth_chart_uses_shared_daily_graph_legend_styles() -> None:
    chart = luma._luma_contact_growth_chart(
        [
            {
                "Month (UTC)": "December 2026",
                "Records created": "3",
                "Cumulative current records": "8",
            }
        ]
    )

    assert "<title>Luma contact record growth and cumulative total</title>" in chart
    assert 'class="daily-chart"' in chart
    assert 'class="series-new"' in chart
    assert 'class="series-cumulative"' in chart
    assert 'class="cumulative-axis"' in chart
    assert "<circle" not in chart
    assert chart.count('class="grid-line"') == 4
    assert chart.count('class="cumulative-axis-label"') == 5


def test_list_discourse_groups_paginates_and_keeps_empty_group_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = iter(
        [
            {"groups": [{"name": "one"}]},
            {"groups": [{"name": "two"}]},
            {"groups": []},
        ]
    )
    requests: list[tuple[str, dict[str, object]]] = []

    def get_json(endpoint: str, **params: object) -> dict[str, object]:
        requests.append((endpoint, params))
        return next(responses)

    monkeypatch.setattr(reporting, "discourse_get_json", get_json)

    assert reporting.list_discourse_groups() == [{"name": "one"}, {"name": "two"}]
    assert requests == [("groups.json", {"page": 0}), ("groups.json", {"page": 1}), ("groups.json", {"page": 2})]


def test_group_member_usernames_paginates_deduplicates_and_accepts_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = iter(
        [
            {
                "members": [{"username": f"user-{i}"} for i in range(reporting.GROUP_MEMBERS_PAGE_SIZE)],
                "meta": {"total": reporting.GROUP_MEMBERS_PAGE_SIZE + 2, "offset": 0, "limit": 200},
            },
            {
                "members": [{"username": "user-200"}, {"username": "last"}],
                "meta": {"total": reporting.GROUP_MEMBERS_PAGE_SIZE + 2, "offset": 200, "limit": 200},
            },
        ]
    )
    requests: list[tuple[str, dict[str, object]]] = []

    def get_json(endpoint: str, **params: object) -> dict[str, object]:
        requests.append((endpoint, params))
        return next(responses)

    monkeypatch.setattr(reporting, "discourse_get_json", get_json)

    usernames = reporting.group_member_usernames("meetup-attendee-new-york")

    assert len(usernames) == reporting.GROUP_MEMBERS_PAGE_SIZE + 2
    assert requests == [
        ("groups/meetup-attendee-new-york/members.json", {"offset": 0, "limit": 200}),
        ("groups/meetup-attendee-new-york/members.json", {"offset": 200, "limit": 200}),
    ]

    monkeypatch.setattr(
        reporting,
        "discourse_get_json",
        lambda *_args, **_kwargs: {"members": [], "meta": {"total": 0, "offset": 0, "limit": 200}},
    )
    assert reporting.group_member_usernames("empty") == set()


def test_group_member_usernames_rejects_malformed_member(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        reporting,
        "discourse_get_json",
        lambda *_args, **_kwargs: {"members": [{}], "meta": {"total": 1, "offset": 0, "limit": 200}},
    )

    with pytest.raises(ApiError, match="without a username"):
        reporting.group_member_usernames("organisers")


def test_group_members_by_name_deduplicates_group_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[str] = []

    def members(group_name: str) -> set[str]:
        requests.append(group_name)
        return {group_name}

    monkeypatch.setattr(reporting, "group_member_usernames", members)

    assert reporting.group_members_by_name(["london", "paris", "london"]) == {
        "london": {"london"},
        "paris": {"paris"},
    }
    assert requests == ["london", "paris"]
    assert reporting.usernames_for_groups(["london", "paris"], {"london": {"alice"}, "paris": {"alice", "bob"}}) == {
        "alice",
        "bob",
    }
    assert reporting.usernames_for_groups([], {}) == set()


def test_run_data_explorer_query_validates_result_and_uses_shared_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, object]]] = []

    def request(method: str, endpoint: str, payload: dict[str, object]) -> dict[str, object]:
        calls.append((method, endpoint, payload))
        return {"success": True, "columns": ["user_id", "username"], "rows": [[1, "alice"]], "result_count": 1}

    monkeypatch.setattr(reporting, "discourse_req", request)

    assert reporting.run_data_explorer_query(39, ["user_id", "username"]) == [{"user_id": 1, "username": "alice"}]
    assert calls == [
        (
            "POST",
            "admin/plugins/explorer/queries/39/run.json",
            {"params": "{}", "limit": reporting.DATA_EXPLORER_RESULT_LIMIT},
        )
    ]


def test_run_data_explorer_query_rejects_truncated_results(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        reporting,
        "discourse_req",
        lambda *_args, **_kwargs: {
            "success": True,
            "columns": ["user_id"],
            "rows": [[1]],
            "result_count": 2,
        },
    )

    with pytest.raises(ApiError, match="returned 1 of 2 rows"):
        reporting.run_data_explorer_query(39, ["user_id"])


def test_user_audit_rows_validate_and_join_by_user_id() -> None:
    rows = [
        {
            "user_id": 7,
            "username": "Alice",
            "created_at": "2026-10-25 12:00:00 UTC",
            "last_seen_at": None,
            "speaker_badge_award_count": "1",
            "organiser_badge_award_count": 0,
            "attendee_badge_award_count": 2,
            "migrated_badge_award_count": 0,
        }
    ]

    by_id = audit_attendees.user_audit_by_id(rows)
    joined = audit_attendees.user_audit_for_memberships(
        [_membership_row(1, "meetup-attendee-london", 7, "Alice")], by_id
    )

    assert joined["Alice"]["created_at"] == dt.datetime(2026, 10, 25, 12, tzinfo=dt.UTC)
    assert joined["Alice"]["speaker_badge_award_count"] == 1

    with pytest.raises(ApiError, match="duplicate user ID"):
        audit_attendees.user_audit_by_id([*rows, *rows])
    with pytest.raises(ApiError, match="mismatched identity"):
        audit_attendees.user_audit_for_memberships(
            [_membership_row(1, "meetup-attendee-london", 7, "different")], by_id
        )


def test_fetch_all_groups_paginates_and_preserves_member_counts() -> None:
    class MeetupClient:
        def __init__(self) -> None:
            self.responses = iter(
                [
                    {
                        "data": {
                            "proNetwork": {
                                "groupsSearch": {
                                    "totalCount": 2,
                                    "edges": [
                                        {
                                            "node": {
                                                "id": "1",
                                                "name": "Ansible London",
                                                "memberships": {"totalCount": 25},
                                            }
                                        }
                                    ],
                                    "pageInfo": {"hasNextPage": True, "endCursor": "next"},
                                }
                            }
                        }
                    },
                    {
                        "data": {
                            "proNetwork": {
                                "groupsSearch": {
                                    "totalCount": 2,
                                    "edges": [
                                        {
                                            "node": {
                                                "id": "2",
                                                "name": "Ansible Buenos Aires",
                                                "memberships": {"totalCount": 12},
                                            }
                                        }
                                    ],
                                    "pageInfo": {"hasNextPage": False},
                                }
                            }
                        }
                    },
                ]
            )
            self.variables: list[dict[str, object]] = []

        def graphql(self, _query: str, variables: dict[str, object]) -> dict[str, object]:
            self.variables.append(variables)
            return next(self.responses)

    client = MeetupClient()

    groups = meetup_list_groups.fetch_all_groups(client)

    assert [group["members"] for group in groups] == [25, 12]
    assert [variables["cursor"] for variables in client.variables] == [None, "next"]


def test_fetch_all_groups_rejects_missing_member_count() -> None:
    class MeetupClient:
        def graphql(self, _query: str, _variables: dict[str, object]) -> dict[str, object]:
            return {
                "data": {
                    "proNetwork": {
                        "groupsSearch": {
                            "totalCount": 1,
                            "edges": [{"node": {"id": "1", "name": "Ansible London", "memberships": None}}],
                            "pageInfo": {"hasNextPage": False},
                        }
                    }
                }
            }

    with pytest.raises(RuntimeError, match="invalid member count"):
        meetup_list_groups.fetch_all_groups(MeetupClient())


def test_write_private_html_creates_restricted_file_and_refuses_overwrite(tmp_path: Path) -> None:
    destination = tmp_path / "report.html"
    reporting.write_private_html("<html>audit</html>", destination)

    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert destination.read_text(encoding="utf-8") == "<html>audit</html>"
    with pytest.raises(FileExistsError):
        reporting.write_private_html("<html>replacement</html>", destination)

    reporting.write_private_html("<html>replacement</html>", destination, overwrite=True)
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert destination.read_text(encoding="utf-8") == "<html>replacement</html>"


def test_html_report_has_toc_anchors_and_sorted_bullet_cells() -> None:
    section = reporting.ReportSection(
        "Organisers & groups",
        "organisers",
        ["Groups", "Locations", "Username", "Invite"],
        [
            {
                "Groups": ["zeta", "Alpha"],
                "Locations": ["Paris", "London"],
                "Username": "<alice>",
                "Invite": reporting.ReportLink('Join "Ansible"', 'https://forum.ansible.com/invites/key?x="y"'),
            }
        ],
    )
    document = reporting.render_html_report(
        "Audit & report", [section], generated_at=dt.datetime(2026, 10, 26, tzinfo=dt.UTC)
    )

    assert '<a href="#organisers">Organisers &amp; groups</a>' in document
    assert '<h2 id="organisers">Organisers &amp; groups<a class="heading-anchor"' in document
    assert '<svg aria-hidden="true" viewBox="0 0 24 24"' in document
    assert document.count('class="heading-anchor"') == 1
    assert '<h1 id="report-title">Audit &amp; report' in document
    assert '<h2 id="contents-heading">Contents' in document
    assert "Back to table of contents" not in document
    assert document.index("<footer>") > document.index("<table>")
    assert "Generated 2026-10-26 00:00:00 UTC" in document
    assert "<li>Alpha</li><li>zeta</li>" in document
    assert "<li>London</li><li>Paris</li>" in document
    assert "&lt;alice&gt;" in document
    assert '<a href="https://forum.ansible.com/invites/key?x=&quot;y&quot;">Join &quot;Ansible&quot;</a>' in document
    assert "<ul><li>None</li></ul>" not in document


def test_attendee_group_names_accepts_only_lowercase_alpha_city_slugs() -> None:
    groups = [
        {"name": "meetup-attendee-london"},
        {"name": "meetup-attendee-newyork"},
        {"name": "meetup-attendee-new-york"},
        {"name": "meetup-attendee-London"},
        {"name": "meetup-attendee-"},
        {"name": "unrelated"},
    ]

    assert audit_attendees.attendee_group_names(groups) == [
        "meetup-attendee-london",
        "meetup-attendee-newyork",
    ]


def test_invite_link_redemptions_reports_status_and_deduplicates_users(monkeypatch: pytest.MonkeyPatch) -> None:
    now = dt.datetime(2026, 10, 30, tzinfo=dt.UTC)
    metadata = {
        "london-key": {
            "description": "Join Ansible London",
            "url": "https://forum.ansible.com/invites/london-key",
            "groups": {"meetup-attendee-london", MIGRATED_GROUP_NAME},
            "list_status": "pending",
            "created_at": now - dt.timedelta(days=1),
            "expires_at": now + dt.timedelta(days=2),
            "max_redemptions_allowed": 5000,
            "redemption_count": 1,
            "expired": False,
            "grants_admin": False,
            "grants_moderator": False,
        },
        "expired-key": {
            "description": "Join Ansible Buenos Aires",
            "url": "https://forum.ansible.com/invites/expired-key",
            "groups": {"meetup-attendee-buenosaires", MIGRATED_GROUP_NAME},
            "list_status": "expired",
            "created_at": now - dt.timedelta(days=3),
            "expires_at": now - dt.timedelta(days=1),
            "max_redemptions_allowed": 5000,
            "redemption_count": 2,
            "expired": True,
            "grants_admin": False,
            "grants_moderator": False,
        },
        "misconfigured-key": {
            "description": "Join Ansible London (old configuration)",
            "url": "https://forum.ansible.com/invites/misconfigured-key",
            "groups": {"meetup-attendee-london", MIGRATED_GROUP_NAME},
            "list_status": "pending",
            "created_at": now - dt.timedelta(days=3),
            "expires_at": now + dt.timedelta(days=1),
            "max_redemptions_allowed": 5000,
            "redemption_count": 0,
            "expired": False,
            "grants_admin": True,
            "grants_moderator": False,
        },
        "world-map-key": {
            "description": "World Map invite: London",
            "url": "https://forum.ansible.com/invites/world-map-key",
            "groups": {"meetup-attendee-london", WORLD_MAP_GROUP_NAME},
            "list_status": "pending",
            "created_at": now - dt.timedelta(hours=12),
            "expires_at": now + dt.timedelta(days=10),
            "max_redemptions_allowed": 5000,
            "redemption_count": 2,
            "expired": False,
            "grants_admin": False,
            "grants_moderator": False,
        },
        "bad-world-map-key": {
            "description": "World Map invite: London",
            "url": "https://forum.ansible.com/invites/bad-world-map-key",
            "groups": {"meetup-attendee-london", WORLD_MAP_GROUP_NAME, MIGRATED_GROUP_NAME},
            "list_status": "pending",
            "created_at": now - dt.timedelta(hours=10),
            "expires_at": now + dt.timedelta(days=10),
            "max_redemptions_allowed": 5000,
            "redemption_count": 1,
            "expired": False,
            "grants_admin": False,
            "grants_moderator": False,
        },
    }
    records = [
        {
            "invitee": invitee,
            "inviter": "gundalow",
            "invite_key": key,
            "redeemed_at": now.isoformat(),
            "account_created_at": now.isoformat(),
        }
        for invitee, key in [
            ("Alice", "london-key"),
            ("alice", "london-key"),
            ("Bob", "expired-key"),
            ("Alice", "world-map-key"),
            ("ALICE", "world-map-key"),
            ("Charlie", "bad-world-map-key"),
        ]
    ]
    monkeypatch.setattr(audit_attendees, "run_data_explorer_query", lambda *_args, **_kwargs: records)
    monkeypatch.setattr(audit_attendees, "invite_metadata_by_key", lambda: metadata)

    invite_report = audit_attendees.invite_link_redemptions(
        [MIGRATED_GROUP_NAME, WORLD_MAP_GROUP_NAME, "meetup-attendee-london", "meetup-attendee-buenosaires"],
        now=now,
    )
    users_by_group = invite_report.users_by_group
    users_by_source = invite_report.users_by_source
    rows = invite_report.rows

    rows_by_invite = {row["Invite"]: row for row in rows}
    london = rows_by_invite["Join Ansible London"]
    world_map_london = next(row for row in rows if row["Groups"] == ["meetup-attendee-london", WORLD_MAP_GROUP_NAME])
    bad_world_map_london = next(
        row for row in rows if row["Groups"] == ["meetup-attendee-london", MIGRATED_GROUP_NAME, WORLD_MAP_GROUP_NAME]
    )
    buenos_aires = rows_by_invite["Join Ansible Buenos Aires"]
    misconfigured = rows_by_invite["Join Ansible London (old configuration)"]
    assert users_by_group["meetup-attendee-london"] == {"alice", "charlie"}
    assert users_by_group["meetup-attendee-buenosaires"] == {"bob"}
    assert users_by_group[WORLD_MAP_GROUP_NAME] == {"alice", "charlie"}
    assert users_by_source[audit_attendees.WORLD_MAP_INVITE_SOURCE]["meetup-attendee-london"] == {
        "alice",
        "charlie",
    }
    assert users_by_source[audit_attendees.MEETUP_PRO_INVITE_SOURCE]["meetup-attendee-london"] == {"alice"}
    assert london["Link status (API)"] == "✅ Active (API)"
    assert isinstance(london["Invite"], reporting.ReportLink)
    assert london["Invite"].href == "https://forum.ansible.com/invites/london-key"
    assert london["Group / role check"] == "✅ Correct"
    assert london["Redemptions / limit"] == "1 / 5000"
    assert london["Remaining uses"] == "4999"
    assert london["Unique redemptions"] == "1"
    assert buenos_aires["Link status (API)"] == "❌ Expired"
    assert misconfigured["Group / role check"] == "❌ Check configuration"
    assert london["Source"] == "Meetup Pro"
    assert london["Group / role check"] == "✅ Correct"
    assert london["Redemptions / limit"] == "1 / 5000"
    assert london["Remaining uses"] == "4999"
    assert london["Unique redemptions"] == "1"
    assert world_map_london["Source"] == "World Map"
    assert world_map_london["Group / role check"] == "✅ Correct"
    assert world_map_london["Unique redemptions"] == "1"
    assert bad_world_map_london["Source"] == "World Map"
    assert bad_world_map_london["Group / role check"] == "❌ Check configuration"


def test_registered_invite_is_reported_and_counted_even_when_tracking_group_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = dt.datetime(2026, 10, 30, tzinfo=dt.UTC)
    metadata = {
        "world-map-key": {
            "description": "World Map invite: London",
            "url": "https://forum.ansible.com/invites/world-map-key",
            "groups": {"meetup-attendee-london"},
            "list_status": "pending",
            "created_at": now,
            "expires_at": now + dt.timedelta(days=10),
            "max_redemptions_allowed": 5000,
            "redemption_count": 1,
            "expired": False,
            "grants_admin": False,
            "grants_moderator": False,
        }
    }
    monkeypatch.setattr(
        audit_attendees,
        "run_data_explorer_query",
        lambda *_args, **_kwargs: [
            {
                "invitee": "Alice",
                "inviter": "gundalow",
                "invite_key": "world-map-key",
                "redeemed_at": now.isoformat(),
                "account_created_at": now.isoformat(),
            }
        ],
    )
    monkeypatch.setattr(audit_attendees, "invite_metadata_by_key", lambda: metadata)

    report = audit_attendees.invite_link_redemptions(["meetup-attendee-london"], now=now)

    assert len(report.events) == 1
    assert report.events[0].source == audit_attendees.WORLD_MAP_INVITE_SOURCE
    assert report.users_by_source[audit_attendees.WORLD_MAP_INVITE_SOURCE]["meetup-attendee-london"] == {"alice"}
    assert len(report.rows) == 1
    assert report.rows[0]["Group / role check"] == "❌ Check configuration"


def test_unregistered_legacy_invite_title_is_not_counted_as_source_redemption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = dt.datetime(2026, 10, 30, tzinfo=dt.UTC)
    metadata = {
        "legacy-key": {
            "description": "Join Ansible London (old configuration)",
            "url": "https://forum.ansible.com/invites/legacy-key",
            "groups": {"meetup-attendee-london", MIGRATED_GROUP_NAME},
            "list_status": "pending",
            "created_at": now,
            "expires_at": now + dt.timedelta(days=10),
            "max_redemptions_allowed": 5000,
            "redemption_count": 1,
            "expired": False,
            "grants_admin": False,
            "grants_moderator": False,
        }
    }
    monkeypatch.setattr(
        audit_attendees,
        "run_data_explorer_query",
        lambda *_args, **_kwargs: [
            {
                "invitee": "Alice",
                "inviter": "gundalow",
                "invite_key": "legacy-key",
                "redeemed_at": now.isoformat(),
                "account_created_at": now.isoformat(),
            }
        ],
    )
    monkeypatch.setattr(audit_attendees, "invite_metadata_by_key", lambda: metadata)

    report = audit_attendees.invite_link_redemptions(["meetup-attendee-london"], now=now)

    assert report.events == []
    assert report.users_by_source[audit_attendees.MEETUP_PRO_INVITE_SOURCE]["meetup-attendee-london"] == set()
    assert report.rows[0]["Group / role check"] == "❌ Check configuration"


def test_unmatched_invite_row_reports_distinct_people_not_raw_redemption_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = [
        {"invitee": "Alice", "inviter": "gundalow", "invite_key": "missing-key"},
        {"invitee": "alice", "inviter": "gundalow", "invite_key": "missing-key"},
    ]
    monkeypatch.setattr(audit_attendees, "run_data_explorer_query", lambda *_args, **_kwargs: records)
    monkeypatch.setattr(audit_attendees, "invite_metadata_by_key", lambda: {})

    report = audit_attendees.invite_link_redemptions([])

    assert report.rows[0]["Unique redemptions"] == "1"
    assert report.timeline_issue is not None and "2 redemption row(s)" in report.timeline_issue


def test_attendee_report_counts_cumulative_account_age_and_invite_percentage(monkeypatch: pytest.MonkeyPatch) -> None:
    now = dt.datetime(2026, 10, 25, 12, tzinfo=dt.UTC)
    memberships = {
        "meetup-attendee-london": {"alice", "bob", "unknown"},
        "meetup-attendee-paris": {"alice", "charlie"},
        "meetup-attendee-empty": set(),
    }
    created = {
        "alice": now - dt.timedelta(hours=12),
        "bob": now - dt.timedelta(days=2),
        "charlie": now - dt.timedelta(days=11),
        "unknown": None,
    }
    rows = audit_attendees.build_report(
        list(memberships),
        {"alice", "charlie"},
        invite_users_by_source={
            audit_attendees.MEETUP_PRO_INVITE_SOURCE: {
                "meetup-attendee-london": {"alice"},
                "meetup-attendee-paris": {"alice", "charlie"},
                "meetup-attendee-empty": set(),
            },
            audit_attendees.WORLD_MAP_INVITE_SOURCE: {
                "meetup-attendee-london": {"alice"},
                "meetup-attendee-paris": set(),
                "meetup-attendee-empty": set(),
            },
        },
        now=now,
        members_by_group={**memberships, "unused-group": {"not-a-report-member"}},
        user_audit_by_username={username: {"created_at": value} for username, value in created.items()},
    )
    london, paris, empty = rows

    assert london["Attendee group"] == ["meetup-attendee-london"]
    assert london["Members"] == "3"
    assert london["Accounts created in past 1 day(s)"] == "1"
    assert london["Accounts created in past 2 day(s)"] == "2"
    assert london["Accounts created in past 10 day(s)"] == "2"
    assert london["Meetup Pro invite-link members (%)"] == "33.3%"
    assert london["World Map invite-link members"] == "1"
    assert london["World Map invite-link members (%)"] == "33.3%"
    assert paris["Members"] == "2"
    assert paris["Meetup Pro invite-link members"] == "2"
    assert paris["Meetup Pro invite-link members (%)"] == "100.0%"
    assert empty["Members"] == "0"
    assert empty["Meetup Pro invite-link members (%)"] == "N/A"
    assert empty["World Map invite-link members (%)"] == "N/A"


def test_world_map_tracking_group_report_counts_current_redeemers() -> None:
    row = audit_attendees.build_world_map_group_report({"alice", "bob", "charlie"}, {"alice", "ALICE", "unknown"})

    assert row == {
        "Tracking group": [WORLD_MAP_GROUP_NAME],
        "Status": "✅ Provisioned",
        "Members": "3",
        "Members who redeemed a World Map invite": "1",
        "World Map invite-link members (%)": "33.3%",
    }


def test_meetup_pro_comparison_splits_current_city_members_by_invite_source() -> None:
    rows = generate_all.meetup_group_rows(
        {"groups": [{"name": "Ansible London", "city": "London", "country": "UK", "members": 10}]},
        ["meetup-attendee-london"],
        {"meetup-attendee-london": {"alice", "bob"}},
        {
            audit_attendees.MEETUP_PRO_INVITE_SOURCE: {"meetup-attendee-london": {"alice"}},
            audit_attendees.WORLD_MAP_INVITE_SOURCE: {"meetup-attendee-london": {"bob", "outside"}},
        },
    )

    assert rows[0]["Current members who redeemed Meetup Pro city link"] == "1"
    assert rows[0]["Current members who redeemed World Map city link"] == "1"


def test_meetup_pro_comparison_matches_diacritic_city_names_to_registered_slugs() -> None:
    rows = generate_all.meetup_group_rows(
        {"groups": [{"name": "Ansible São Paulo", "city": "São Paulo", "country": "Brazil", "members": 4}]},
        ["meetup-attendee-saopaulo"],
        {"meetup-attendee-saopaulo": {"alice"}},
        {audit_attendees.WORLD_MAP_INVITE_SOURCE: {"meetup-attendee-saopaulo": {"alice"}}},
    )

    assert rows[0]["Forum attendee group"] == "meetup-attendee-saopaulo"
    assert rows[0]["Current members who redeemed World Map city link"] == "1"


def test_attendee_badges_report_counts_awards_per_group() -> None:
    groups = ["meetup-attendee-london", "meetup-attendee-paris", MIGRATED_GROUP_NAME]
    members = {
        "meetup-attendee-london": {"alice", "bob"},
        "meetup-attendee-paris": {"alice"},
        MIGRATED_GROUP_NAME: {"bob"},
    }
    user_audit = {
        "alice": {"attendee_badge_award_count": 2, "migrated_badge_award_count": 0},
        "bob": {"attendee_badge_award_count": 0, "migrated_badge_award_count": 1},
    }
    rows = audit_attendees.build_badges_report(groups, members_by_group=members, user_audit_by_username=user_audit)
    assert rows[0] == {
        "Group": ["meetup-attendee-london"],
        "Members": "2",
        "Meetup attendee badge awards": "2",
        "Meetup migrated badge awards": "1",
    }
    assert rows[1]["Meetup attendee badge awards"] == "2"
    assert rows[2]["Meetup migrated badge awards"] == "1"


def test_attendee_account_timestamp_parsing() -> None:
    assert reporting.parse_utc_timestamp("2026-10-25T12:00:00Z") == dt.datetime(2026, 10, 25, 12, tzinfo=dt.UTC)
    assert reporting.parse_utc_timestamp("2026-10-25 12:00:00 UTC") == dt.datetime(2026, 10, 25, 12, tzinfo=dt.UTC)
    assert reporting.parse_utc_timestamp("not a timestamp") is None
    assert reporting.parse_utc_timestamp(None) is None


def _membership_row(group_id: int, group_name: str, user_id: int, username: str) -> dict[str, object]:
    return {
        "group_id": group_id,
        "group_name": group_name,
        "user_id": user_id,
        "username": username,
        "active": True,
        "staged": False,
        "suspended_at": None,
        "suspended_till": None,
        "silenced_till": None,
        "is_currently_suspended": False,
        "is_currently_silenced": False,
    }


def test_organiser_memberships_deduplicate_query_rows_and_skip_other_groups() -> None:
    rows = [
        _membership_row(1, "meetup-organisers-london", 10, "alice"),
        _membership_row(2, "meetup-organisers-paris", 10, "alice"),
        _membership_row(2, "meetup-organisers-paris", 11, "bob"),
        _membership_row(3, "unrelated", 12, "other"),
    ]

    assert audit_organisers.organizer_memberships(rows) == {
        10: {"username": "alice", "groups": {"meetup-organisers-london", "meetup-organisers-paris"}},
        11: {"username": "bob", "groups": {"meetup-organisers-paris"}},
    }


def test_other_group_memberships_excludes_system_and_organiser_groups() -> None:
    rows = [
        _membership_row(1, "everyone", 1, "alice"),
        _membership_row(2, "trust_level_2", 1, "alice"),
        _membership_row(3, "meetup-organisers-london", 1, "alice"),
        _membership_row(4, "community-team", 1, "alice"),
    ]

    assert audit_organisers.other_group_memberships(rows, {1}) == {1: {"community-team"}}


def test_organiser_report_uses_query_38_and_39_for_report_fields() -> None:
    review = {
        "user_id": 123,
        "username": "alice",
        "organiser_group_names": "meetup-organisers-london",
        "active": True,
        "staged": False,
        "suspended_at": None,
        "suspended_till": None,
        "silenced_till": "2026-12-10T00:00:00Z",
        "is_currently_suspended": False,
        "is_currently_silenced": True,
        "second_factor_enabled": False,
        "review_reasons": "currently silenced, 2FA not enabled",
    }
    user_audit = {
        "alice": {
            "user_id": 123,
            "username": "alice",
            "created_at": dt.datetime(2024, 1, 1, tzinfo=dt.UTC),
            "last_seen_at": None,
            "speaker_badge_award_count": 1,
            "organiser_badge_award_count": 0,
            "attendee_badge_award_count": 1,
            "migrated_badge_award_count": 0,
        }
    }

    organiser_rows, review_rows = audit_organisers.build_report(
        [_membership_row(1, "meetup-organisers-london", 123, "alice")], [review], user_audit
    )

    assert organiser_rows[0]["2FA"] == reporting.REPORT_ICON_NEGATIVE
    assert organiser_rows[0]["Badges (speaker / organiser / attendee)"] == (
        reporting.REPORT_ICON_POSITIVE + reporting.REPORT_ICON_NEGATIVE + reporting.REPORT_ICON_POSITIVE
    )
    assert organiser_rows[0]["Account created"] == "2024-01-01T00:00:00.000Z"
    assert organiser_rows[0]["Last seen"] == "Unknown"
    assert review_rows[0]["Currently silenced"] == "Yes"
    assert review_rows[0]["2FA"] == reporting.REPORT_ICON_NEGATIVE
    assert review_rows[0]["Review reasons"] == "currently silenced, 2FA not enabled"


def test_organiser_report_preserves_unknown_2fa() -> None:
    review = {
        "user_id": 1,
        "username": "alice",
        "organiser_group_names": "meetup-organisers-london",
        "active": True,
        "staged": False,
        "suspended_at": None,
        "suspended_till": None,
        "silenced_till": None,
        "is_currently_suspended": False,
        "is_currently_silenced": False,
        "second_factor_enabled": None,
        "review_reasons": "2FA unknown",
    }
    user_audit = {
        "alice": {
            "user_id": 1,
            "username": "alice",
            "created_at": None,
            "last_seen_at": None,
            "speaker_badge_award_count": 0,
            "organiser_badge_award_count": 0,
            "attendee_badge_award_count": 0,
            "migrated_badge_award_count": 0,
        }
    }

    organiser_rows, review_rows = audit_organisers.build_report(
        [_membership_row(1, "meetup-organisers-london", 1, "alice")], [review], user_audit
    )
    assert organiser_rows[0]["2FA"] == "Unknown"
    assert review_rows[0]["2FA"] == "Unknown"


def test_organiser_report_uses_positive_icon_for_enabled_2fa() -> None:
    review = {
        "user_id": 1,
        "username": "alice",
        "organiser_group_names": "meetup-organisers-london",
        "active": False,
        "staged": False,
        "suspended_at": None,
        "suspended_till": None,
        "silenced_till": None,
        "is_currently_suspended": False,
        "is_currently_silenced": False,
        "second_factor_enabled": True,
        "review_reasons": "not activated",
    }
    user_audit = {
        "alice": {
            "user_id": 1,
            "username": "alice",
            "created_at": None,
            "last_seen_at": None,
            "speaker_badge_award_count": 0,
            "organiser_badge_award_count": 0,
            "attendee_badge_award_count": 0,
            "migrated_badge_award_count": 0,
        }
    }
    organiser_rows, _ = audit_organisers.build_report(
        [_membership_row(1, "meetup-organisers-london", 1, "alice")], [review], user_audit
    )
    assert organiser_rows[0]["2FA"] == reporting.REPORT_ICON_POSITIVE


def test_meetup_group_rows_match_registry_names_and_skip_non_city_groups() -> None:
    snapshot = {
        "groups": [
            {"name": "Ansible Colombia", "city": "Medellín", "country": "co", "members": 10},
            {"name": "Ansible Benelux", "city": "Amsterdam", "country": "nl", "members": 20},
            {"name": "Ansible RDU", "city": "Durham", "country": "us", "members": 30},
            {"name": "Ansible Virtual Meetups", "city": "Raleigh", "country": "us", "members": 40},
        ]
    }
    attendee_groups = [
        "meetup-attendee-medellin",
        "meetup-attendee-benelux",
        "meetup-attendee-durham",
    ]
    members_by_group = {name: {name} for name in attendee_groups}
    invite_users_by_source = {
        "Meetup Pro": {name: {name} for name in attendee_groups},
        "World Map": {},
    }

    rows = generate_all.meetup_group_rows(snapshot, attendee_groups, members_by_group, invite_users_by_source)
    rows_by_name = {row["Meetup Pro group"]: row for row in rows}

    assert rows_by_name["Ansible Colombia"]["Forum attendee group"] == "meetup-attendee-medellin"
    assert rows_by_name["Ansible Benelux"]["Forum attendee group"] == "meetup-attendee-benelux"
    assert rows_by_name["Ansible RDU"]["Forum attendee group"] == "meetup-attendee-durham"
    assert rows_by_name["Ansible Colombia"]["Current members who redeemed Meetup Pro city link"] == "1"
    assert rows_by_name["Ansible Colombia"]["Current members who redeemed World Map city link"] == "0"
    assert "Ansible Virtual Meetups" not in rows_by_name


def test_pretix_event_report_joins_orders_to_forum_sso_without_customer_pii(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def pretix_list(endpoint: str) -> list[dict[str, object]]:
        calls.append(endpoint)
        if endpoint == "events":
            return [
                {
                    "slug": "london-december",
                    "name": "Ansible London Meetup",
                    "date_from": "2026-12-21T01:00:00Z",
                    "timezone": "America/New_York",
                    "meta_data": {"forum_topic_url": "https://forum.ansible.com/t/london-meetup/123"},
                },
                {
                    "slug": "london-january",
                    "name": "Ansible London Meetup",
                    "date_from": "2027-01-21T18:00:00Z",
                    "timezone": "UTC",
                    "meta_data": {"forum_topic_url": "https://forum.ansible.com/t/london-meetup-january/124"},
                },
            ]
        if endpoint == "customers":
            return [
                {"identifier": "customer-1", "external_identifier": "forum:42"},
                {"identifier": "customer-2", "external_identifier": "forum:43"},
                {"identifier": "customer-3", "external_identifier": "forum:44"},
                {"identifier": "customer-4"},
            ]
        if endpoint == "events/london-december/orders":
            return [
                {"code": "ORDER1", "status": "p", "customer": "customer-1", "datetime": "2026-12-01T10:00:00Z"},
                {"code": "ORDER2", "status": "n", "customer": "customer-1", "datetime": "2026-12-02T10:00:00Z"},
                {"code": "ORDER3", "status": "p", "customer": "customer-2", "datetime": "2026-12-01T10:00:00Z"},
                {"code": "ORDER4", "status": "n", "customer": "customer-3", "datetime": "2026-12-01T10:00:00Z"},
                {"code": "ORDER5", "status": "p", "customer": "customer-4", "datetime": "2026-12-01T10:00:00Z"},
                {"code": "ORDER6", "status": "c", "customer": "customer-1", "datetime": "2026-12-03T10:00:00Z"},
            ]
        if endpoint == "events/london-january/orders":
            return [
                {"code": "ORDER7", "status": "p", "customer": "customer-1", "datetime": "2027-01-10T10:00:00Z"},
            ]
        if endpoint == "events/london-december/orderpositions/?has_checkin=true&ignore_status=true":
            return [
                {
                    "id": 201,
                    "order": "ORDER1",
                    "checkins": [
                        {"id": 1001, "datetime": "2026-12-20T18:01:00Z"},
                        {"id": 1002, "datetime": "2026-12-20T18:02:00Z"},
                    ],
                },
                {"id": 202, "order": "ORDER2", "checkins": [{"id": 1003, "datetime": "2026-12-20T18:03:00Z"}]},
                {"id": 203, "order": "ORDER3", "checkins": [{"id": 1004, "datetime": "2026-12-20T18:04:00Z"}]},
                {"id": 204, "order": "ORDER5", "checkins": [{"id": 1005, "datetime": "2026-12-20T18:05:00Z"}]},
            ]
        if endpoint == "events/london-january/orderpositions/?has_checkin=true&ignore_status=true":
            return []
        raise AssertionError(endpoint)

    monkeypatch.setattr(generate_all, "pretix_list_all", pretix_list)
    monkeypatch.setattr(
        generate_all,
        "discourse_categories",
        lambda **_kwargs: [{"id": 8, "name": "Events"}, {"id": 22, "name": "London"}],
    )
    monkeypatch.setattr(
        generate_all,
        "discourse_req",
        lambda _method, _endpoint: {
            "category_id": 22,
            "post_stream": {"posts": [{"custom_fields": {"event": {"luma_url": "https://luma.com/london"}}}]},
        },
    )
    audit = {
        42: {
            "username": "alice",
            "created_at": dt.datetime(2026, 12, 1, 11, tzinfo=dt.UTC),
            "last_seen_at": dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        },
        43: {
            "username": "bob",
            "created_at": dt.datetime(2024, 1, 2, tzinfo=dt.UTC),
            "last_seen_at": dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        },
        44: {"username": "carol", "created_at": None, "last_seen_at": None},
    }
    summary, sections = generate_all.pretix_event_report_data(
        audit,
        [
            {"user_id": 42, "group_name": "meetup-attendee-london"},
            {"user_id": 42, "group_name": "meetup-organisers-london"},
        ],
        {},
    )
    assert summary[0]["Event Date"] == "2026-12-20"
    assert summary[0]["RSVP count (from Pretix)"] == "5"
    assert summary[0]["Checked-in positions"] == "4"
    assert summary[0]["Linked Forum accounts checked in (unique)"] == "2"
    assert summary[0]["Unlinked checked-in positions"] == "1"
    assert summary[0]["Linked RSVP orders"] == "4"
    assert summary[0]["Unlinked RSVP orders"] == "1"
    assert summary[0]["Linked Forum accounts (unique)"] == "3"
    assert summary[0]["New Forum member RSVPs (linked accounts)"] == "1"
    assert summary[0]["Existing Forum member RSVPs (linked accounts)"] == "1"
    assert summary[0]["Forum member RSVP status unknown (linked accounts)"] == "1"
    assert summary[0]["Forum post (sub)category"].href == "https://forum.ansible.com/t/london-meetup/123"
    assert summary[0]["Luma"] == "Private"
    assert summary[0]["Luma"].href == "https://luma.com/london"
    assert summary[1]["Event Date"] == "2027-01-21"
    assert summary[1]["RSVP count (from Pretix)"] == "1"
    assert summary[1]["Checked-in positions"] == "0"
    assert summary[1]["Linked Forum accounts checked in (unique)"] == "0"
    assert summary[1]["Unlinked checked-in positions"] == "0"
    assert summary[1]["New Forum member RSVPs (linked accounts)"] == "1"
    assert summary[1]["Existing Forum member RSVPs (linked accounts)"] == "0"
    assert summary[1]["Forum member RSVP status unknown (linked accounts)"] == "0"
    assert sections[0].rows == [
        {
            "Username": "alice",
            "Date joined Forum": "2026-12-01",
            "Date most recent/active": "2026-12-01",
            "Meetup groups": ["meetup-attendee-london", "meetup-organisers-london"],
        },
        {
            "Username": "bob",
            "Date joined Forum": "2024-01-02",
            "Date most recent/active": "2026-12-01",
            "Meetup groups": [],
        },
        {
            "Username": "carol",
            "Date joined Forum": "Unknown",
            "Date most recent/active": "Unknown",
            "Meetup groups": [],
        },
    ]
    assert calls == [
        "events",
        "customers",
        "events/london-december/orders",
        "events/london-january/orders",
        "events/london-december/orderpositions/?has_checkin=true&ignore_status=true",
        "events/london-january/orderpositions/?has_checkin=true&ignore_status=true",
    ]


def test_checkin_summary_rejects_malformed_position_or_checkin_data() -> None:
    with pytest.raises(ApiError, match="without a valid order code"):
        generate_all._summarize_checked_in_positions(
            "london-february",
            [{"id": 301, "checkins": [{"id": 2001, "datetime": "2027-02-01T18:00:00Z"}]}],
            {},
        )

    with pytest.raises(ApiError, match="malformed check-in"):
        generate_all._summarize_checked_in_positions(
            "london-february",
            [{"id": 302, "order": "ORDER8", "checkins": [{"id": 2002, "datetime": "not-a-date"}]}],
            {},
        )


def test_generate_all_collects_before_writing_and_uses_shared_timestamp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    written: list[tuple[str, Path]] = []
    attendee_calls: list[list[str]] = []
    destination = tmp_path / "community.html"
    membership_rows = [
        _membership_row(1, "meetup-organisers-london", 1, "alice"),
        _membership_row(2, "meetup-attendee-london", 1, "alice"),
        _membership_row(3, MIGRATED_GROUP_NAME, 1, "alice"),
    ]
    user_audit_rows = [
        {
            "user_id": 1,
            "username": "alice",
            "created_at": "2024-01-01 00:00:00 UTC",
            "last_seen_at": "2026-10-26 00:00:00 UTC",
            "speaker_badge_award_count": 1,
            "organiser_badge_award_count": 0,
            "attendee_badge_award_count": 0,
            "migrated_badge_award_count": 0,
        }
    ]
    monkeypatch.setattr(
        luma,
        "collect_report_data",
        lambda: {
            "status": "available",
            "generated_at": "2026-12-03T16:00:00+00:00",
            "calendar_events": {
                "record_count": 1,
                "managed_event_count": 1,
                "platform_counts": {"luma": 1},
                "event_references": [
                    {
                        "name": "Community Event",
                        "event_id": "evt-safe",
                        "url": "https://luma.com/community-event",
                        "start_at": "2026-12-20T18:00:00Z",
                        "timezone": "Europe/London",
                        "platform": "luma",
                        "access": "manage",
                    }
                ],
            },
            "calendar_contacts": {
                "record_count": 2,
                "contact_created_month_counts": {"2026-11": 1, "2026-12": 1},
            },
            "guest_attribution": {
                "guest_records_scanned": 2,
                "guests_with_attribution_params": 1,
                "event_summaries": [
                    {
                        "event_id": "evt-safe",
                        "name": "Community Event",
                        "url": "https://luma.com/community-event",
                        "start_at": "2026-12-20T18:00:00Z",
                        "timezone": "Europe/London",
                        "guest_records_scanned": 2,
                        "guests_with_attribution_params": 1,
                        "attribution_param_key_counts": {"utm_source": 1},
                        "attribution_value_counts": {"utm_source": {"meetup": 1}},
                    }
                ],
            },
        },
    )
    monkeypatch.setattr(generate_all, "list_discourse_groups", lambda: [{"name": "groups"}])
    monkeypatch.setattr(generate_all, "pretix_list_all", lambda endpoint: [])
    monkeypatch.setattr(generate_all, "discourse_categories", lambda **_kwargs: [])
    monkeypatch.setattr(
        generate_all,
        "build_organiser_report",
        lambda _memberships, _reviews, _user_audit: (
            [
                {
                    "Username": "alice",
                    "Organiser groups": ["meetup-organisers-london"],
                    "2FA": reporting.REPORT_ICON_POSITIVE,
                    "Badges (speaker / organiser / attendee)": reporting.REPORT_ICON_POSITIVE
                    + reporting.REPORT_ICON_NEGATIVE * 2,
                    "Account created": "2024-01-01",
                    "Last seen": "2026-10-26",
                    "Other groups": ["CommunityTeam"],
                }
            ],
            [],
        ),
    )
    monkeypatch.setattr(
        generate_all,
        "run_data_explorer_query",
        lambda query_id, _columns: membership_rows if query_id == 37 else user_audit_rows if query_id == 39 else [],
    )
    monkeypatch.setattr(generate_all, "attendee_group_names", lambda _groups: ["meetup-attendee-london"])
    monkeypatch.setattr(
        generate_all,
        "invite_link_redemptions",
        lambda group_names, **_kwargs: audit_attendees.InviteRedemptionReport(
            {name: {"alice"} for name in group_names}, [], [], False
        ),
    )

    def build_badges(groups: list[str], **_kwargs: object) -> list[dict[str, str | list[str]]]:
        return [
            {
                "Group": [group_name],
                "Members": "1",
                "Meetup attendee badge awards": "0",
                "Meetup migrated badge awards": "1" if group_name == MIGRATED_GROUP_NAME else "0",
            }
            for group_name in groups
        ]

    monkeypatch.setattr(
        generate_all,
        "build_badges_report",
        build_badges,
    )

    def build_attendee(groups: list[str], _users: set[str], **_kwargs: object) -> list[dict[str, object]]:
        attendee_calls.append(groups)
        return [
            {
                "Attendee group": groups,
                "Members": "1",
                "Accounts created in past 1 day(s)": "0",
                "Accounts created in past 2 day(s)": "0",
                "Accounts created in past 3 day(s)": "0",
                "Accounts created in past 4 day(s)": "0",
                "Accounts created in past 5 day(s)": "0",
                "Accounts created in past 10 day(s)": "0",
                "Meetup Pro invite-link members": "1",
                "Meetup Pro invite-link members (%)": "100.0%",
                "World Map invite-link members": "1",
                "World Map invite-link members (%)": "100.0%",
            }
        ]

    monkeypatch.setattr(generate_all, "build_attendee_report", build_attendee)

    def write(content: str, path: Path, **_kwargs: object) -> None:
        written.append((content, path))

    monkeypatch.setattr(generate_all, "write_private_html", write)

    output = generate_all.generate_all_reports(destination)

    assert output == destination
    assert len(written) == 2
    content, path = written[0]
    assert path == destination
    assert written[1][0] == content
    assert written[1][1] == generate_all.LATEST_REPORT_PATH
    assert 'href="#organiser-accounts"' in content
    assert 'href="#organiser-security-status-review"' in content
    assert "Organiser security and status review" in content
    assert 'href="#migrated-attendees"' in content
    assert 'href="#event-summary"' in content
    assert "Event Summary" in content
    assert 'href="#world-map-tracking-group"' in content
    assert 'href="#attendee-groups"' in content
    assert "Attendee groups and badges" in content
    assert 'href="#dashboard">Dashboard</a>' in content
    assert "Luma progress snapshot" in content
    assert "Luma contact record growth and cumulative total" in content
    assert "Luma calendar events" in content
    assert "Luma managed-event guest aggregates" in content
    assert 'href="https://luma.com/community-event"' in content
    assert "utm_source=meetup: 1" in content
    assert content.index('href="#luma-contact-growth"') < content.index('href="#luma-calendar-events"')
    dashboard_start = content.index('<section class="progress-overview dashboard"')
    contents_start = content.index('<nav id="table-of-contents"')
    migrated_start = content.index('<section aria-labelledby="migrated-attendees">')
    assert content.index('<h2 id="dashboard-heading">Dashboard</h2>', dashboard_start) < contents_start
    assert "Luma contact record growth and cumulative total" in content[dashboard_start:contents_start]
    assert content[:contents_start].rstrip().endswith("</section>")
    assert contents_start < migrated_start
    luma_chart_start = content.index('<h4 id="luma-contact-growth-heading">')
    luma_chart_end = content.index("</svg></div>", luma_chart_start)
    luma_legend = content.index('<ul class="graph-legend" aria-label="Luma contact chart series">')
    assert luma_chart_end < luma_legend
    assert 'href="#attendee-badges"' not in content
    assert content.index('href="#migrated-attendees"') < content.index('href="#attendee-groups"')
    assert content.count("<!doctype html>") == 1
    assert "Luma calendar dashboard" not in content
    assert attendee_calls == [[MIGRATED_GROUP_NAME], ["meetup-attendee-london"]]


def test_collect_luma_report_data_requires_confirmed_calendar_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.reports import inspect_luma_api

    report_data = {
        "generated_at": "2026-12-05T12:00:00+00:00",
        "target_calendar": {"key_matches_calendar": True},
    }
    calls: list[dict[str, object]] = []

    def discover(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return report_data

    monkeypatch.setenv("LUMA_API_KEY", "safe-test-key")
    monkeypatch.setattr(inspect_luma_api, "discover", discover)

    result = luma.collect_report_data()

    assert result["status"] == "available"
    assert result["target_calendar"]["key_matches_calendar"] is True
    assert calls == [
        {
            "api_key": "safe-test-key",
            "calendar_url": inspect_luma_api.DEFAULT_CALENDAR_URL,
            "include_contacts": False,
            "contact_search_terms": [],
            "guest_event_ids": set(),
            "include_report_aggregates": True,
        }
    ]

    monkeypatch.setattr(
        inspect_luma_api,
        "discover",
        lambda **_kwargs: {"api_probe": "stopped: API key scope does not match the requested calendar"},
    )
    unavailable = luma.collect_report_data()
    assert unavailable["status"] == "unavailable"
    assert "scope does not match" in unavailable["reason"]


def test_generate_all_refuses_existing_output_before_api_requests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / "existing.html"
    destination.touch()
    monkeypatch.setattr(generate_all, "list_discourse_groups", lambda: pytest.fail("API should not be called"))

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        generate_all.generate_all_reports(destination)


def test_generate_all_api_failure_does_not_write_partial_reports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    writes: list[Path] = []
    membership_rows = [
        _membership_row(1, "meetup-attendee-london", 1, "alice"),
        _membership_row(2, MIGRATED_GROUP_NAME, 1, "alice"),
    ]
    user_audit_rows = [
        {
            "user_id": 1,
            "username": "alice",
            "created_at": "2024-01-01 00:00:00 UTC",
            "last_seen_at": None,
            "speaker_badge_award_count": 0,
            "organiser_badge_award_count": 0,
            "attendee_badge_award_count": 0,
            "migrated_badge_award_count": 0,
        }
    ]
    monkeypatch.setattr(luma, "collect_report_data", lambda: {"status": "unavailable"})
    monkeypatch.setattr(generate_all, "list_discourse_groups", lambda: [{"name": "groups"}])
    monkeypatch.setattr(generate_all, "pretix_list_all", lambda endpoint: [])
    monkeypatch.setattr(generate_all, "discourse_categories", lambda **_kwargs: [])
    monkeypatch.setattr(
        generate_all,
        "run_data_explorer_query",
        lambda query_id, _columns: membership_rows if query_id == 37 else user_audit_rows if query_id == 39 else [],
    )
    monkeypatch.setattr(generate_all, "build_organiser_report", lambda _memberships, _reviews, _user_audit: ([], []))

    def fail_attendee_report(*_args: object, **_kwargs: object) -> list[dict[str, str]]:
        raise ApiError("simulated attendee API failure")

    monkeypatch.setattr(generate_all, "attendee_group_names", lambda _groups: ["meetup-attendee-london"])
    monkeypatch.setattr(
        generate_all,
        "invite_link_redemptions",
        lambda group_names, **_kwargs: audit_attendees.InviteRedemptionReport(
            {name: {"alice"} for name in group_names}, [], [], False
        ),
    )
    monkeypatch.setattr(generate_all, "build_attendee_report", fail_attendee_report)
    monkeypatch.setattr(generate_all, "write_private_html", lambda _content, path, **_kwargs: writes.append(path))

    with pytest.raises(ApiError, match="simulated attendee API failure"):
        generate_all.generate_all_reports(tmp_path / "community.html")
    assert writes == []
