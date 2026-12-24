from __future__ import annotations

import importlib
import math
import re
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

from tools.common.cities import (
    ADDED_CITIES,
    ARCHIVED_CITIES,
    CITIES,
    CityInfo,
    MEETUP_PRO_CITIES,
)
from tools.common.ansible_events_lib import (
    CITY_SLUG_RE,
    DEFAULT_ITEM_PRICE,
    DISCOURSE_URL,
    EVENT_NAME_PREFIX,
    ORGANISER_TEAM_PREFIX,
    ORGANIZER_SLUG,
    PRETIX_URL,
    PRETIX_DIRECT_CHECKOUT_SETTING,
    get_city,
)


@pytest.fixture(autouse=True)
def _mock_luma_page_appearance(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.events import sync_luma

    monkeypatch.setattr(
        sync_luma,
        "_luma_page_appearance",
        lambda _url: {"theme": "legacy", "tint_color": sync_luma.LUMA_EVENT_TINT_COLOR},
    )


class TestCityInfoSlug:
    def test_lowercase(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        assert city.slug == "london"

    def test_mixed_case(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="newyork", city="New York", timezone="America/New_York")
        assert city.slug == "newyork"

    def test_invalid_slug_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            CityInfo(region="Europe", country="UK", slug="new-york", city="New York", timezone="Europe/London")


class TestCityInfoFrozen:
    def test_cannot_modify_city(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        with pytest.raises(AttributeError):
            city.city = "Manchester"  # type: ignore[misc]

    def test_cannot_modify_region(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        with pytest.raises(AttributeError):
            city.region = "Americas"  # type: ignore[misc]


class TestCityInfoCoordinates:
    def test_coordinates_must_be_a_pair(self) -> None:
        with pytest.raises(ValueError, match="both latitude and longitude"):
            CityInfo("Europe", "UK", "london", "London", "Europe/London", latitude=51.5)

    @pytest.mark.parametrize(
        ("latitude", "longitude"),
        [(91, 0), (-91, 0), (0, 181), (0, -181), (float("nan"), 0), (0, float("inf"))],
    )
    def test_coordinates_must_be_finite_and_in_range(self, latitude: float, longitude: float) -> None:
        with pytest.raises(ValueError, match="Invalid (latitude|longitude)"):
            CityInfo("Europe", "UK", "london", "London", "Europe/London", latitude, longitude)


class TestGetCity:
    def test_lowercase_slug_match(self) -> None:
        result = get_city("london")
        assert result is not None
        assert result.city == "London"

    def test_accepts_case_insensitive_input(self) -> None:
        for name in ("London", "LONDON", "lOnDoN"):
            result = get_city(name)
            assert result is not None
            assert result.slug == "london"

    def test_not_found(self) -> None:
        assert get_city("atlantis") is None

    def test_empty_string(self) -> None:
        assert get_city("") is None

    def test_partial_match_does_not_work(self) -> None:
        assert get_city("Lond") is None

    def test_leading_trailing_spaces_no_match(self) -> None:
        assert get_city(" london ") is None

    def test_returns_full_city_info(self) -> None:
        result = get_city("barcelona")
        assert result is not None
        assert result.region == "Europe"
        assert result.country == "Spain"
        assert result.timezone == "Europe/Madrid"

    def test_unregistered_city_does_not_match(self) -> None:
        assert get_city("valencia") is None


class TestLumaApiHelpers:
    def test_shared_client_restricts_hosts_and_tracks_rate_headers(self, monkeypatch):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.LumaApiClient("secret")
        request = Mock(return_value=Mock(status_code=200, headers={"X-RateLimit-Remaining": "199"}))
        monkeypatch.setattr(client.session, "request", request)

        client.request("GET", "/v1/test")

        assert request.call_args.args == ("GET", "https://public-api.luma.com/v1/test")
        assert request.call_args.kwargs["headers"] == {"x-luma-api-key": "secret"}
        assert client.request_count == 1
        assert client.latest_rate_limit_headers == {"X-RateLimit-Remaining": "199"}
        with pytest.raises(ansible_events_lib.ApiError, match="outside public-api.luma.com"):
            client.request("GET", "https://attacker.example/v1/test")
        assert request.call_count == 1

    def test_page_iterator_rejects_repeated_cursor(self):
        from tools.common import ansible_events_lib

        responses = iter([{"next_cursor": "cursor-2"}, {"next_cursor": "cursor-2"}])
        pages = ansible_events_lib.iter_luma_pages(lambda _params: next(responses), {}, resource="contacts")

        with pytest.raises(ansible_events_lib.ApiError, match="repeated cursor"):
            list(pages)


class TestDiscoursePublicRead:
    def test_topic_is_public_when_anonymous_json_request_returns_matching_topic(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=200, headers={})
        response.json.return_value = {"id": 123, "title": "Public meetup"}
        request = Mock(return_value=response)
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_PUBLIC_CLIENT, "request", request)

        assert ansible_events_lib.discourse_topic_is_public(123) is True
        request.assert_called_once_with("GET", "/t/123.json")
        assert "Api-Key" not in ansible_events_lib.DISCOURSE_PUBLIC_CLIENT.session.headers
        assert "Api-Username" not in ansible_events_lib.DISCOURSE_PUBLIC_CLIENT.session.headers

    @pytest.mark.parametrize("status_code", [401, 403, 404])
    def test_restricted_or_missing_topic_is_not_public(self, monkeypatch, status_code):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(
            ansible_events_lib.DISCOURSE_PUBLIC_CLIENT,
            "request",
            Mock(return_value=Mock(status_code=status_code, headers={})),
        )

        assert ansible_events_lib.discourse_topic_is_public(123) is False

    def test_topic_public_read_probe_retries_rate_limit(self, monkeypatch):
        from tools.common import ansible_events_lib

        limited = Mock(status_code=429, headers={"Retry-After": "0"})
        success = Mock(status_code=200, headers={})
        success.json.return_value = {"id": 123}
        request = Mock(side_effect=[limited, success])
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_PUBLIC_CLIENT, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", Mock())

        assert ansible_events_lib.discourse_topic_is_public(123) is True
        assert request.call_count == 2

    def test_topic_public_read_probe_fails_closed_for_unexpected_topic(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=200, headers={})
        response.json.return_value = {"id": 456}
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_PUBLIC_CLIENT, "request", Mock(return_value=response))

        with pytest.raises(ansible_events_lib.ApiError, match="unexpected topic"):
            ansible_events_lib.discourse_topic_is_public(123)

    def test_topic_public_read_probe_treats_login_redirect_as_private(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=302, headers={"Location": "/login?return_path=%2Ft%2F123"})
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_PUBLIC_CLIENT, "request", Mock(return_value=response))

        assert ansible_events_lib.discourse_topic_is_public(123) is False

    def test_topic_public_read_probe_rejects_cross_origin_redirect(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=302, headers={"Location": "https://attacker.example/login"})
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_PUBLIC_CLIENT, "request", Mock(return_value=response))

        with pytest.raises(ansible_events_lib.ApiError, match="outside the configured Forum origin"):
            ansible_events_lib.discourse_topic_is_public(123)


class TestLumaSync:
    @pytest.fixture(autouse=True)
    def public_forum_topic_by_default(self, monkeypatch):
        from tools.events import sync_luma

        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", lambda _topic_id: True)

    @pytest.mark.parametrize(
        ("value", "timezone", "expected"),
        [
            ("2030-03-31T01:30:00", "Europe/London", None),
            ("2030-10-27T01:30:00", "Europe/London", None),
            (
                "2030-03-31T02:30:00",
                "Europe/London",
                "2030-03-31T02:30:00+01:00",
            ),
        ],
    )
    def test_parse_datetime_rejects_nonexistent_and_ambiguous_local_times(self, value, timezone, expected):
        from tools.events import sync_luma

        parsed = sync_luma._parse_datetime(value, timezone)

        if expected is None:
            assert parsed is None
        else:
            assert parsed is not None
            assert parsed.isoformat() == expected

    def test_topic_with_invalid_local_end_time_is_marked_unsafe(self):
        from tools.events import sync_luma

        topic = {
            "id": 123,
            "title": "London meetup",
            "slug": "london-meetup",
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2030-03-31T00:30:00" end="2030-03-31T01:30:00" '
            'timezone="Europe/London" name="London meetup"]\n[/event]'
        )

        event = sync_luma._topic_event(topic, topic, raw)

        assert event is not None
        assert event.source_error == "event end date/time is invalid or falls in a DST gap/fold"

    @pytest.mark.parametrize(
        ("title", "tags", "expected_type"),
        [
            ("Ansible meetup", ["meetup"], "meetup"),
            ("Ansible conference", ["conference"], "conference"),
            ("Community meeting", ["meeting"], "meeting"),
            ("Virtual community event", ["virtual-event"], "virtual event"),
            ("Community gathering", [], "other"),
            ("Weekly Ansible meetup", ["meetup"], "recurring"),
        ],
    )
    def test_classifies_supported_event_types(self, title, tags, expected_type):
        from tools.events import sync_luma

        topic_id = 123
        topic = {
            "id": topic_id,
            "title": title,
            "tags": tags,
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }

        event = sync_luma._topic_event(topic, topic, "No event metadata")

        assert event is not None
        assert event.event_type == expected_type

    def test_extracts_raw_opening_post_from_forum_endpoint_response(self):
        from tools.events import sync_luma

        raw_response = (
            "MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\n"
            '[event start="2026-03-26T19:00:00-04:00" end="2026-03-26T21:00:00.000-04:00" '
            'timezone="America/New_York" status="public" minimal="true" name="AIOps AAP MCP Server capabilities" '
            'url="https://www.meetup.com/ansible-atlanta/events/313523351/"]\n'
            "[/event]\n\n## AIOps AAP MCP Server capabilities\n\nEvent Details:\n"
            "-------------------------\n\n"
            "Reply author | 2026-03-03 18:00:00 UTC | #2\n\nReply-only content.\n"
        )

        raw = sync_luma._opening_post_raw(raw_response)

        assert raw.startswith('[event start="2026-03-26T19:00:00-04:00"')
        assert raw.endswith("Event Details:")
        assert "MeetupBot |" not in raw
        assert "-------------------------" not in raw
        assert "Reply-only content." not in raw

    def test_raw_topic_without_opening_post_header_is_rejected(self):
        from tools.events import sync_luma

        with pytest.raises(sync_luma.ApiError, match="did not contain opening post #1"):
            sync_luma._opening_post_raw("Reply author | 2026-03-03 18:00:00 UTC | #2\n\nReply")

    def test_raw_event_block_builds_plan_and_verbose_prints_inspected_text(self, monkeypatch, capsys):
        from tools.events import sync_luma

        raw_response = (
            "MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\n"
            '[event start="2026-03-26T19:00:00-04:00" end="2026-03-26T21:00:00-04:00" '
            'timezone="America/New_York" status="public" minimal="true"]\n'
            "[/event]\n\n[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/)\n\n"
            "## AIOps AAP MCP Server capabilities\nEvent body\n"
            "-------------------------\n"
        )
        topic = {
            "id": 45418,
            "title": "Ansible-Atlanta: AIOps AAP MCP Server capabilities [2026-03-26]",
            "tags": [{"name": "meetup"}],
            "post_stream": {"posts": [{"id": 138155, "post_number": 1, "can_edit": True}]},
        }
        raw_fetch = Mock(return_value=raw_response)
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", raw_fetch)
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 2, tzinfo=sync_luma.UTC),
            selected_topic_ids={45418},
            selected_topics={45418: topic},
            verbose=True,
        )

        assert len(candidates) == 1
        event = candidates[0]
        assert event.start_at == sync_luma.datetime(2026, 3, 26, 19, tzinfo=sync_luma.ZoneInfo("America/New_York"))
        assert event.end_at == sync_luma.datetime(2026, 3, 26, 21, tzinfo=sync_luma.ZoneInfo("America/New_York"))
        assert event.timezone == "America/New_York"
        assert event.event_type == "meetup"
        assert event.action == "create"
        raw_fetch.assert_called_once_with("/raw/45418")
        output = capsys.readouterr().out
        assert "Forum raw source topic_id=45418" in output
        assert '[event start="2026-03-26T19:00:00-04:00"' in output

    def test_empty_raw_endpoint_falls_back_to_opening_post_api(self, monkeypatch, capsys):
        from tools.events import sync_luma

        topic_id = 46894
        topic = {
            "id": topic_id,
            "title": "Ansible-Minneapolis: Holiday Meetup",
            "event": {
                "start": "2026-12-17T18:30:00-06:00",
                "end": "2026-12-17T20:30:00-06:00",
                "timezone": "America/Chicago",
            },
            "post_stream": {"posts": [{"id": 142283, "post_number": 1, "can_edit": True}]},
        }
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=""))
        fallback_request = Mock(
            return_value={
                "raw": "Holiday meetup details.\n\n"
                "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/minneapolis-dec-2026/)\n\n"
                "Venue: Minneapolis Community Hub"
            }
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_req", fallback_request)
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 5, tzinfo=sync_luma.UTC),
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
            verbose=True,
        )

        assert candidates[0].raw == (
            "Holiday meetup details.\n\n"
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/minneapolis-dec-2026/)\n\n"
            "Venue: Minneapolis Community Hub"
        )
        assert candidates[0].action == "create"
        assert candidates[0].location == "Minneapolis Community Hub"
        fallback_request.assert_called_once_with("GET", "/posts/142283.json")
        assert "Holiday meetup details." in capsys.readouterr().out
        payload = sync_luma._create_payload(candidates[0])
        assert "Holiday meetup details." in payload["description_md"]
        assert "https://forum.ansible.com/t/46894" in payload["description_md"]

    def test_event_without_visible_pretix_rsvp_link_is_skipped(self, monkeypatch):
        from tools.events import sync_luma

        topic = {
            "id": 123,
            "title": "Ansible Meetup in London",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00" '
            'timezone="Europe/London"]\n[/event]\n\n'
            "## Ansible Meetup in London\n\nAgenda\n"
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        candidates = sync_luma.build_candidates(
            selected_topic_ids={123},
            selected_topics={123: topic},
        )

        assert candidates[0].action == "skip"
        assert candidates[0].reason == "Forum post has no visible Pretix RSVP link"

    def test_empty_raw_endpoint_and_post_fallback_skips_candidate(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 46894
        topic = {
            "id": topic_id,
            "title": "Ansible-Minneapolis: Holiday Meetup",
            "event": {
                "start": "2026-12-17T18:30:00-06:00",
                "end": "2026-12-17T20:30:00-06:00",
                "timezone": "America/Chicago",
            },
            "post_stream": {"posts": [{"id": 142283, "post_number": 1, "can_edit": True}]},
        }
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=""))
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock(return_value={}))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 5, tzinfo=sync_luma.UTC),
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
        )

        assert candidates[0].action == "skip"
        assert candidates[0].reason == "opening post content is empty or unavailable"

    def test_skips_when_raw_event_block_has_no_start_or_timezone(self, monkeypatch):
        from tools.events import sync_luma

        raw_response = "MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\nNo event metadata.\n"
        topic = {
            "id": 45418,
            "title": "Ansible-Atlanta: AIOps AAP MCP Server capabilities [2026-03-26]",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 138155, "post_number": 1, "can_edit": True}]},
        }

        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw_response))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))
        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 2, tzinfo=sync_luma.UTC),
            selected_topic_ids={45418},
            selected_topics={45418: topic},
        )

        assert len(candidates) == 1
        assert candidates[0].action == "skip"
        assert candidates[0].reason == "missing start date/time or timezone"

    @pytest.mark.parametrize("timezone", ["Not/A_Real_Zone", "", "../etc/passwd"])
    def test_reports_invalid_timezone_separately_from_missing_metadata(self, monkeypatch, timezone):
        from tools.events import sync_luma

        topic_id = 45418
        raw_response = (
            "MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\n"
            f'[event start="2026-03-26T19:00:00" timezone="{timezone}"]\n[/event]\n'
        )
        topic = {
            "id": topic_id,
            "title": "Ansible-Atlanta event",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 138155, "post_number": 1, "can_edit": True}]},
        }
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw_response))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 3, tzinfo=sync_luma.UTC),
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
        )

        assert candidates[0].action == "skip"
        assert candidates[0].reason == "invalid IANA timezone"

    def test_rerun_matches_existing_luma_event_by_saved_public_url(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 45418
        raw_response = (
            "MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\n"
            '[event start="2026-03-26T19:00:00-04:00" end="2026-03-26T21:00:00-04:00" '
            'timezone="America/New_York"]\n[/event]\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/)\n\n"
            "<!-- luma-sync:start -->\n\n"
            "Also listed on Luma: [View the event](https://luma.com/ansible-baq6?utm_source=forum)\n\n"
            "<!-- luma-sync:end -->\n"
        )
        topic = {
            "id": topic_id,
            "title": "Ansible-Atlanta AIOps capabilities",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 138155, "post_number": 1, "can_edit": True}]},
        }
        inventory_event = {
            "api_id": "evt-AIzYD1NpkIPijFE",
            "slug": "ansible-baq6",
            "name": topic["title"],
        }
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw_response))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[inventory_event]))
        monkeypatch.setattr(
            sync_luma,
            "_lookup_luma_by_url",
            Mock(side_effect=AssertionError("inventory match should avoid fallback lookup")),
        )
        monkeypatch.setattr(sync_luma, "_luma_event_details", Mock(return_value={"name": "old title"}))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 2, tzinfo=sync_luma.UTC),
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
        )

        assert len(candidates) == 1
        assert candidates[0].existing_luma == {"name": "old title"}
        assert candidates[0].luma_event_id == "evt-AIzYD1NpkIPijFE"
        assert candidates[0].luma_url == "https://luma.com/ansible-baq6"
        assert candidates[0].action == "update"
        assert sync_luma._event_url(inventory_event, "evt-AIzYD1NpkIPijFE") == "https://luma.com/ansible-baq6"

    def test_rerun_recovers_luma_event_from_hidden_forum_metadata(self, monkeypatch):
        from tools.events import create_event, sync_luma

        topic_id = 47016
        event_id = "evt-3E2DO5Q3PgwfLrU"
        saved_luma_url = f"https://luma.com/event/{event_id}"
        raw = (
            '[event start="2027-02-24T18:00:00" end="2027-02-24T21:00:00" '
            'timezone="Europe/London" name="Ansible London: Feb 2027"]\n[/event]\n\n'
            "## Ansible London: Feb 2027\n\nAgenda\n\n"
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/london-feb-2027/)\n\n"
            + create_event.event_metadata(
                city="london",
                capacity=100,
                organiser="gundalow",
                pretix_url="https://rsvp.ansible.com/ansible-meetups/london-feb-2027/",
                luma_url=saved_luma_url,
            )
        )
        topic = {
            "id": topic_id,
            "slug": "ansible-london-feb-2027",
            "title": "Ansible London: Feb 2027",
            "tags": ["meetup"],
            "category_id": 14,
            "post_stream": {"posts": [{"id": 142578, "post_number": 1, "can_edit": True}]},
        }
        inventory_event = {"api_id": event_id, "name": topic["title"], "access": "manage"}
        source_event = sync_luma._topic_event(topic, topic, raw)
        assert source_event is not None
        source_event.luma_is_public = False
        current_details = sync_luma._create_payload(source_event)
        current_details.update(inventory_event)
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[inventory_event]))
        lookup = Mock(side_effect=AssertionError("the event ID is present in the saved URL and inventory"))
        monkeypatch.setattr(sync_luma, "_lookup_luma_by_url", lookup)
        monkeypatch.setattr(sync_luma, "_luma_event_details", Mock(return_value=current_details))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 22, tzinfo=sync_luma.UTC),
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
            allow_private_forum_topics=True,
            luma_is_public=False,
        )

        assert len(candidates) == 1
        assert candidates[0].luma_event_id == event_id
        assert candidates[0].luma_url == saved_luma_url
        assert candidates[0].action == "link"
        lookup.assert_not_called()

    def test_forum_start_and_end_date_edits_plan_and_apply_luma_update(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 45418
        event_url = "https://luma.com/ansible-meetup"
        forum_url = f"https://forum.ansible.com/t/ansible-meetup/{topic_id}"
        raw_response = (
            "MeetupBot | 2026-12-01 12:00:00 UTC | #1\n\n"
            '[event start="2026-10-17T19:00:00-04:00" end="2026-10-17T21:00:00-04:00" '
            'timezone="America/New_York"]\n[/event]\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/test-oct-2026/)\n\n"
            f"{sync_luma.FOOTER_START}\n\nAlso listed on Luma: [View the event]({event_url})\n\n"
            f"{sync_luma.FOOTER_END}"
        )
        topic = {
            "id": topic_id,
            "title": "Ansible community meetup",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 138155, "post_number": 1, "can_edit": True}]},
        }
        event = sync_luma._topic_event(topic, topic, sync_luma._opening_post_raw(raw_response))
        assert event is not None
        event.forum_is_public = True
        current_luma = sync_luma._create_payload(event)
        current_luma.update(
            {
                "api_id": "evt-123",
                "slug": "ansible-meetup",
                "start_at": "2026-10-16T23:00:00Z",
                "end_at": "2026-10-18T01:30:00Z",
            }
        )
        inventory_event = {
            "api_id": "evt-123",
            "slug": "ansible-meetup",
            "name": event.title,
            "description_md": f"See the Forum post: {forum_url}",
            "access": "manage",
        }
        monkeypatch.setattr(sync_luma, "list_forum_topics", Mock(return_value=[topic]))
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock(return_value=topic))
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw_response))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[inventory_event]))
        monkeypatch.setattr(sync_luma, "_luma_event_details", Mock(return_value=current_luma))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 6, tzinfo=sync_luma.UTC),
        )

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate.action == "update"
        assert candidate.reason == "Luma fields differ: Start, End"
        assert candidate.outside_window is True
        luma_request = Mock(return_value={})
        monkeypatch.setattr(sync_luma, "luma_req", luma_request)
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock())

        sync_luma._apply_one(candidate)

        expected_update = sync_luma._create_payload(candidate)
        expected_update.pop("visibility")
        expected_update["event_id"] = "evt-123"
        luma_request.assert_called_once_with(
            "POST",
            "/v1/events/update",
            payload=expected_update,
        )
        assert luma_request.call_args.kwargs["payload"]["start_at"] == "2026-10-17T23:00:00Z"
        assert luma_request.call_args.kwargs["payload"]["end_at"] == "2026-10-18T01:00:00Z"
        assert luma_request.call_args.kwargs["payload"]["registration_open"] is False

    def test_extracts_markdown_venue_as_luma_location(self):
        from tools.events import sync_luma

        topic_id = 123
        topic = {
            "id": topic_id,
            "title": "Atlanta community meetup",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2026-03-26T19:00:00-04:00" timezone="America/New_York"]\n[/event]\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/)\n\n"
            "**Venue:** HOBNOB Neighborhood Tavern, 1221 Ashford Crossing, Atlanta, us\n"
        )

        event = sync_luma._topic_event({"id": topic_id}, topic, raw)

        assert event is not None
        assert event.location == "HOBNOB Neighborhood Tavern, 1221 Ashford Crossing, Atlanta, us"
        payload = sync_luma._create_payload(event)
        assert payload["geo_address_json"] == {
            "type": "lookup",
            "query": "HOBNOB Neighborhood Tavern, 1221 Ashford Crossing, Atlanta, us",
        }
        prior_luma_details = {key: value for key, value in payload.items() if key != "geo_address_json"}
        changes = sync_luma._luma_event_changes(event, prior_luma_details)
        assert any(change.startswith("Location:") for change in changes)

    def test_luma_location_keeps_existing_pin_and_flags_missing_pin(self):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london/123",
            raw="[RSVP via Pretix](https://rsvp.ansible.com/london/)",
            start_at=sync_luma.datetime(2027, 3, 12, 18, 0, tzinfo=sync_luma.ZoneInfo("Europe/London")),
            end_at=None,
            timezone="Europe/London",
            location="London Community Hub",
            recurring=False,
            can_edit=True,
            pretix_url="https://rsvp.ansible.com/london/",
        )
        details = {
            **sync_luma._create_payload(event),
            "geo_address_json": {"type": "google", "address": "London Community Hub", "place_id": "place"},
            "coordinate": {"latitude": 51.5, "longitude": -0.1},
        }

        assert not any(change.startswith("Location:") for change in sync_luma._luma_event_changes(event, details))
        details["coordinate"] = None
        assert any("map pin missing" in change for change in sync_luma._luma_event_changes(event, details))
        details["coordinate"] = {"latitude": 51.5, "longitude": -0.1}
        details["geo_address_json"] = {
            "type": "google",
            "address": "HOGENT Campus Schoonmeersen",
            "full_address": "HOGENT Campus Schoonmeersen, Ghent, Belgium",
        }
        event.location = "HOGENT Campus Schoonmeersen, Ghent, Belgium"
        assert not any(change.startswith("Location:") for change in sync_luma._luma_event_changes(event, details))
        event.location_json = {"type": "lookup", "query": "London Community Hub"}
        event.location = None
        assert sync_luma._forum_event_format_tags(event) == {"in-person"}

    def test_google_place_id_readback_matches_source_and_has_diagnostic_label(self):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london/123",
            raw="Event details",
            start_at=None,
            end_at=None,
            timezone=None,
            location=None,
            location_json={"type": "google", "place_id": "place-123"},
            recurring=False,
            can_edit=True,
        )
        target = {
            "geo_address_json": {"type": "google", "google_maps_place_id": "place-123"},
            "coordinate": {"latitude": 51.5, "longitude": -0.1},
        }

        assert sync_luma._luma_location_matches(event, target)
        assert sync_luma._luma_location_label(target) == "Google place place-123"

    def test_luma_event_page_appearance_parses_theme_and_tint(self, monkeypatch):
        from types import SimpleNamespace

        from tools.common import ansible_events_lib

        monkeypatch.setattr(
            ansible_events_lib.requests,
            "get",
            Mock(
                return_value=SimpleNamespace(
                    status_code=200,
                    text='<script>{"theme_meta":{"theme":"legacy"},"tint_color":"#5bbdbf"}</script>',
                )
            ),
        )

        assert ansible_events_lib.luma_event_page_appearance("https://luma.com/ansible-ghjw") == {
            "theme": "legacy",
            "tint_color": "#5bbdbf",
        }

    def test_luma_event_page_appearance_does_not_pair_distant_embedded_objects(self, monkeypatch):
        from types import SimpleNamespace

        from tools.common import ansible_events_lib

        html = (
            '<script>{"theme_meta":{"theme":"wrong"},"other":"'
            + ("x" * 600)
            + '"}</script><script>{"theme_meta":{"theme":"legacy"},"tint_color":"#5bbdbf"}</script>'
        )
        monkeypatch.setattr(
            ansible_events_lib.requests,
            "get",
            Mock(return_value=SimpleNamespace(status_code=200, text=html)),
        )

        assert ansible_events_lib.luma_event_page_appearance("https://luma.com/ansible-ghjw") == {
            "theme": "legacy",
            "tint_color": "#5bbdbf",
        }

    def test_luma_description_keeps_rsvp_and_forum_links_but_omits_sync_footer(self):
        from tools.events import sync_luma

        forum_url = "https://forum.ansible.com/t/atlanta-meetup/45418"
        raw = (
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/).\n\n"
            'Hidden details: <!-- meetup-event-meta:v1 {"pretix_url":"https://rsvp.ansible.com/atlanta/"} -->\n\n'
            f"{sync_luma.FOOTER_START}\n\n"
            "Also listed on Luma: [View the event](https://luma.com/event/evt-123)\n\n"
            f"{sync_luma.FOOTER_END}"
        )

        description = sync_luma._visible_description(raw, forum_url)

        pretix_url = "https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/"
        assert description.count(f"[Register for this event]({pretix_url})") == 2
        assert description.count(f"[Ansible Forum event post]({forum_url})") == 2
        assert "RSVP via Pretix" in description
        assert "Updates and discussion" in description
        assert "meetup-event-meta" not in description
        assert "luma.com/event/evt-123" not in description

    def test_luma_description_formats_all_forum_heading_levels(self):
        from tools.events import sync_luma

        raw = (
            "# Event overview\n\nIntro text.\n\n"
            "## Agenda\n\nTwo talks and networking.\n\n"
            "### Share your story\n\nSubmit a title and short abstract.\n\n"
            "#### RSVP\n\n[RSVP via Pretix](https://rsvp.ansible.com/london/)\n"
        )

        description = sync_luma._visible_description(
            raw,
            "https://forum.ansible.com/t/london/123",
            "https://rsvp.ansible.com/london/",
        )

        assert "**Event overview**" in description
        assert "**Agenda**" in description
        assert "**Share your story**" in description
        assert "**RSVP**" in description
        assert "\n## Agenda" not in description

    def test_forum_footer_refresh_is_idempotent_and_preserves_post_content(self):
        from tools.events import sync_luma

        raw = (
            "Original Forum post content.\n\n"
            f"{sync_luma.FOOTER_START}\n\n"
            "Also listed on Luma: [View the event](https://luma.com/old-event)\n\n"
            f"{sync_luma.FOOTER_END}\n"
        )

        updated = sync_luma._replace_footer(raw, "https://luma.com/new-event")
        updated_again = sync_luma._replace_footer(updated, "https://luma.com/new-event")

        assert updated_again == updated
        assert "Original Forum post content." in updated
        assert updated.count(sync_luma.FOOTER_START) == 1
        assert "https://luma.com/old-event" not in updated
        assert "https://luma.com/new-event" in updated

    def test_apply_reports_public_url_and_forum_link_status(self, monkeypatch):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=45418,
            post_id=138155,
            title="Atlanta meetup",
            event_type="meetup",
            url="https://forum.ansible.com/t/atlanta-meetup/45418",
            raw="Original post",
            start_at=None,
            end_at=None,
            timezone=None,
            location=None,
            recurring=False,
            can_edit=True,
            luma_url="https://luma.com/ansible-baq6",
            forum_is_public=True,
            action="link",
        )
        discourse_update = Mock()
        monkeypatch.setattr(sync_luma, "safe_discourse_req", discourse_update)
        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", Mock(return_value=True))

        status = sync_luma._apply_one(event)

        assert status == "opening post updated with Luma link"
        discourse_update.assert_called_once()
        assert "https://luma.com/ansible-baq6" in discourse_update.call_args.args[2]["post"]["raw"]

    def test_plan_uses_event_heading_and_lists_exact_location_change(self, capsys):
        from tools.events import sync_luma

        topic_id = 123
        topic = {
            "id": topic_id,
            "title": "Atlanta community meetup",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2026-03-26T19:00:00-04:00" timezone="America/New_York"]\n[/event]\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/)\n\n"
            "**Venue:** HOBNOB Neighborhood Tavern, 1221 Ashford Crossing, Atlanta, us\n"
        )
        event = sync_luma._topic_event({"id": topic_id}, topic, raw)
        assert event is not None
        current_luma = {
            key: value for key, value in sync_luma._create_payload(event).items() if key != "geo_address_json"
        }
        event.existing_luma = current_luma
        event.luma_url = "https://luma.com/atlanta-meetup"
        event.action = "update"
        event.reason = "Luma fields differ: Location"

        sync_luma._print_plan([event], {topic_id}, set(), apply_requested=False)

        output = capsys.readouterr().out
        assert "## 123 — Atlanta community meetup" in output
        assert "Would change:" in output
        assert "Location: “(not set)” → “HOBNOB Neighborhood Tavern, 1221 Ashford Crossing, Atlanta, us”" in output
        assert "ID      Type" not in output

    def test_description_comparison_ignores_markdown_formatting_but_keeps_link_targets(self):
        from tools.events import sync_luma

        luma_separator_format = (
            "Register on Meetup (https://www.meetup.com/ansible-atlanta/events/313523351/)\n\n"
            "* For event details and RSVP, visit the Ansible Forum post."
        )
        forum_separator_format = (
            "Register on Meetup (https://www.meetup.com/ansible-atlanta/events/313523351/)\n\n"
            "---\n\n---\n\nFor event details and RSVP, visit the Ansible Forum post."
        )
        assert sync_luma._description_display(luma_separator_format) == sync_luma._description_display(
            forum_separator_format
        )
        assert sync_luma._description_display(
            "Register on Meetup (https://www.meetup.com/ansible-atlanta/events/313523351/) "
            "--- --- For event details and RSVP, visit the Ansible Forum post."
        ) == sync_luma._description_display(luma_separator_format)
        assert sync_luma._description_display("**Bold**, _italic_, \x60code\x60") == "Bold, italic, code"
        assert sync_luma._description_display("A literal file* wildcard") == "A literal file* wildcard"

        topic = {
            "id": 123,
            "title": "Atlanta community meetup",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2026-03-26T19:00:00-04:00" timezone="America/New_York"]\n[/event]\n\n'
            "## Event details\n\n"
            "[Atlanta Red Hat User Group (RHUG)](RHUG) is hosting this event.\n\n"
            "Register on [Meetup](https://www.meetup.com/ansible-atlanta/events/313523351/).\n\n"
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/)\n"
        )
        event = sync_luma._topic_event({"id": 123}, topic, raw)
        assert event is not None
        target = sync_luma._create_payload(event)
        target["description_md"] = (
            target["description_md"]
            .replace("## Event details", "Event details")
            .replace("[Atlanta Red Hat User Group (RHUG)](RHUG)", "Atlanta Red Hat User Group (RHUG)")
        )

        assert sync_luma._luma_event_changes(event, target) == []

        target["description_md"] = target["description_md"].replace(
            "https://www.meetup.com/ansible-atlanta/events/313523351/",
            "https://www.meetup.com/ansible-atlanta/events/other/",
        )
        changes = sync_luma._luma_event_changes(event, target)
        assert changes == ["Description: content differs (see readable diff)"]
        diff = sync_luma._description_diff(target["description_md"], sync_luma._create_payload(event)["description_md"])
        assert any("events/other/" in line for line in diff)
        assert any("313523351" in line for line in diff)

        target["description_md"] = target["description_md"].replace("/events/other/", "/Events/other/")
        assert sync_luma._luma_event_changes(event, target) == ["Description: content differs (see readable diff)"]

        target["description_md"] = sync_luma._create_payload(event)["description_md"].replace("Red Hat", "red Hat")
        assert sync_luma._luma_event_changes(event, target) == ["Description: content differs (see readable diff)"]

    def test_missing_theme_fields_in_luma_details_do_not_trigger_updates(self):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london/123",
            raw="Event details",
            start_at=sync_luma.datetime(2027, 3, 12, 18, 0, tzinfo=sync_luma.ZoneInfo("Europe/London")),
            end_at=None,
            timezone="Europe/London",
            location=None,
            recurring=False,
            can_edit=True,
            pretix_url="https://rsvp.ansible.com/ansible-meetups/london-mar-2027/",
        )
        target = sync_luma._create_payload(event)
        target.pop("theme")
        target.pop("tint_color")

        assert sync_luma._luma_event_changes(event, target) == []

    @pytest.mark.parametrize(
        ("page_appearance", "expected_action"),
        [
            ({"theme": "legacy", "tint_color": "#5bbdbf"}, "no-op"),
            ({"theme": "floral", "tint_color": "#000000"}, "update"),
        ],
    )
    def test_second_plan_checks_page_theme_tint_after_markdown_normalization(
        self, monkeypatch, page_appearance, expected_action
    ):
        from tools.events import sync_luma

        topic_id = 45418
        raw_response = (
            "MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\n"
            '[event start="2026-03-26T19:00:00-04:00" end="2026-03-26T21:00:00-04:00" '
            'timezone="America/New_York"]\n[/event]\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/atlanta-mar-2026/)\n\n"
            "## AIOps AAP MCP Server capabilities\n\n"
            "[Atlanta Red Hat User Group (RHUG)](RHUG) is hosting this event.\n\n"
            "Register on [Meetup](https://www.meetup.com/ansible-atlanta/events/313523351/).\n\n"
            "**Venue:** HOBNOB Neighborhood Tavern, 1221 Ashford Crossing, Atlanta, us\n\n"
            "<!-- luma-sync:start -->\n\n"
            "Also listed on Luma: [View the event](https://luma.com/ansible-baq6?utm_source=forum)\n\n"
            "<!-- luma-sync:end -->\n"
        )
        topic = {
            "id": topic_id,
            "title": "Ansible-Atlanta: AIOps AAP MCP Server capabilities [2026-03-26]",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 138155, "post_number": 1, "can_edit": True}]},
        }
        event = sync_luma._topic_event(topic, topic, sync_luma._opening_post_raw(raw_response))
        assert event is not None
        event.forum_is_public = True
        luma_details = sync_luma._create_payload(event)
        luma_details["tags"] = [{"name": "in-person"}]
        luma_details["coordinate"] = {"latitude": 33.889, "longitude": -84.337}
        luma_details["api_id"] = "evt-AIzYD1NpkIPijFE"
        luma_details["slug"] = "ansible-baq6"
        luma_details["description_md"] = (
            luma_details["description_md"]
            .replace("## AIOps AAP MCP Server capabilities", "AIOps AAP MCP Server capabilities")
            .replace("[Atlanta Red Hat User Group (RHUG)](RHUG)", "Atlanta Red Hat User Group (RHUG)")
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw_response))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[luma_details]))
        monkeypatch.setattr(sync_luma, "_luma_event_details", Mock(return_value=luma_details))
        monkeypatch.setattr(sync_luma, "_luma_page_appearance", Mock(return_value=page_appearance))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 12, 3, tzinfo=sync_luma.UTC),
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
        )

        assert len(candidates) == 1
        assert candidates[0].action == expected_action
        if expected_action == "no-op":
            assert candidates[0].reason == "Luma event already matches"
        else:
            assert candidates[0].reason == "Luma fields differ: Theme, Tint"

    def test_sync_luma_format_tags_creates_and_reconciles_modality_tags(self, monkeypatch):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london/123",
            raw="Event details",
            start_at=None,
            end_at=None,
            timezone=None,
            location="London Community Hub",
            recurring=False,
            can_edit=True,
            luma_event_id="evt-123",
        )
        request = Mock(
            side_effect=[
                {"entries": [{"id": "tag-virtual", "name": "virtual", "color": "yellow"}], "has_more": False},
                {"id": "tag-in-person"},
                {"applied_count": 1, "skipped_count": 0},
                {"removed_count": 1, "skipped_count": 0},
            ]
        )
        monkeypatch.setattr(sync_luma, "luma_req", request)

        sync_luma._sync_luma_format_tags(event)

        assert [call.args for call in request.call_args_list] == [
            ("GET", sync_luma.LUMA_CALENDAR_EVENT_TAGS_PATH),
            ("POST", sync_luma.LUMA_CALENDAR_EVENT_TAG_CREATE_PATH),
            ("POST", sync_luma.LUMA_CALENDAR_EVENT_TAG_APPLY_PATH),
            ("POST", sync_luma.LUMA_CALENDAR_EVENT_TAG_UNAPPLY_PATH),
        ]
        assert [call.kwargs for call in request.call_args_list] == [
            {},
            {"payload": {"name": "in-person", "color": "barney"}},
            {"payload": {"tag": "in-person", "event_ids": ["evt-123"]}},
            {"payload": {"tag": "virtual", "event_ids": ["evt-123"]}},
        ]


class TestSharedApiHelpers:
    def test_safe_discourse_url_accepts_same_origin_and_rejects_other_origins(self):
        from tools.common import ansible_events_lib

        assert (
            ansible_events_lib.safe_discourse_url("/c/events/8?page=2") == "https://forum.ansible.com/c/events/8?page=2"
        )
        assert (
            ansible_events_lib.safe_discourse_url(
                "/c/events/8?page=2", base_url="https://forum.ansible.com/c/events/8.json"
            )
            == "https://forum.ansible.com/c/events/8?page=2"
        )
        for unsafe_url in (
            "https://attacker.example/steal",
            "//attacker.example/steal",
            "https://user@forum.ansible.com/c/events/8",
            "https://forum.ansible.com:444/c/events/8",
        ):
            with pytest.raises(ansible_events_lib.ApiError, match="outside the configured Forum origin"):
                ansible_events_lib.safe_discourse_url(unsafe_url)

    def test_discourse_categories_can_be_limited_to_a_root(self, monkeypatch):
        from tools.common import ansible_events_lib

        responses = iter(
            [
                {
                    "category_list": {
                        "categories": [
                            {
                                "id": 8,
                                "parent_category_id": None,
                                "subcategory_list": [
                                    {
                                        "id": 9,
                                        "parent_category_id": 8,
                                        "subcategory_list": [{"id": 10, "parent_category_id": 9}],
                                    }
                                ],
                            },
                            {"id": 11, "parent_category_id": None},
                        ]
                    }
                },
                {"category_list": {"categories": []}},
            ]
        )
        monkeypatch.setattr(ansible_events_lib, "discourse_req", lambda *args, **kwargs: next(responses))

        assert [row["id"] for row in ansible_events_lib.discourse_categories(root_id=8)] == [8, 9, 10]

    def test_discourse_request_can_suppress_response_body_and_cause(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=403, text="private response body")
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_CLIENT, "request", Mock(return_value=response))

        with pytest.raises(ansible_events_lib.ApiError) as error:
            ansible_events_lib.discourse_req("GET", "categories.json", include_response_body=False)

        assert "403" in str(error.value)
        assert "private response body" not in str(error.value)
        assert error.value.__cause__ is None

    def test_discourse_request_returns_plain_text_when_requested(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=200, text="MeetupBot | 2026-03-03 17:27:21 UTC | #1\n\n[event]")
        request = Mock(return_value=response)
        monkeypatch.setattr(ansible_events_lib.DISCOURSE_CLIENT, "request", request)

        result = ansible_events_lib.discourse_req("GET", "/raw/45418", response_format="text")

        assert result == response.text
        request.assert_called_once()


class TestLumaApiBehavior:
    @pytest.fixture(autouse=True)
    def public_forum_topic_by_default(self, monkeypatch):
        from tools.events import sync_luma

        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", lambda _topic_id: True)

    def test_calendar_settings_apply_only_changed_fields_and_verify_readback(self, monkeypatch):
        from types import SimpleNamespace

        from tools.events import sync_luma

        desired = sync_luma._desired_calendar_settings()
        current = {
            "id": "cal-test",
            "url": sync_luma.LUMA_CALENDAR_URL,
            **desired,
            "tint_color": "#5abcbf",
        }
        updated = {**current, **desired}
        request = Mock(side_effect=[{}, current, {}, updated])
        monkeypatch.setattr(sync_luma, "luma_req", request)
        monkeypatch.setattr(sync_luma, "luma_calendar_ids", lambda _identity: {"cal-test"})
        monkeypatch.setattr(sync_luma.sys, "stdin", SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr("builtins.input", lambda _prompt: "y")

        sync_luma.sync_calendar_settings(apply=True)

        request.assert_any_call(
            "POST",
            sync_luma.LUMA_CALENDAR_UPDATE_PATH,
            payload={"calendar_id": "cal-test", "tint_color": sync_luma.LUMA_CALENDAR_TINT_COLOR},
        )
        assert request.call_count == 4

    def test_connection_retries_are_owned_by_luma_request(self, monkeypatch):
        from tools.events import sync_luma
        from tools.common import ansible_events_lib

        monkeypatch.setattr(sync_luma.LUMA_CLIENT, "api_key", "test-key")
        monkeypatch.setattr(ansible_events_lib, "LUMA_MIN_REQUEST_INTERVAL_SECONDS", 0)
        sleep = Mock()
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)
        request = Mock(
            side_effect=[
                ansible_events_lib.requests.ConnectionError("disconnected"),
                Mock(status_code=200, headers={}, content=b'{"ok":true}', json=lambda: {"ok": True}),
            ]
        )
        monkeypatch.setattr(sync_luma.LUMA_CLIENT.session, "request", request)

        assert sync_luma.luma_req("GET", "/v1/test") == {"ok": True}
        assert request.call_count == 2
        sleep.assert_called_once_with(1.0)

    def test_rate_limit_retries_honor_retry_after(self, monkeypatch):
        from tools.events import sync_luma
        from tools.common import ansible_events_lib

        monkeypatch.setattr(sync_luma.LUMA_CLIENT, "api_key", "test-key")
        monkeypatch.setattr(ansible_events_lib, "LUMA_MIN_REQUEST_INTERVAL_SECONDS", 0)
        sleep = Mock()
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)
        request = Mock(
            side_effect=[
                Mock(status_code=429, headers={"Retry-After": "2"}, content=b'{"error":"limited"}'),
                Mock(status_code=200, headers={}, content=b'{"ok":true}', json=lambda: {"ok": True}),
            ]
        )
        monkeypatch.setattr(sync_luma.LUMA_CLIENT.session, "request", request)

        assert sync_luma.luma_req("GET", "/v1/test") == {"ok": True}

        assert request.call_count == 2
        sleep.assert_called_once_with(60.0)

    def test_rate_limited_luma_write_is_not_retried(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "LUMA_MIN_REQUEST_INTERVAL_SECONDS", 0)
        sleep = Mock()
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)
        client = ansible_events_lib.LumaApiClient("safe-test-key")
        response = Mock(status_code=429, headers={"Retry-After": "1"}, content=b'{"error":"limited"}')
        request = Mock(return_value=response)
        monkeypatch.setattr(client.session, "request", request)

        assert client.request("POST", "/v1/events/create") is response
        request.assert_called_once()
        sleep.assert_not_called()

    def test_failed_luma_write_is_not_retried_on_server_error(self, monkeypatch):
        from tools.events import sync_luma

        request = Mock(return_value=Mock(status_code=503, content=b'{"error":"unavailable"}'))
        monkeypatch.setattr(sync_luma.LUMA_CLIENT, "request", request)

        with pytest.raises(sync_luma.ApiError, match="HTTP 503"):
            sync_luma.luma_req("POST", "/v1/events/update", payload={"event_id": "evt-1"})

        request.assert_called_once()

    def test_luma_inventory_pagination_preserves_outer_event_metadata(self, monkeypatch):
        from tools.events import sync_luma

        request = Mock(
            side_effect=[
                {
                    "entries": [
                        {
                            "slug": "atlanta-event",
                            "url": "https://luma.com/atlanta-event",
                            "event": {"api_id": "evt-123", "name": "Atlanta event"},
                        }
                    ],
                    "next_cursor": "cursor-2",
                },
                {"entries": [{"event": {"api_id": "evt-456", "name": "Second event"}}], "has_more": False},
            ]
        )
        monkeypatch.setattr(sync_luma, "luma_req", request)

        events = sync_luma.list_luma_events()

        assert events == [
            {
                "slug": "atlanta-event",
                "url": "https://luma.com/atlanta-event",
                "api_id": "evt-123",
                "name": "Atlanta event",
            },
            {"api_id": "evt-456", "name": "Second event"},
        ]
        assert request.call_args_list[1].kwargs["params"]["pagination_cursor"] == "cursor-2"

    def test_luma_inventory_rejects_repeated_cursor(self, monkeypatch):
        from tools.events import sync_luma

        request = Mock(
            side_effect=[
                {"entries": [], "next_cursor": "cursor-2"},
                {"entries": [], "next_cursor": "cursor-2"},
            ]
        )
        monkeypatch.setattr(sync_luma, "luma_req", request)

        with pytest.raises(sync_luma.ApiError, match="repeated cursor"):
            sync_luma.list_luma_events()

        assert request.call_count == 2

    def test_forum_category_listing_follows_same_origin_pagination(self, monkeypatch):
        from tools.events import sync_luma

        request = Mock(
            side_effect=[
                {
                    "topic_list": {
                        "topics": [{"id": 1}],
                        "topic_count": 2,
                        "more_topics_url": "https://forum.ansible.com/c/events/8?page=2",
                    }
                },
                {"topic_list": {"topics": [{"id": 2}], "topic_count": 2, "more_topics_url": None}},
            ]
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_req", request)

        topics = sync_luma.list_forum_topics()

        assert [topic["id"] for topic in topics] == [1, 2]
        assert [call.args[1] for call in request.call_args_list] == ["/c/events/8.json", "/c/events/8?page=2"]

    def test_forum_category_listing_rejects_overlapping_pages(self, monkeypatch):
        from tools.events import sync_luma

        request = Mock(
            side_effect=[
                {"topic_list": {"topics": [{"id": 1}], "topic_count": 2, "more_topics_url": "/c/events/8?page=2"}},
                {"topic_list": {"topics": [{"id": 1}], "topic_count": 2, "more_topics_url": None}},
            ]
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_req", request)

        with pytest.raises(sync_luma.ApiError, match="pages overlap"):
            sync_luma.list_forum_topics()

    def test_forum_category_listing_rejects_changing_topic_count(self, monkeypatch):
        from tools.events import sync_luma

        request = Mock(
            side_effect=[
                {"topic_list": {"topics": [{"id": 1}], "topic_count": 2, "more_topics_url": "/c/events/8?page=2"}},
                {"topic_list": {"topics": [{"id": 2}], "topic_count": 3, "more_topics_url": None}},
            ]
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_req", request)

        with pytest.raises(sync_luma.ApiError, match="topic count changed"):
            sync_luma.list_forum_topics()

    def test_forum_category_listing_rejects_external_pagination_url(self):
        from tools.events import sync_luma

        with pytest.raises(sync_luma.ApiError, match="outside the configured Forum origin"):
            sync_luma._safe_forum_endpoint("https://attacker.example/steal?token=1")

    def test_forum_category_listing_stops_at_page_limit(self, monkeypatch):
        from tools.events import sync_luma

        monkeypatch.setattr(sync_luma, "DISCOURSE_MAX_PAGES", 2)
        request = Mock(
            side_effect=[
                {"topic_list": {"topics": [], "more_topics_url": "/c/events/8?page=2"}},
                {"topic_list": {"topics": [], "more_topics_url": "/c/events/8?page=3"}},
            ]
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_req", request)

        with pytest.raises(sync_luma.ApiError, match="exceeded the safety limit of 2 pages"):
            sync_luma.list_forum_topics()

        assert request.call_count == 2

    def test_apply_with_no_eligible_actions_does_not_prompt(self, monkeypatch, capsys):
        from tools.events import sync_luma

        selected_topic_id = 123
        candidate = sync_luma.ForumEvent(
            topic_id=selected_topic_id,
            post_id=456,
            title="Recurring meetup",
            event_type="recurring",
            url=f"{sync_luma.DISCOURSE_URL}/t/recurring-meetup/{selected_topic_id}",
            raw="Recurring",
            start_at=None,
            end_at=None,
            timezone=None,
            location=None,
            recurring=True,
            can_edit=True,
            action="skip",
            reason="recurring during test phase",
        )
        monkeypatch.setattr("sys.argv", ["sync_luma", "--apply", "--select", str(selected_topic_id)])
        monkeypatch.setattr(sync_luma, "run_preflight", Mock(return_value={selected_topic_id: {}}))
        monkeypatch.setattr(sync_luma, "build_candidates", Mock(return_value=[candidate]))
        monkeypatch.setattr(
            sync_luma,
            "_confirm_apply",
            Mock(side_effect=AssertionError("no apply prompt should appear when there are no actions")),
        )

        sync_luma.main()

        assert "No eligible actions. No changes made." in capsys.readouterr().out

    def test_preflight_lists_events_parent_once_for_its_descendants(self, monkeypatch):
        from tools.events import sync_luma

        monkeypatch.setattr(sync_luma, "DISCOURSE_API_KEY", "forum-key")
        monkeypatch.setattr(sync_luma, "LUMA_API_KEY", "luma-key")
        forum_topics = Mock(return_value=[{"id": 123}])
        monkeypatch.setattr(sync_luma, "list_forum_topics", forum_topics)
        luma_request = Mock(side_effect=[{"calendar_id": "cal-ansible"}, {"calendar_id": "cal-ansible"}])
        monkeypatch.setattr(
            sync_luma,
            "luma_req",
            luma_request,
        )
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        sync_luma.run_preflight(require_forum_edit=False)

        forum_topics.assert_called_once_with()
        assert luma_request.call_args_list[1].kwargs["params"] == {"slug": sync_luma.LUMA_CALENDAR_URL}

    def test_selected_preflight_checks_topic_category_without_listing_category_topics(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 46470
        topic = {
            "id": topic_id,
            "category_id": 23,
            "post_stream": {"posts": [{"id": 900, "post_number": 1, "can_edit": True}]},
        }
        monkeypatch.setattr(sync_luma, "DISCOURSE_API_KEY", "forum-key")
        monkeypatch.setattr(sync_luma, "LUMA_API_KEY", "luma-key")
        categories = Mock(return_value=[{"id": 8}, {"id": 23}])
        monkeypatch.setattr(sync_luma, "discourse_categories", categories)
        forum_topics = Mock(side_effect=AssertionError("selected preflight must not list category topics"))
        monkeypatch.setattr(sync_luma, "list_forum_topics", forum_topics)
        forum_topic = Mock(return_value=topic)
        monkeypatch.setattr(sync_luma, "safe_discourse_req", forum_topic)
        monkeypatch.setattr(
            sync_luma,
            "luma_req",
            Mock(side_effect=[{"calendar_id": "cal-ansible"}, {"calendar_id": "cal-ansible"}]),
        )
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        result = sync_luma.run_preflight(selected_topic_ids={topic_id})

        assert result == {topic_id: topic}
        categories.assert_called_once_with(root_id=8, include_response_body=False)
        forum_topic.assert_called_once_with("GET", f"/t/{topic_id}.json")
        forum_topics.assert_not_called()

    def test_selected_preflight_rejects_topic_outside_events_tree(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 46470
        monkeypatch.setattr(sync_luma, "DISCOURSE_API_KEY", "forum-key")
        monkeypatch.setattr(sync_luma, "LUMA_API_KEY", "luma-key")
        monkeypatch.setattr(sync_luma, "discourse_categories", Mock(return_value=[{"id": 8}, {"id": 23}]))
        monkeypatch.setattr(
            sync_luma,
            "safe_discourse_req",
            Mock(return_value={"id": topic_id, "category_id": 99}),
        )
        luma_request = Mock()
        monkeypatch.setattr(sync_luma, "luma_req", luma_request)

        with pytest.raises(sync_luma.ApiError, match="not in Events category 8"):
            sync_luma.run_preflight(selected_topic_ids={topic_id})

        luma_request.assert_not_called()

    def test_forum_first_preflight_accepts_topic_in_any_category(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 47016
        topic = {
            "id": topic_id,
            "category_id": 99,
            "post_stream": {"posts": [{"id": 900, "post_number": 1, "can_edit": True}]},
        }
        monkeypatch.setattr(sync_luma, "DISCOURSE_API_KEY", "forum-key")
        monkeypatch.setattr(sync_luma, "LUMA_API_KEY", "luma-key")
        categories = Mock(side_effect=AssertionError("Forum-first drafts can use any category"))
        monkeypatch.setattr(sync_luma, "discourse_categories", categories)
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock(return_value=topic))
        monkeypatch.setattr(
            sync_luma,
            "luma_req",
            Mock(side_effect=[{"calendar_id": "cal-ansible"}, {"calendar_id": "cal-ansible"}]),
        )
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        result = sync_luma.run_preflight(
            selected_topic_ids={topic_id},
            require_events_category=False,
        )

        assert result == {topic_id: topic}
        categories.assert_not_called()

    def test_forum_first_preflight_classifies_events_membership_without_rejecting_other_category(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 47016
        topic = {
            "id": topic_id,
            "category_id": 14,
            "post_stream": {"posts": [{"id": 900, "post_number": 1, "can_edit": True}]},
        }
        monkeypatch.setattr(sync_luma, "DISCOURSE_API_KEY", "forum-key")
        monkeypatch.setattr(sync_luma, "LUMA_API_KEY", "luma-key")
        monkeypatch.setattr(sync_luma, "discourse_categories", Mock(return_value=[{"id": 8}, {"id": 23}]))
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock(return_value=topic))
        monkeypatch.setattr(
            sync_luma,
            "luma_req",
            Mock(side_effect=[{"calendar_id": "cal-ansible"}, {"calendar_id": "cal-ansible"}]),
        )
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))

        result = sync_luma.run_preflight(
            selected_topic_ids={topic_id},
            require_events_category=False,
            classify_events_category=True,
        )

        assert result[topic_id]["category_id"] == 14
        assert result[topic_id]["_in_events_category"] is False

    def test_selected_plan_uses_preflight_topic_without_category_crawl(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 46470
        now = sync_luma.datetime(2026, 12, 2, tzinfo=sync_luma.UTC)
        candidate = sync_luma.ForumEvent(
            topic_id=topic_id,
            post_id=900,
            title="Selected event",
            event_type="meetup",
            url=f"{sync_luma.DISCOURSE_URL}/t/selected-event/{topic_id}",
            raw="Event details",
            start_at=now - sync_luma.timedelta(days=41),
            end_at=None,
            timezone="Etc/UTC",
            location=None,
            recurring=False,
            can_edit=True,
            pretix_url="https://rsvp.ansible.com/ansible-meetups/test-oct-2026/",
        )
        monkeypatch.setattr(
            sync_luma,
            "list_forum_topics",
            Mock(side_effect=AssertionError("selected plan must not crawl category topics")),
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value="Event details"))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))
        monkeypatch.setattr(sync_luma, "_topic_event", Mock(return_value=candidate))

        result = sync_luma.build_candidates(
            now=now,
            selected_topic_ids={topic_id},
            selected_topics={topic_id: {"id": topic_id, "title": "Selected event"}},
        )

        assert result == [candidate]
        assert candidate.action == "create"
        assert candidate.outside_window is False

    def test_selected_old_event_with_missing_metadata_skips_without_age_prompt(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 46470
        now = sync_luma.datetime(2026, 12, 2, tzinfo=sync_luma.UTC)
        candidate = sync_luma.ForumEvent(
            topic_id=topic_id,
            post_id=900,
            title="Selected event [2026-10-22]",
            event_type="other",
            url=f"{sync_luma.DISCOURSE_URL}/t/selected-event/{topic_id}",
            raw="Event details",
            start_at=None,
            end_at=None,
            timezone=None,
            location=None,
            recurring=False,
            can_edit=True,
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value="Event details"))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))
        monkeypatch.setattr(sync_luma, "_topic_event", Mock(return_value=candidate))
        monkeypatch.setattr(
            "builtins.input",
            Mock(side_effect=AssertionError("selected topics must not prompt about age")),
        )

        result = sync_luma.build_candidates(
            now=now,
            selected_topic_ids={topic_id},
            selected_topics={topic_id: {"id": topic_id, "title": candidate.title}},
        )
        age_overrides = sync_luma._confirm_old_selection(result, {topic_id})

        assert result == [candidate]
        assert candidate.action == "skip"
        assert candidate.reason == "missing start date/time or timezone"
        assert candidate.outside_window is False
        assert age_overrides == set()


class TestCitiesRegistry:
    expected_countries = frozenset(
        {
            "Argentina",
            "Australia",
            "Brazil",
            "Canada",
            "Colombia",
            "Czech Republic",
            "Denmark",
            "Finland",
            "France",
            "Germany",
            "India",
            "Ireland",
            "Italy",
            "Mexico",
            "Netherlands",
            "New Zealand",
            "Singapore",
            "Spain",
            "Sweden",
            "UK",
            "USA",
        }
    )

    def test_all_cities_are_cityinfo(self) -> None:
        for city in CITIES:
            assert isinstance(city, CityInfo)

    def test_every_city_has_valid_required_fields_and_coordinates(self) -> None:
        for city in CITIES:
            assert isinstance(city.region, str) and city.region.strip()
            assert isinstance(city.country, str) and city.country.strip()
            assert isinstance(city.slug, str) and city.slug
            assert isinstance(city.city, str) and city.city.strip()
            assert isinstance(city.timezone, str) and city.timezone
            assert isinstance(city.latitude, float), f"{city.slug}: latitude must be a float"
            assert isinstance(city.longitude, float), f"{city.slug}: longitude must be a float"
            assert math.isfinite(city.latitude) and -90 <= city.latitude <= 90, city.slug
            assert math.isfinite(city.longitude) and -180 <= city.longitude <= 180, city.slug

    @pytest.mark.parametrize(
        ("label", "cities"),
        [
            ("MEETUP_PRO_CITIES", MEETUP_PRO_CITIES),
            ("ADDED_CITIES", ADDED_CITIES),
            ("ARCHIVED_CITIES", ARCHIVED_CITIES),
            ("CITIES", CITIES),
        ],
    )
    def test_city_slugs_are_unique_in_each_registry(self, label: str, cities: tuple[CityInfo, ...]) -> None:
        slugs = [city.slug for city in cities]
        assert len(slugs) == len(set(slugs)), f"Duplicate city slug in {label}: {slugs}"

    @pytest.mark.parametrize("city", CITIES, ids=lambda city: city.slug)
    def test_every_city_loads_with_valid_country_and_timezone(self, city: CityInfo) -> None:
        assert get_city(city.slug) == city
        assert CITY_SLUG_RE.fullmatch(city.slug)
        assert city.region.strip()
        assert city.city.strip()
        assert city.country in self.expected_countries
        assert ZoneInfo(city.timezone)

    def test_registry_covers_expected_countries(self) -> None:
        assert {city.country for city in CITIES} == self.expected_countries

    def test_registry_split_keeps_requested_cities_and_archives_only_inactive_locations(self) -> None:
        active_slugs = {city.slug for city in CITIES}
        added_slugs = {city.slug for city in ADDED_CITIES}
        archived_slugs = {city.slug for city in ARCHIVED_CITIES}

        assert len(MEETUP_PRO_CITIES) == 35
        assert len(ADDED_CITIES) == 18
        assert len(ARCHIVED_CITIES) == 83
        assert len(CITIES) == 53
        assert "nova" in active_slugs
        assert {
            "ahmedabad",
            "pune",
            "cork",
            "waterford",
            "nova",
            "newyork",
            "portland",
            "quebeccity",
            "vancouver",
        } <= added_slugs
        assert "dublin" in {city.slug for city in MEETUP_PRO_CITIES}
        assert not active_slugs & archived_slugs
        assert active_slugs == {city.slug for city in MEETUP_PRO_CITIES} | added_slugs

    def test_archived_city_is_not_resolved_as_active(self) -> None:
        assert get_city("brisbane") is None
        assert get_city("nova") is not None

    @pytest.mark.parametrize(
        ("slug", "city_name", "region", "country", "timezone"),
        [
            ("boise", "Boise", "NA", "USA", "America/Boise"),
            ("bucharest", "Bucharest", "EMEA", "Romania", "Europe/Bucharest"),
            ("dhahran", "Dhahran", "APAC", "Saudi Arabia", "Asia/Riyadh"),
            ("nova", "NOVA", "NA", "USA", "America/New_York"),
            ("sfbay", "SF Bay", "NA", "USA", "America/Los_Angeles"),
        ],
    )
    def test_corrected_locations_have_expected_country_and_timezone(
        self, slug: str, city_name: str, region: str, country: str, timezone: str
    ) -> None:
        city = next(city for city in (*CITIES, *ARCHIVED_CITIES) if city.slug == slug)
        assert city.city == city_name
        assert city.region == region
        assert city.country == country
        assert city.timezone == timezone
        assert get_city(slug) is (city if city in CITIES else None)

    def test_city_sections_are_sorted_by_region_country_and_city(self) -> None:
        for cities in (MEETUP_PRO_CITIES, ADDED_CITIES, ARCHIVED_CITIES):
            keys = [(city.region.casefold(), city.country.casefold(), city.city.casefold()) for city in cities]
            assert keys == sorted(keys)

    @pytest.mark.parametrize(
        ("slug", "city"),
        [
            ("saopaulo", "São Paulo"),
            ("montreal", "Montréal"),
            ("medellin", "Medellín"),
            ("munchen", "München"),
            ("mexicocity", "Mexico City"),
            ("bogota", "Bogotá"),
            ("hanoi", "Hà Nội"),
            ("brasilia", "Brasília"),
            ("krakow", "Kraków"),
            ("torun", "Toruń"),
            ("zurich", "Zürich"),
        ],
    )
    def test_accepted_unicode_city_spellings_are_preserved(self, slug: str, city: str) -> None:
        result = next(city_info for city_info in (*CITIES, *ARCHIVED_CITIES) if city_info.slug == slug)
        assert result.city == city
        assert get_city(slug) is (result if result in CITIES else None)

    def test_unicode_display_name_is_used_for_api_labels_with_ascii_slug(self) -> None:
        city = get_city("saopaulo")
        assert city is not None
        assert city.event_name == "Ansible Meetup São Paulo"
        assert city.team_name == "Ansible Meetup Organisers - São Paulo"
        assert city.organiser_group == "meetup-organisers-saopaulo"

    def test_no_duplicate_city_names(self) -> None:
        names = [c.city for c in CITIES]
        assert len(names) == len(set(names)), f"Duplicate city names: {names}"

    def test_timezones_contain_slash(self) -> None:
        for city in CITIES:
            assert "/" in city.timezone, f"Invalid timezone for {city.city}: {city.timezone}"

    def test_registry_is_immutable(self) -> None:
        assert isinstance(CITIES, tuple)


class TestPretixReqUrlBuilding:
    """Test URL construction logic without making real HTTP calls."""

    def _build_url(self, endpoint: str) -> str:
        url = f"{PRETIX_URL}/api/v1/organizers/{ORGANIZER_SLUG}/{endpoint}"
        if "?" in url:
            base, query = url.split("?", 1)
            if not base.endswith("/"):
                base += "/"
            url = f"{base}?{query}"
        else:
            if not url.endswith("/"):
                url += "/"
        return url

    def test_simple_endpoint(self) -> None:
        url = self._build_url("events")
        assert url.endswith("/events/")

    def test_trailing_slash_preserved(self) -> None:
        url = self._build_url("events/")
        assert url.endswith("/events/")
        assert not url.endswith("//")

    def test_nested_endpoint(self) -> None:
        url = self._build_url("events/my-event/items")
        assert url.endswith("/events/my-event/items/")

    def test_double_slash_not_added(self) -> None:
        url = self._build_url("events/my-event/items/")
        assert "//" not in url.split("://", 1)[1]

    def test_query_string_preserved(self) -> None:
        url = self._build_url("events?page=2")
        assert url.endswith("events/?page=2")

    def test_query_string_with_trailing_slash(self) -> None:
        url = self._build_url("events/?page=2")
        assert url.endswith("events/?page=2")

    def test_empty_endpoint(self) -> None:
        url = self._build_url("")
        assert url.endswith(f"{ORGANIZER_SLUG}/")

    def test_endpoint_with_spaces(self) -> None:
        url = self._build_url("events/my event")
        assert "my event" in url


class TestDiscourseReqUrlBuilding:
    """Test URL construction logic without making real HTTP calls."""

    def _build_url(self, endpoint: str) -> str:
        return f"{DISCOURSE_URL.rstrip('/')}/{endpoint}"

    def test_simple_endpoint(self) -> None:
        url = self._build_url("posts.json")
        assert url == f"{DISCOURSE_URL}/posts.json"

    def test_strips_trailing_slash_from_base(self) -> None:
        base = "https://forum.example.com/"
        url = f"{base.rstrip('/')}/posts.json"
        assert "//" not in url.split("://", 1)[1]

    def test_nested_endpoint(self) -> None:
        url = self._build_url("t/123.json")
        assert url.endswith("/t/123.json")

    def test_admin_endpoint(self) -> None:
        url = self._build_url("admin/groups.json")
        assert url.endswith("/admin/groups.json")

    def test_json_endpoint_has_no_trailing_slash(self, monkeypatch):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.ApiClient("https://forum.example", {}, timeout=7, append_trailing_slash=False)
        request = Mock(return_value=Mock(status_code=200))
        monkeypatch.setattr(client.session, "request", request)

        client.request("POST", "posts.json")

        assert request.call_args.args == ("POST", "https://forum.example/posts.json")

    def test_client_can_preserve_trailing_slash_for_pretix(self, monkeypatch):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.ApiClient(
            "https://pretix.example/api/v1/organizers/ansible-meetups/",
            {},
            timeout=7,
            append_trailing_slash=True,
        )
        request = Mock(return_value=Mock(status_code=200))
        monkeypatch.setattr(client.session, "request", request)

        client.request("GET", "events")

        assert request.call_args.args == (
            "GET",
            "https://pretix.example/api/v1/organizers/ansible-meetups/events/",
        )


class TestPreFlightChecks:
    @patch.dict("os.environ", {"PRETIX_API_TOKEN": "test", "DISCOURSE_API_KEY": "test"})
    def test_passes_with_both_vars_and_checks_pretix_read_access(self, monkeypatch) -> None:
        from tools.common import ansible_events_lib

        importlib.reload(ansible_events_lib)
        pretix_request = Mock(return_value={"results": []})
        monkeypatch.setattr(ansible_events_lib, "pretix_req", pretix_request)
        ansible_events_lib.pre_flight_checks()
        pretix_request.assert_called_once_with("GET", "events")

    @patch.dict("os.environ", {"PRETIX_API_TOKEN": "test"}, clear=True)
    def test_exits_without_discourse_key(self) -> None:
        from tools.common import ansible_events_lib

        importlib.reload(ansible_events_lib)
        with pytest.raises(SystemExit):
            ansible_events_lib.pre_flight_checks()

    @patch.dict("os.environ", {"PRETIX_API_TOKEN": "test"}, clear=True)
    def test_passes_without_discourse_key_when_not_required(self, monkeypatch) -> None:
        from tools.common import ansible_events_lib

        importlib.reload(ansible_events_lib)
        monkeypatch.setattr(ansible_events_lib, "pretix_req", Mock(return_value={"results": []}))
        ansible_events_lib.pre_flight_checks(require_discourse=False)

    @patch.dict("os.environ", {"PRETIX_API_TOKEN": "test", "DISCOURSE_API_KEY": "test"})
    def test_fails_early_when_pretix_rejects_token(self, monkeypatch) -> None:
        from tools.common import ansible_events_lib

        importlib.reload(ansible_events_lib)
        monkeypatch.setattr(
            ansible_events_lib,
            "pretix_req",
            Mock(side_effect=ansible_events_lib.ApiError('Pretix GET events failed: 401 {"detail":"Invalid token."}')),
        )

        with pytest.raises(ansible_events_lib.ApiError, match="PRETIX_API_TOKEN is valid"):
            ansible_events_lib.pre_flight_checks()

    @patch.dict("os.environ", {"DISCOURSE_API_KEY": "test"}, clear=True)
    def test_passes_without_pretix_credentials_when_not_required(self) -> None:
        from tools.common import ansible_events_lib

        importlib.reload(ansible_events_lib)
        ansible_events_lib.pre_flight_checks(require_pretix=False)


class TestCityInfoDerivedProperties:
    def test_event_name(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        assert city.event_name == f"{EVENT_NAME_PREFIX} London"

    def test_team_name(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        assert city.team_name == f"{ORGANISER_TEAM_PREFIX} - London"

    def test_organiser_group(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        assert city.organiser_group == "meetup-organisers-london"

    def test_attendee_group(self) -> None:
        city = CityInfo(region="Europe", country="UK", slug="london", city="London", timezone="Europe/London")
        assert city.attendee_group == "meetup-attendee-london"

    def test_organiser_group_with_spaces(self) -> None:
        city = CityInfo(region="Americas", country="US", slug="newyork", city="New York", timezone="America/New_York")
        assert city.organiser_group == "meetup-organisers-newyork"

    def test_team_name_preserves_case(self) -> None:
        city = CityInfo(region="Europe", country="Spain", slug="valencia", city="Valencia", timezone="Europe/Madrid")
        assert city.team_name == f"{ORGANISER_TEAM_PREFIX} - Valencia"


class TestSharedApiContracts:
    def test_api_client_applies_base_url_headers_timeout_and_no_redirects(self, monkeypatch):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.ApiClient("https://api.example/v1", {"Api-Key": "secret"}, timeout=7)
        response = Mock(status_code=200)
        request = Mock(return_value=response)
        monkeypatch.setattr(client.session, "request", request)

        assert client.request("GET", "users") is response

        request.assert_called_once_with(
            "GET",
            "https://api.example/v1/users/",
            timeout=7,
            allow_redirects=False,
        )
        assert client.session.headers["Api-Key"] == "secret"
        assert client.session.headers["User-Agent"] == (
            "Ansible-pretix-discourse-auth/0.1.0 (+https://github.com/ansible-community/meetup-pretix-discourse-auth)"
        )

    @pytest.mark.parametrize("error_name", ["ConnectionError", "Timeout"])
    def test_api_client_retries_transient_get_failures(self, monkeypatch, error_name):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.ApiClient("https://api.example/v1", {}, timeout=7)
        error_type = getattr(ansible_events_lib.requests, error_name)
        response = Mock(status_code=200)
        request = Mock(side_effect=[error_type("remote disconnected"), response])
        sleep = Mock()
        monkeypatch.setattr(client.session, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)

        assert client.request("GET", "users") is response

        assert request.call_count == 2
        sleep.assert_called_once_with(1.0)

    def test_api_client_bounds_transient_get_retries(self, monkeypatch):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.ApiClient("https://api.example/v1", {}, timeout=7)
        request = Mock(side_effect=ansible_events_lib.requests.ConnectionError("remote disconnected"))
        sleep = Mock()
        monkeypatch.setattr(client.session, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)

        with pytest.raises(ansible_events_lib.requests.ConnectionError):
            client.request("GET", "users")

        assert request.call_count == ansible_events_lib.MAX_API_RETRIES + 1
        assert sleep.call_count == ansible_events_lib.MAX_API_RETRIES

    def test_api_client_does_not_retry_mutating_requests(self, monkeypatch):
        from tools.common import ansible_events_lib

        client = ansible_events_lib.ApiClient("https://api.example/v1", {}, timeout=7)
        request = Mock(side_effect=ansible_events_lib.requests.ConnectionError("remote disconnected"))
        sleep = Mock()
        monkeypatch.setattr(client.session, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)

        with pytest.raises(ansible_events_lib.requests.ConnectionError):
            client.request("POST", "users", json={"name": "alice"})

        request.assert_called_once()
        sleep.assert_not_called()

    def test_discourse_request_uses_explicit_run_as_identity(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "DISCOURSE_API_KEY", "test-api-key")
        monkeypatch.setitem(ansible_events_lib.DISCOURSE_CLIENT.session.headers, "Api-Key", "test-api-key")
        response = Mock(status_code=200, text='{"ok":true}')
        response.json.return_value = {"ok": True}
        request = Mock(return_value=response)
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)

        assert ansible_events_lib.discourse_req("POST", "posts.json", {"raw": "event"}, run_as="organiser") == {
            "ok": True
        }
        assert ansible_events_lib.DISCOURSE_CLIENT.session.headers["Api-Key"] == "test-api-key"
        assert request.call_args.kwargs["headers"]["Api-Username"] == "organiser"

    def test_discourse_request_retries_rate_limit_using_wait_seconds(self, monkeypatch, caplog):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "DISCOURSE_API_KEY", "test-api-key")
        limited = Mock(status_code=429, text='{"extras":{"wait_seconds":31}}', headers={})
        limited.json.return_value = {"extras": {"wait_seconds": 31}}
        success = Mock(status_code=200, text='{"groups":[]}', headers={})
        success.json.return_value = {"groups": []}
        request = Mock(side_effect=[limited, success])
        sleep = Mock()
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)

        assert ansible_events_lib.discourse_req("GET", "c/43/show.json") == {"groups": []}

        assert request.call_count == 2
        sleep.assert_called_once_with(31.0)
        warning = next(record for record in caplog.records if record.levelname == "WARNING")
        assert "Discourse rate limit for GET c/43/show.json" in warning.message

    def test_discourse_request_rate_limit_retries_are_bounded(self, monkeypatch):
        from tools.common import ansible_events_lib

        limited = Mock(status_code=429, text="rate limited", headers={})
        limited.json.return_value = {}
        request = Mock(return_value=limited)
        sleep = Mock()
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)

        with pytest.raises(ansible_events_lib.ApiError, match="failed after rate-limit retries"):
            ansible_events_lib.discourse_req("GET", "c/43/show.json")

        assert request.call_count == ansible_events_lib.MAX_API_RETRIES + 1
        assert sleep.call_count == ansible_events_lib.MAX_API_RETRIES

    def test_discourse_get_follows_same_origin_redirect(self, monkeypatch):
        from tools.common import ansible_events_lib

        redirect = Mock(status_code=301, headers={"Location": "/c/events/23.json"})
        success = Mock(status_code=200, text='{"topic_list":{}}')
        success.json.return_value = {"topic_list": {}}
        request = Mock(side_effect=[redirect, success])
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)

        assert ansible_events_lib.discourse_req("GET", "/c/cfp/23.json") == {"topic_list": {}}

        assert request.call_count == 2
        assert request.call_args_list[1].args == ("GET", "https://forum.ansible.com/c/events/23.json")

    def test_discourse_get_rejects_cross_origin_redirect(self, monkeypatch):
        from tools.common import ansible_events_lib

        redirect = Mock(status_code=301, headers={"Location": "https://attacker.example/c/events/23.json"})
        request = Mock(return_value=redirect)
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)

        with pytest.raises(ansible_events_lib.ApiError, match="outside the configured Forum origin"):
            ansible_events_lib.discourse_req("GET", "/c/cfp/23.json", include_response_body=False)

        request.assert_called_once()

    def test_discourse_get_bounds_same_origin_redirects(self, monkeypatch):
        from tools.common import ansible_events_lib

        redirect = Mock(status_code=301, headers={"Location": "/c/events/8.json"})
        request = Mock(return_value=redirect)
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)

        with pytest.raises(ansible_events_lib.ApiError, match="exceeded the safe redirect limit"):
            ansible_events_lib.discourse_req("GET", "/c/events.json")

        assert request.call_count == ansible_events_lib.DISCOURSE_MAX_REDIRECTS + 1

    def test_discourse_post_does_not_follow_redirect(self, monkeypatch):
        from tools.common import ansible_events_lib

        redirect = Mock(status_code=301, text="redirect", headers={"Location": "/posts/23.json"})
        request = Mock(return_value=redirect)
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", request)

        with pytest.raises(ansible_events_lib.ApiError, match="failed: 301"):
            ansible_events_lib.discourse_req("POST", "/posts.json", {"raw": "topic"})

        request.assert_called_once()

    def test_check_event_exists_uses_visible_event_inventory(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(
            ansible_events_lib,
            "pretix_list_all",
            lambda endpoint: [{"slug": "london-oct-2026"}] if endpoint == "events" else [],
        )
        assert ansible_events_lib.check_event_exists("london-oct-2026") is True
        assert ansible_events_lib.check_event_exists("barcelona-oct-2026") is False

        def unavailable(_endpoint):
            raise ansible_events_lib.ApiError("Pretix events list returned 503")

        monkeypatch.setattr(ansible_events_lib, "pretix_list_all", unavailable)
        with pytest.raises(ansible_events_lib.ApiError, match="existence cannot be established"):
            ansible_events_lib.check_event_exists("london-oct-2026")

    def test_pretix_request_rejects_non_object_json(self, monkeypatch):
        from tools.common import ansible_events_lib

        response = Mock(status_code=200, text="[]")
        response.json.return_value = []
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", Mock(return_value=response))
        with pytest.raises(ansible_events_lib.ApiError, match="non-object JSON"):
            ansible_events_lib.pretix_req("GET", "events")

    def test_pagination_rejects_external_host_before_sending_token(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "PRETIX_URL", "https://tickets.example")
        monkeypatch.setattr(
            ansible_events_lib,
            "pretix_req",
            lambda *_args: {
                "results": [{"slug": "london-oct-2026"}],
                "next": "https://attacker.example/steal?token=1",
            },
        )
        next_request = Mock()
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", next_request)
        with pytest.raises(ansible_events_lib.ApiError, match="outside the configured organizer API"):
            ansible_events_lib.pretix_list_all("events")
        next_request.assert_not_called()

    def test_pagination_collects_all_pages_inside_organizer(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "PRETIX_URL", "https://tickets.example")
        monkeypatch.setattr(
            ansible_events_lib.PRETIX_CLIENT,
            "base_url",
            "https://tickets.example/api/v1/organizers/meetups/",
        )
        monkeypatch.setattr(ansible_events_lib, "ORGANIZER_SLUG", "meetups")
        monkeypatch.setattr(ansible_events_lib, "PRETIX_API_TOKEN", "secret-token")
        monkeypatch.setitem(ansible_events_lib.PRETIX_CLIENT.session.headers, "Authorization", "Token secret-token")
        monkeypatch.setattr(
            ansible_events_lib,
            "pretix_req",
            lambda *_args: {
                "results": [{"slug": "london-oct-2026"}],
                "next": "/api/v1/organizers/meetups/events/?page=2",
            },
        )
        response = MockResponse(200, {"results": [{"slug": "barcelona-nov-2026"}], "next": None})
        next_request = Mock(return_value=response)
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", next_request)
        result = ansible_events_lib.pretix_list_all("events")
        assert [event["slug"] for event in result] == ["london-oct-2026", "barcelona-nov-2026"]
        assert next_request.call_args.args[1] == ("https://tickets.example/api/v1/organizers/meetups/events/?page=2")
        assert ansible_events_lib.PRETIX_CLIENT.session.headers["Authorization"] == "Token secret-token"

    def test_pagination_upgrades_same_host_http_next_link_to_configured_https(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "PRETIX_URL", "https://tickets.example")
        monkeypatch.setattr(ansible_events_lib, "ORGANIZER_SLUG", "meetups")
        monkeypatch.setattr(
            ansible_events_lib,
            "pretix_req",
            lambda *_args: {
                "results": [{"slug": "london-oct-2026"}],
                "next": "http://tickets.example/api/v1/organizers/meetups/events/?page=2",
            },
        )
        response = MockResponse(200, {"results": [{"slug": "barcelona-nov-2026"}], "next": None})
        next_request = Mock(return_value=response)
        monkeypatch.setattr(ansible_events_lib.requests.Session, "request", next_request)

        ansible_events_lib.pretix_list_all("events")

        assert next_request.call_args.args[1] == "https://tickets.example/api/v1/organizers/meetups/events/?page=2"

    def test_pretix_get_retries_rate_limit_and_honors_retry_after(self, monkeypatch):
        from tools.common import ansible_events_lib

        limited = Mock(status_code=429, headers={"Retry-After": "2"})
        success = Mock(status_code=200, headers={})
        request = Mock(side_effect=[limited, success])
        sleep = Mock()
        monkeypatch.setattr(ansible_events_lib.PRETIX_CLIENT, "request", request)
        monkeypatch.setattr(ansible_events_lib.time, "sleep", sleep)

        assert ansible_events_lib._pretix_request("GET", "events").status_code == 200
        assert request.call_count == 2
        sleep.assert_called_once_with(2.0)

    def test_pretix_pagination_has_a_maximum_page_count(self, monkeypatch):
        from tools.common import ansible_events_lib

        monkeypatch.setattr(ansible_events_lib, "PRETIX_URL", "https://tickets.example")
        monkeypatch.setattr(ansible_events_lib, "ORGANIZER_SLUG", "meetups")
        monkeypatch.setattr(ansible_events_lib, "PRETIX_MAX_PAGES", 2)
        monkeypatch.setattr(
            ansible_events_lib,
            "pretix_req",
            lambda *_args: {
                "results": [{"slug": "london-oct-2026"}],
                "next": "/api/v1/organizers/meetups/events/?page=2",
            },
        )
        next_request = Mock(
            return_value=MockResponse(
                200,
                {"results": [{"slug": "barcelona-nov-2026"}], "next": "/api/v1/organizers/meetups/events/?page=3"},
            )
        )
        monkeypatch.setattr(ansible_events_lib, "_pretix_request", next_request)

        with pytest.raises(ansible_events_lib.ApiError, match="safety limit of 2 pages"):
            ansible_events_lib.pretix_list_all("events")
        next_request.assert_called_once()


class MockResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self.text = "{}"
        self._payload = payload

    def json(self):
        return self._payload


class TestProvisioningPermissions:
    def test_world_map_tracking_group_is_staff_only_and_invite_managed(self):
        from tools.environment.provision_environment import world_map_group_settings

        settings = world_map_group_settings()

        assert settings["name"] == "meetup-worldmap"
        assert settings["visibility_level"] == 3
        assert settings["members_visibility_level"] == 3
        assert settings["public_admission"] is False
        assert settings["allow_membership_requests"] is False
        assert settings["automatic_membership_email_domains"] == ""

    def test_world_map_group_is_created_before_city_groups(self, monkeypatch):
        from tools.environment import provision_environment

        london = next(city for city in provision_environment.CITIES if city.slug == "london")
        plan = provision_environment.CityForumPlan(city=london)
        created_groups = []
        category_calls = iter([[], [{"id": 77}]])
        monkeypatch.setattr(provision_environment, "ensure_category_group_moderation_enabled", lambda: None)
        monkeypatch.setattr(provision_environment, "discourse_categories", lambda: next(category_calls))
        monkeypatch.setattr(provision_environment, "build_city_forum_plans", lambda: [plan])
        category_matches = iter([[], [{"id": 77}]])
        monkeypatch.setattr(provision_environment, "city_category_matches", lambda *_args: next(category_matches))
        monkeypatch.setattr(provision_environment, "ensure_city_category_exists", lambda *_args: False)

        def ensure_group(name, _settings, groups_by_name):
            created_groups.append(name)
            group_id = len(created_groups)
            groups_by_name[name] = {"id": group_id, "name": name}
            return group_id

        monkeypatch.setattr(provision_environment, "ensure_group_exists", ensure_group)
        reconciled_groups = []

        def reconcile_group(name, group_id, settings, **kwargs):
            reconciled_groups.append((name, settings, kwargs))

        monkeypatch.setattr(provision_environment, "reconcile_discourse_group", reconcile_group)
        monkeypatch.setattr(provision_environment, "reconcile_attendee_invites", lambda: None)
        monkeypatch.setattr(provision_environment, "reconcile_city_category_access", lambda *_args: None)

        provision_environment.reconcile_discourse_environment({})

        assert created_groups.index(provision_environment.WORLD_MAP_GROUP_NAME) < created_groups.index(
            london.organiser_group
        )
        assert created_groups.index(provision_environment.WORLD_MAP_GROUP_NAME) < created_groups.index(
            london.attendee_group
        )
        reconciled_by_name = {name: (settings, kwargs) for name, settings, kwargs in reconciled_groups}
        for tracking_name in (provision_environment.WORLD_MAP_GROUP_NAME, provision_environment.MIGRATED_GROUP_NAME):
            settings, kwargs = reconciled_by_name[tracking_name]
            assert settings["visibility_level"] == provision_environment.GROUP_VISIBILITY_STAFF_ONLY
            assert settings["members_visibility_level"] == provision_environment.GROUP_VISIBILITY_STAFF_ONLY
            assert settings["public_admission"] is False
            assert settings["allow_membership_requests"] is False
            assert settings["automatic_membership_email_domains"] == ""
            assert kwargs["require_no_owners"] is True

    def test_attendee_invites_reuse_matches_and_create_only_missing_city(self, monkeypatch):
        from tools.environment import provision_environment

        london = next(city for city in provision_environment.CITIES if city.slug == "london")
        barcelona = next(city for city in provision_environment.CITIES if city.slug == "barcelona")
        monkeypatch.setattr(provision_environment, "CITIES", (london, barcelona))
        requests = []
        log_messages = []

        def log_detail(message, *args):
            log_messages.append(message % args)

        monkeypatch.setattr(provision_environment, "log_detail", log_detail)

        def request(method, endpoint, payload=None, *, run_as=None):
            requests.append((method, endpoint, payload, run_as))
            if method == "GET":
                return {
                    "can_see_invite_details": True,
                    "counts": {"pending": 2},
                    "invites": [
                        {
                            "id": 1,
                            "description": f"Join Ansible {london.city}",
                            "groups": [
                                {"name": london.attendee_group},
                                {"name": provision_environment.MIGRATED_GROUP_NAME},
                            ],
                        },
                        {
                            "id": 2,
                            "description": (
                                f"{provision_environment.WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{london.city}"
                            ),
                            "groups": [
                                {"name": london.attendee_group},
                                {"name": provision_environment.WORLD_MAP_GROUP_NAME},
                            ],
                        },
                    ],
                }
            return {"link": "https://forum.example/invites/barcelona"}

        monkeypatch.setattr(provision_environment, "discourse_req", request)

        provision_environment.reconcile_attendee_invites()

        assert requests == [
            ("GET", "u/gundalow/invited/pending.json", None, "gundalow"),
            (
                "POST",
                "invites.json",
                {
                    "skip_email": True,
                    "description": f"Join Ansible {barcelona.city}",
                    "group_names": f"{barcelona.attendee_group},{provision_environment.MIGRATED_GROUP_NAME}",
                    "max_redemptions_allowed": 5_000,
                    "expires_at": "2035-05-01",
                },
                "gundalow",
            ),
            (
                "POST",
                "invites.json",
                {
                    "skip_email": True,
                    "description": (f"{provision_environment.WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{barcelona.city}"),
                    "group_names": f"{barcelona.attendee_group},{provision_environment.WORLD_MAP_GROUP_NAME}",
                    "max_redemptions_allowed": 5_000,
                    "expires_at": "2035-05-01",
                },
                "gundalow",
            ),
        ]
        assert log_messages.count("🟡 Created Meetup Pro invite: https://forum.example/invites/barcelona") == 1
        assert log_messages.count("🟡 Created World Map invite: https://forum.example/invites/barcelona") == 1

    def test_attendee_invite_title_on_email_invite_fails_before_creation(self, monkeypatch):
        from tools.environment import provision_environment

        london = next(city for city in provision_environment.CITIES if city.slug == "london")
        monkeypatch.setattr(provision_environment, "CITIES", (london,))
        requests = []

        def request(method, endpoint, payload=None, *, run_as=None):
            requests.append((method, endpoint, payload, run_as))
            return {
                "can_see_invite_details": True,
                "counts": {"pending": 1},
                "invites": [
                    {
                        "id": 1,
                        "description": f"Join Ansible {london.city}",
                        "email": "person@example.com",
                        "groups": [
                            {"name": london.attendee_group},
                            {"name": provision_environment.MIGRATED_GROUP_NAME},
                        ],
                    }
                ],
            }

        monkeypatch.setattr(provision_environment, "discourse_req", request)

        with pytest.raises(provision_environment.ApiError, match="attached to an email or domain invite"):
            provision_environment.reconcile_attendee_invites()

        assert len(requests) == 1

    def test_invite_expiry_preview_matches_only_valid_registered_links(self, monkeypatch):
        from tools.environment import update_meetup_invite_expiry

        london = next(city for city in update_meetup_invite_expiry.CITIES if city.slug == "london")
        monkeypatch.setattr(update_meetup_invite_expiry, "CITIES", (london,))
        responses = {
            "pending": {
                "can_see_invite_details": True,
                "counts": {"pending": 1},
                "invites": [
                    {
                        "id": 42,
                        "description": f"Join Ansible {london.city}",
                        "groups": [
                            {"name": london.attendee_group},
                            {"name": update_meetup_invite_expiry.MIGRATED_GROUP_NAME},
                        ],
                        "grants_admin": False,
                        "grants_moderator": False,
                        "expires_at": "2030-01-02T00:00:00Z",
                    }
                ],
            },
            "expired": {"can_see_invite_details": True, "counts": {"expired": 0}, "invites": []},
        }
        monkeypatch.setattr(
            update_meetup_invite_expiry,
            "discourse_get_json",
            lambda endpoint, **_kwargs: responses["expired" if "/expired.json" in endpoint else "pending"],
        )

        invites = update_meetup_invite_expiry.matching_invites()

        assert len(invites) == 1
        assert invites[0].invite_id == 42
        assert invites[0].description == f"Join Ansible {london.city}"
        assert invites[0].current_expiry == "2030-01-02"

    def test_invite_expiry_update_verifies_response_and_uses_requested_date(self, monkeypatch):
        from tools.environment import update_meetup_invite_expiry

        invite = update_meetup_invite_expiry.InviteExpiryTarget(
            invite_id=42,
            description="Join Ansible London",
            status="pending",
            current_expiry="2030-01-02",
        )
        requests = []

        def request(method, endpoint, payload, *, run_as):
            requests.append((method, endpoint, payload, run_as))
            return {"id": 42, "description": invite.description, "expires_at": "2035-05-01T00:00:00Z"}

        monkeypatch.setattr(update_meetup_invite_expiry, "discourse_req", request)

        update_meetup_invite_expiry.update_invite_expiry(invite)

        assert requests == [("PUT", "invites/42.json", {"expires_at": "2035-05-01"}, "gundalow")]

    def test_world_map_invite_conflicts_fail_before_duplicate_creation(self, monkeypatch):
        from tools.environment import provision_environment

        london = next(city for city in provision_environment.CITIES if city.slug == "london")
        monkeypatch.setattr(provision_environment, "CITIES", (london,))
        requests = []

        def request(method, endpoint, payload=None, *, run_as=None):
            requests.append((method, endpoint, payload, run_as))
            if method == "GET":
                return {
                    "can_see_invite_details": True,
                    "counts": {"pending": 1},
                    "invites": [
                        {
                            "id": 1,
                            "description": (
                                f"{provision_environment.WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{london.city}"
                            ),
                            "groups": [{"name": london.attendee_group}],
                        }
                    ],
                }
            raise AssertionError("A conflicting World Map invite must not trigger duplicate creation")

        monkeypatch.setattr(provision_environment, "discourse_req", request)

        with pytest.raises(provision_environment.ApiError, match="unexpected or duplicate group settings"):
            provision_environment.reconcile_attendee_invites()

        assert len(requests) == 1

    def test_meetup_pro_invite_with_extra_group_fails_before_creation(self, monkeypatch):
        from tools.environment import provision_environment

        london = next(city for city in provision_environment.CITIES if city.slug == "london")
        monkeypatch.setattr(provision_environment, "CITIES", (london,))
        requests = []

        def request(method, endpoint, payload=None, *, run_as=None):
            requests.append((method, endpoint, payload, run_as))
            return {
                "can_see_invite_details": True,
                "counts": {"pending": 1},
                "invites": [
                    {
                        "id": 1,
                        "description": f"Join Ansible {london.city}",
                        "groups": [
                            {"name": london.attendee_group},
                            {"name": provision_environment.MIGRATED_GROUP_NAME},
                            {"name": "unexpected-group"},
                        ],
                    }
                ],
            }

        monkeypatch.setattr(provision_environment, "discourse_req", request)

        with pytest.raises(provision_environment.ApiError, match="unexpected or duplicate group settings"):
            provision_environment.reconcile_attendee_invites()

        assert requests == [("GET", "u/gundalow/invited/pending.json", None, "gundalow")]

    def test_attendee_invites_fail_on_malformed_pending_response_before_creation(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []

        def request(method, endpoint, payload=None, *, run_as=None):
            requests.append((method, endpoint, payload, run_as))
            return {
                "can_see_invite_details": True,
                "counts": {"pending": 1},
                "invites": [{"description": "Join Ansible London", "groups": "not-a-list"}],
            }

        monkeypatch.setattr(provision_environment, "discourse_req", request)

        with pytest.raises(provision_environment.ApiError, match="invalid description or groups"):
            provision_environment.reconcile_attendee_invites()

        assert requests == [("GET", "u/gundalow/invited/pending.json", None, "gundalow")]

    def test_discourse_group_listing_uses_paginated_directory_endpoint(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []

        def request(method, endpoint):
            requests.append((method, endpoint))
            if endpoint == "groups.json?page=0":
                return {"groups": [{"name": "meetup-organisers-london"}]}
            if endpoint == "groups.json?page=1":
                return {"groups": []}
            raise AssertionError(f"Unexpected Discourse request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "discourse_req", request)

        groups = provision_environment.list_discourse_groups()

        assert groups == [{"name": "meetup-organisers-london"}]
        assert requests == [
            ("GET", "groups.json?page=0"),
            ("GET", "groups.json?page=1"),
        ]

    def test_template_settings_patch_only_differences(self, monkeypatch):
        from tools.environment import provision_environment

        settings = {"invoice_address_asked": True, "attendee_names_required": False}
        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "PATCH":
                settings.update(payload)
            return settings.copy()

        monkeypatch.setattr(provision_environment, "pretix_req", request)
        provision_environment.reconcile_pretix_event_settings(
            "template",
            {"invoice_address_asked": False, "attendee_names_required": True},
        )

        assert requests == [
            ("GET", "events/template/settings", None),
            (
                "PATCH",
                "events/template/settings",
                {"invoice_address_asked": False, "attendee_names_required": True},
            ),
        ]

    def test_template_settings_noop_does_not_patch(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []
        settings = {"invoice_address_asked": False, "attendee_names_required": True}

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            return settings.copy()

        monkeypatch.setattr(provision_environment, "pretix_req", request)
        provision_environment.reconcile_pretix_event_settings(
            "template", {"invoice_address_asked": False, "attendee_names_required": True}
        )

        assert requests == [
            ("GET", "events/template/settings", None),
        ]

    def test_template_creation_uses_only_public_event_api_fields(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []
        settings_calls = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            return {**payload, "slug": provision_environment.TEMPLATE_SLUG}

        monkeypatch.setattr(provision_environment, "pretix_req", request)
        monkeypatch.setattr(
            provision_environment,
            "reconcile_pretix_event_settings",
            lambda slug, settings: settings_calls.append((slug, settings)),
        )
        monkeypatch.setattr(provision_environment, "reconcile_template_ticket", lambda: 7)
        monkeypatch.setattr(provision_environment, "reconcile_template_checkout_sso", lambda: None)

        provision_environment.reconcile_pretix_template([])

        assert len(requests) == 1
        method, endpoint, payload = requests[0]
        assert (method, endpoint) == ("POST", "events")
        assert payload["live"] is False
        assert payload["is_public"] is False
        assert payload["timezone"] == "UTC"
        assert payload["plugins"] == [provision_environment.PRETIX_DISCOURSE_AUTH_PLUGIN]
        assert "is_template" not in payload
        assert settings_calls[0][0] == provision_environment.TEMPLATE_SLUG
        assert settings_calls[0][1][PRETIX_DIRECT_CHECKOUT_SETTING] is True

    def test_existing_template_does_not_require_api_unsupported_marker(self, monkeypatch):
        from tools.environment import provision_environment

        def unexpected_request(*_args, **_kwargs):
            raise AssertionError("Matching template should not require a detail read or patch")

        monkeypatch.setattr(provision_environment, "pretix_req", unexpected_request)
        monkeypatch.setattr(provision_environment, "reconcile_pretix_event_settings", lambda *_: None)
        monkeypatch.setattr(provision_environment, "reconcile_template_ticket", lambda: 7)
        monkeypatch.setattr(provision_environment, "reconcile_template_checkout_sso", lambda: None)

        provision_environment.reconcile_pretix_template(
            [
                {
                    "slug": provision_environment.TEMPLATE_SLUG,
                    "live": False,
                    "is_public": False,
                    "timezone": "UTC",
                    "plugins": [provision_environment.PRETIX_DISCOURSE_AUTH_PLUGIN],
                }
            ]
        )

    def test_template_checkout_sso_reconciles_enabled_setting(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []
        settings = {provision_environment.PRETIX_CHECKOUT_SSO_SETTING: False}

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "PATCH":
                settings.update(payload)
            return settings.copy()

        monkeypatch.setattr(provision_environment, "pretix_req", request)
        provision_environment.reconcile_template_checkout_sso()

        assert requests == [
            ("GET", f"events/{provision_environment.TEMPLATE_SLUG}/settings", None),
            (
                "PATCH",
                f"events/{provision_environment.TEMPLATE_SLUG}/settings",
                {provision_environment.PRETIX_CHECKOUT_SSO_SETTING: True},
            ),
        ]

    def test_template_plugins_preserve_existing_and_enable_discourse_auth(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []
        event = {
            "slug": provision_environment.TEMPLATE_SLUG,
            "live": False,
            "is_public": False,
            "timezone": "UTC",
            "plugins": ["pretix_other_plugin"],
        }

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "PATCH":
                event.update(payload)
            return event.copy()

        monkeypatch.setattr(provision_environment, "pretix_req", request)
        monkeypatch.setattr(provision_environment, "reconcile_pretix_event_settings", lambda *_: None)
        monkeypatch.setattr(provision_environment, "reconcile_template_ticket", lambda: 7)
        monkeypatch.setattr(provision_environment, "reconcile_template_checkout_sso", lambda: None)

        provision_environment.reconcile_pretix_template([event.copy()])

        assert requests == [
            (
                "PATCH",
                f"events/{provision_environment.TEMPLATE_SLUG}",
                {"plugins": [provision_environment.PRETIX_DISCOURSE_AUTH_PLUGIN, "pretix_other_plugin"]},
            )
        ]

    def test_pretix_teams_do_not_require_pretix_two_factor_authentication(self, monkeypatch, caplog):
        import logging

        from tools.environment import provision_environment

        requests = []
        created_teams = {}
        next_id = 1

        def list_all(endpoint):
            if endpoint == "teams":
                return []
            if endpoint == "events":
                return []
            raise AssertionError(f"Unexpected Pretix list endpoint: {endpoint}")

        def request(method, endpoint, payload=None):
            nonlocal next_id
            requests.append((method, endpoint, payload))
            if method == "POST" and endpoint == "teams":
                team = {**payload, "id": next_id}
                created_teams[next_id] = team
                next_id += 1
                return team
            if method == "GET" and endpoint.startswith("teams/"):
                return created_teams[int(endpoint.split("/")[1])]
            raise AssertionError(f"Unexpected Pretix request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "pretix_list_all", list_all)
        monkeypatch.setattr(provision_environment, "pretix_req", request)
        caplog.set_level(logging.INFO, logger=provision_environment.logger.name)

        provision_environment.reconcile_pretix_teams()

        team_creations = [payload for method, endpoint, payload in requests if method == "POST" and endpoint == "teams"]
        assert len(team_creations) == len(provision_environment.CITIES) + 1
        assert all(team["require_2fa"] is False for team in team_creations)
        messages = [record.getMessage() for record in caplog.records]
        for city in provision_environment.CITIES:
            assert city.city in messages
            assert f"  🟡 {city.team_name}: Created" in messages

    def test_template_ticket_reconciles_item_and_quota_drift(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []
        item = {
            "id": 7,
            "name": {"en": provision_environment.DEFAULT_ITEM_NAME},
            "default_price": "2.00",
            "active": False,
            "admission": False,
        }
        quota = {"id": 9, "name": provision_environment.DEFAULT_QUOTA_NAME, "size": 50, "items": []}

        def list_all(endpoint):
            if endpoint == f"events/{provision_environment.TEMPLATE_SLUG}/items":
                return [item.copy()]
            if endpoint == f"events/{provision_environment.TEMPLATE_SLUG}/quotas":
                return [quota.copy()]
            raise AssertionError(f"Unexpected Pretix list endpoint: {endpoint}")

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "PATCH" and endpoint.endswith("/items/7"):
                item.update(payload)
                return item.copy()
            if method == "PATCH" and endpoint.endswith("/quotas/9"):
                quota.update(payload)
                return quota.copy()
            raise AssertionError(f"Unexpected Pretix request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "pretix_list_all", list_all)
        monkeypatch.setattr(provision_environment, "pretix_req", request)

        provision_environment.reconcile_template_ticket()

        assert [request[0:2] for request in requests] == [
            ("PATCH", f"events/{provision_environment.TEMPLATE_SLUG}/items/7"),
            ("PATCH", f"events/{provision_environment.TEMPLATE_SLUG}/quotas/9"),
        ]
        assert item["default_price"] == DEFAULT_ITEM_PRICE
        assert item["active"] is True
        assert item["admission"] is True
        assert item["generate_tickets"] is True
        assert quota["size"] == 100
        assert quota["items"] == [7]

    def test_pretix_empty_metadata_choices_accepts_null_and_empty_list(self, monkeypatch):
        from tools.environment import provision_environment

        assert provision_environment.same_configuration_value("choices", None, [])
        assert provision_environment.same_configuration_value("choices", [], None)

        requests = []
        prop = {
            "id": 4,
            "name": "forum_topic_url",
            "default": "https://old.example/events",
            "choices": None,
            "required": False,
            "protected": False,
        }

        def list_all(endpoint):
            assert endpoint == "event_meta_properties"
            return [prop.copy()]

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            assert method == "PATCH"
            prop.update(payload)
            return prop.copy()

        monkeypatch.setattr(provision_environment, "pretix_list_all", list_all)
        monkeypatch.setattr(provision_environment, "pretix_req", request)

        provision_environment.reconcile_pretix_meta_property()

        assert len(requests) == 1
        assert "choices" not in requests[0][2]
        assert prop["choices"] is None
        assert prop["protected"] is True

    def test_city_plans_are_built_from_registered_cities(self):
        from tools.environment import provision_environment

        plans = provision_environment.build_city_forum_plans()

        assert [plan.city for plan in plans] == sorted(
            provision_environment.CITIES, key=lambda city: city.city.casefold()
        )
        london_plan = next(plan for plan in plans if plan.city.slug == "london")
        assert london_plan.organiser_group_name == "meetup-organisers-london"
        assert london_plan.attendee_group_name == "meetup-attendee-london"

    def test_city_organiser_group_allows_messages_from_everyone(self):
        from tools.environment import provision_environment

        london = next(city for city in provision_environment.CITIES if city.slug == "london")
        settings = provision_environment.CityForumPlan(city=london).organiser_group_settings()

        assert settings["messageable_level"] == provision_environment.GROUP_MESSAGEABLE_EVERYONE
        assert settings["messageable_level"] == 99

    def test_group_reconciliation_updates_organiser_messageable_level(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "GET":
                return {"group": {"messageable_level": 0}}
            if method == "PUT":
                return {"group": {"messageable_level": provision_environment.GROUP_MESSAGEABLE_EVERYONE}}
            raise AssertionError(f"Unexpected Discourse request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "discourse_req", request)
        provision_environment.reconcile_discourse_group(
            "meetup-organisers-london",
            12,
            {"messageable_level": provision_environment.GROUP_MESSAGEABLE_EVERYONE},
        )

        assert requests == [
            ("GET", "groups/by-id/12.json", None),
            (
                "PUT",
                "groups/12.json",
                {
                    "group": {"messageable_level": provision_environment.GROUP_MESSAGEABLE_EVERYONE},
                    "update_existing_users": "true",
                },
            ),
        ]

    def test_group_reconciliation_updates_tracking_with_one_read(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "GET":
                return {"group": {"tracking_category_ids": []}}
            if method == "PUT":
                return {"group": {"tracking_category_ids": [42]}}
            raise AssertionError(f"Unexpected Discourse request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "discourse_req", request)
        provision_environment.reconcile_discourse_group(
            "meetup-organisers-london",
            12,
            {"tracking_category_ids": [42]},
        )

        assert requests == [
            ("GET", "groups/by-id/12.json", None),
            (
                "PUT",
                "groups/12.json",
                {"group": {"tracking_category_ids": [42]}, "update_existing_users": "true"},
            ),
        ]

    def test_group_reconciliation_noop_uses_one_read(self, monkeypatch):
        from tools.environment import provision_environment

        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            return {"group": {"tracking_category_ids": [42]}}

        monkeypatch.setattr(provision_environment, "discourse_req", request)
        provision_environment.reconcile_discourse_group(
            "meetup-organisers-london",
            12,
            {"tracking_category_ids": [42]},
        )

        assert requests == [("GET", "groups/by-id/12.json", None)]

    def test_resource_status_lists_changed_and_already_correct_fields(self, caplog):
        import logging

        from tools.environment import provision_environment

        caplog.set_level(logging.INFO, logger=provision_environment.logger.name)
        provision_environment.set_log_scope("Test City")
        provision_environment.log_resource_status(
            "meetup-organisers-london",
            {"visibility_level": 1, "members_visibility_level": 2},
            {"visibility_level": 0, "members_visibility_level": 2},
        )

        messages = [record.getMessage() for record in caplog.records]
        assert "  🟡 meetup-organisers-london: Updated" in messages
        assert "    🟡 visibility: Updated" in messages
        assert "    ✅ member visibility: Already correct" in messages

    def test_resource_status_marks_created_fields_as_verified(self, caplog):
        import logging

        from tools.environment import provision_environment

        caplog.set_level(logging.INFO, logger=provision_environment.logger.name)
        provision_environment.set_log_scope("Test City")
        provision_environment.log_resource_status(
            "meetup-attendee-london",
            {"visibility_level": 3, "members_visibility_level": 3},
            None,
        )

        messages = [record.getMessage() for record in caplog.records]
        assert "  🟡 meetup-attendee-london: Created" in messages
        assert "    ✅ visibility: Already correct" in messages
        assert "    ✅ member visibility: Already correct" in messages

    def test_resource_status_marks_manual_fields_for_follow_up(self, caplog):
        import logging

        from tools.environment import provision_environment

        caplog.set_level(logging.INFO, logger=provision_environment.logger.name)
        provision_environment.set_log_scope("Manual City")
        provision_environment.log_resource_status(
            "meetup-attendee-manual-city",
            {"description": "desired"},
            {"description": "custom"},
            {"description": "OK:MANUAL"},
        )

        assert "    ❓ description: Manual follow-up" in [record.getMessage() for record in caplog.records]

    def test_provisioning_api_failure_has_failure_marker(self, caplog):
        import logging

        from tools.common import ansible_events_lib

        caplog.set_level(logging.ERROR, logger=ansible_events_lib.logger.name)

        def fail():
            raise ansible_events_lib.ApiError("test failure")

        with pytest.raises(SystemExit):
            ansible_events_lib.run_cli(fail)

        assert "❌ Command failed: test failure" in caplog.text

    def test_city_category_uses_reply_only_default_and_city_organiser_access(self, monkeypatch, caplog):
        import logging

        from tools.environment import provision_environment
        from tools.common.ansible_events_lib import get_city

        current = {
            "id": 51,
            "name": "London",
            "parent_category_id": provision_environment.DISCOURSE_PARENT_CATEGORY_ID,
            "color": "000000",
            "text_color": "FFFFFF",
            "description": "Old description",
            "moderating_group_ids": [],
            "group_permissions": [{"group_id": 0, "group_name": "everyone", "permission_type": 1}],
        }
        plan = provision_environment.CityForumPlan(city=get_city("london"), organiser_group_id=9, category_id=51)
        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "GET" and endpoint == "c/51/show.json":
                return {"category": current.copy()}
            if method == "PUT" and endpoint == "categories/51.json":
                current.update({key: value for key, value in payload.items() if key != "permissions"})
                if "permissions" in payload:
                    current["group_permissions"] = [
                        {
                            "group_id": 0 if name == "everyone" else 9,
                            "group_name": name,
                            "permission_type": permission,
                        }
                        for name, permission in payload["permissions"].items()
                    ]
                return {"category": current.copy()}
            raise AssertionError(f"Unexpected Discourse request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "discourse_req", request)
        caplog.set_level(logging.INFO, logger=provision_environment.logger.name)
        provision_environment.reconcile_city_category_access(
            [current.copy()],
            {51: plan},
            {"meetup-organisers-london": {"id": 9}},
        )

        update = next(payload for method, _, payload in requests if method == "PUT")
        assert update["permissions"] == {
            "everyone": provision_environment.CATEGORY_PERMISSION_CREATE_POST,
            "meetup-organisers-london": provision_environment.CATEGORY_PERMISSION_FULL,
        }
        assert update["moderating_group_ids"] == [9]
        assert "description" not in update
        assert current["description"] == "Old description"
        assert sum(method == "GET" for method, _, _ in requests) == 2
        messages = [record.getMessage() for record in caplog.records]
        assert "London" in messages
        assert "  🟡 Events > London: Updated" in messages

    def test_new_city_category_about_text_has_actions_and_keeps_instruction_out_of_message_body(self, monkeypatch):
        from tools.environment import provision_environment
        from tools.common.ansible_events_lib import get_city

        plan = provision_environment.CityForumPlan(city=get_city("london"), organiser_group_id=9)
        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "POST" and endpoint == "categories.json":
                return {"category": {"id": 51, "topic_url": "/t/about-london-category/151"}}
            if method == "PUT" and endpoint == "t/151/make_unlisted.json":
                return {}
            raise AssertionError(f"Unexpected Discourse request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "discourse_req", request)
        assert provision_environment.ensure_city_category_exists(plan, [])
        description = next(payload["description"] for method, endpoint, payload in requests if method == "POST")

        assert "Welcome to Ansible meetups in London" in description
        assert "Reply here to start a public conversation" in description
        assert "Please add @meetup-organisers-london as a recipient." in description
        contact_match = re.search(r"\[message the organisers privately\]\(([^)]+)\)", description)
        assert contact_match is not None
        contact = urlparse(contact_match.group(1))
        assert contact.path == "/new-message"
        assert parse_qs(contact.query) == {
            "groupname": ["meetup-admins"],
            "title": ["London — Meetup planning"],
        }
        assert requests[-1][0:2] == ("PUT", "t/151/make_unlisted.json")

    def test_organizer_access_is_removed_everywhere_except_own_subcategory(self, monkeypatch):
        from tools.environment import provision_environment
        from tools.common.ansible_events_lib import get_city

        categories = [
            {"id": 11},
            {"id": 12},
        ]
        current = {
            11: {
                "moderating_group_ids": [9, 10],
                "group_permissions": [
                    {"group_id": 0, "group_name": "everyone", "permission_type": 2},
                    {"group_id": 9, "group_name": "meetup-organisers-london", "permission_type": 1},
                    {"group_id": 10, "group_name": "meetup-organisers-barcelona", "permission_type": 1},
                ],
            },
            12: {
                "moderating_group_ids": [10, 15],
                "group_permissions": [
                    {"group_id": 0, "group_name": "everyone", "permission_type": 2},
                    {"group_id": 9, "group_name": "meetup-organisers-london", "permission_type": 1},
                    {"group_id": 10, "group_name": "meetup-organisers-barcelona", "permission_type": 1},
                ],
            },
        }
        london = provision_environment.CityForumPlan(city=get_city("london"), organiser_group_id=9, category_id=11)

        def request(method, endpoint, payload=None):
            if method == "GET" and endpoint.startswith("c/") and endpoint.endswith("/show.json"):
                category_id = int(endpoint.split("/")[1])
                return {"category": current[category_id].copy()}
            if method == "PUT" and endpoint.startswith("categories/"):
                category_id = int(endpoint.split("/")[1].split(".")[0])
                current[category_id].update({key: value for key, value in payload.items() if key != "permissions"})
                if "permissions" in payload:
                    current[category_id]["group_permissions"] = [
                        {
                            "group_id": 0 if name == "everyone" else (9 if name.endswith("london") else 15),
                            "group_name": name,
                            "permission_type": permission,
                        }
                        for name, permission in payload["permissions"].items()
                    ]
                return {}
            raise AssertionError(f"Unexpected Discourse request: {method} {endpoint}")

        monkeypatch.setattr(provision_environment, "discourse_req", request)
        provision_environment.reconcile_city_category_access(
            categories,
            {11: london},
            {
                "meetup-organisers-london": {"id": 9},
                "meetup-organisers-barcelona": {"id": 10},
            },
        )

        assert current[11]["moderating_group_ids"] == [9]
        assert current[11]["group_permissions"] == [
            {"group_id": 0, "group_name": "everyone", "permission_type": 2},
            {"group_id": 9, "group_name": "meetup-organisers-london", "permission_type": 1},
        ]
        assert current[12]["moderating_group_ids"] == [15]
        assert current[12]["group_permissions"] == [{"group_id": 0, "group_name": "everyone", "permission_type": 2}]


class TestForumFirstEventCreation:
    def test_manual_luma_checks_are_marked_in_cli_output(self, capsys):
        from tools.events import create_event

        create_event._print_luma_manual_checks()

        output = capsys.readouterr().out
        assert output.count("❓") == 5
        assert "map pin" in output
        assert "Auto" in output
        assert "publish new events manually" in output
        assert "Calendar Settings" in output

    def test_forum_topic_rejects_explicit_draft_only_capacity_even_when_zero(self, monkeypatch):
        from tools.events import create_event

        monkeypatch.setattr(
            "sys.argv",
            ["create_event", "--forum-topic", "https://forum.ansible.com/t/london/123", "--capacity", "0"],
        )
        with pytest.raises(SystemExit) as error:
            create_event.main()
        assert error.value.code == 2

    def test_pretix_clone_uses_template_query_parameter(self, monkeypatch):
        from tools.events import create_event, sync_luma

        city = create_event.get_city("london")
        assert city is not None
        requests = []
        event = {
            "slug": "london-feb-2027",
            "name": {"en": "Ansible London: Feb 2027"},
            "date_from": "2027-02-24T18:00:00",
            "date_to": "2027-02-24T21:00:00",
            "timezone": "Europe/London",
            "plugins": [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN],
        }
        list_data = {
            "events": [],
            "teams": [{"id": 42, "name": city.team_name}],
            "events/london-feb-2027/quotas": [],
            "events/london-feb-2027/items": [{"id": 7, "name": {"en": "RSVP"}}],
        }

        def list_all(endpoint):
            return list_data[endpoint]

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if method == "GET" and endpoint == f"events/{create_event.TEMPLATE_SLUG}":
                return {
                    "slug": create_event.TEMPLATE_SLUG,
                    "plugins": [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN],
                }
            if method == "GET" and endpoint == f"events/{create_event.TEMPLATE_SLUG}/settings":
                return {
                    create_event.PRETIX_CHECKOUT_SSO_SETTING: True,
                    create_event.PRETIX_DIRECT_CHECKOUT_SETTING: True,
                }
            if method == "POST" and endpoint == f"events?clone_from={create_event.TEMPLATE_SLUG}":
                event.update(payload)
                event["plugins"] = [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN]
                return {"slug": "london-feb-2027"}
            if method == "GET" and endpoint == "events/london-feb-2027":
                return event.copy()
            if method == "GET" and endpoint == "events/london-feb-2027/settings":
                return {
                    create_event.PRETIX_CHECKOUT_SSO_SETTING: True,
                    create_event.PRETIX_DIRECT_CHECKOUT_SETTING: True,
                }
            if method == "GET" and endpoint == "teams/42":
                return {"limit_events": []}
            if method == "PATCH" and endpoint == "events/london-feb-2027/items/7":
                list_data["events/london-feb-2027/items"][0].update(payload or {})
                return list_data["events/london-feb-2027/items"][0].copy()
            return {}

        monkeypatch.setattr(create_event, "check_event_exists", lambda slug: slug == create_event.TEMPLATE_SLUG)
        monkeypatch.setattr(create_event, "pretix_list_all", list_all)
        monkeypatch.setattr(create_event, "pretix_req", request)
        from tools.environment import provision_environment

        monkeypatch.setattr(provision_environment, "reconcile_pretix_event_settings", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(provision_environment, "pretix_req", request)

        source = {
            "city": city,
            "start": sync_luma.datetime(2027, 2, 24, 18, 0),
            "end": sync_luma.datetime(2027, 2, 24, 21, 0),
            "url": "https://forum.ansible.com/t/ansible-london-feb-2027/12345",
            "name": "Ansible London: Feb 2027",
            "capacity": 100,
            "timezone": "Europe/London",
        }
        url = create_event._provision_pretix_from_forum(source)

        create_request = next(call for call in requests if call[0] == "POST")
        assert create_request[1] == f"events?clone_from={create_event.TEMPLATE_SLUG}"
        assert create_request[2]["meta_data"]["forum_topic_url"].endswith("/12345")
        assert "clone_from" not in create_request[2]
        assert url.endswith("/ansible-meetups/london-feb-2027/")
        rsvp_item_updates = [
            call for call in requests if call[0] == "PATCH" and call[1] == "events/london-feb-2027/items/7"
        ]
        assert len(rsvp_item_updates) == 1
        expected_updates = create_event.PRETIX_DEFAULT_ITEM_SETTINGS.copy()
        expected_updates.pop("name")
        assert rsvp_item_updates[0][2] == expected_updates

        list_data["events"] = [event.copy()]
        assert create_event._provision_pretix_from_forum(source) == url
        assert sum(call[0] == "POST" and call[1].startswith("events?clone_from=") for call in requests) == 1
        assert (
            len([call for call in requests if call[0] == "PATCH" and call[1] == "events/london-feb-2027/items/7"]) == 1
        )

    def test_pretix_template_preflight_fails_closed_if_checkout_sso_is_disabled(self, monkeypatch):
        from tools.events import create_event

        monkeypatch.setattr(
            create_event,
            "pretix_req",
            lambda method, endpoint, payload=None: (
                {"slug": create_event.TEMPLATE_SLUG, "plugins": [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN]}
                if endpoint == f"events/{create_event.TEMPLATE_SLUG}"
                else {create_event.PRETIX_CHECKOUT_SSO_SETTING: False}
            ),
        )

        with pytest.raises(create_event.ApiError) as exc_info:
            create_event._preflight_pretix_template()
        assert "does not require Forum SSO checkout" in str(exc_info.value)

    def test_pretix_template_preflight_fails_closed_if_direct_checkout_is_disabled(self, monkeypatch):
        from tools.events import create_event

        monkeypatch.setattr(
            create_event,
            "pretix_req",
            lambda method, endpoint, payload=None: (
                {"slug": create_event.TEMPLATE_SLUG, "plugins": [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN]}
                if endpoint == f"events/{create_event.TEMPLATE_SLUG}"
                else {
                    create_event.PRETIX_CHECKOUT_SSO_SETTING: True,
                    create_event.PRETIX_DIRECT_CHECKOUT_SETTING: False,
                }
            ),
        )

        with pytest.raises(create_event.ApiError) as exc_info:
            create_event._preflight_pretix_template()
        assert "does not redirect directly to checkout" in str(exc_info.value)

    def test_pretix_template_preflight_fails_closed_if_plugin_is_missing(self, monkeypatch):
        from tools.events import create_event

        monkeypatch.setattr(
            create_event,
            "pretix_req",
            Mock(return_value={"slug": create_event.TEMPLATE_SLUG, "plugins": ["pretix_other_plugin"]}),
        )

        with pytest.raises(create_event.ApiError) as exc_info:
            create_event._preflight_pretix_template()
        assert "missing 'pretix_discourse_auth'" in str(exc_info.value)

    def test_existing_pretix_event_reconciliation_updates_details_and_enables_sso(self, monkeypatch):
        from tools.events import create_event, sync_luma
        from tools.environment import provision_environment

        city = create_event.get_city("london")
        assert city is not None
        event = {
            "slug": "london-feb-2027",
            "name": {"en": "Old title"},
            "date_from": "2027-02-23T18:00:00",
            "date_to": "2027-02-23T21:00:00",
            "timezone": "Europe/London",
            "plugins": ["pretix_other_plugin"],
        }
        settings = {create_event.PRETIX_CHECKOUT_SSO_SETTING: False}
        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if endpoint == "events/london-feb-2027" and method == "PATCH":
                event.update(payload)
                return event.copy()
            if endpoint == "events/london-feb-2027":
                return event.copy()
            if endpoint == "events/london-feb-2027/settings" and method == "PATCH":
                settings.update(payload)
            if endpoint == "events/london-feb-2027/settings":
                return settings.copy()
            raise AssertionError(f"Unexpected Pretix request: {method} {endpoint}")

        monkeypatch.setattr(create_event, "pretix_req", request)
        monkeypatch.setattr(
            provision_environment,
            "reconcile_pretix_event_settings",
            lambda _slug, settings: requests.append(("SETTINGS", settings)),
        )
        monkeypatch.setattr(create_event, "pretix_list_all", lambda _endpoint: [{"id": 7, "name": {"en": "RSVP"}}])
        create_event._reconcile_pretix_event(
            {
                "city": city,
                "start": sync_luma.datetime(2027, 2, 24, 18, 0),
                "end": sync_luma.datetime(2027, 2, 24, 21, 0),
                "name": "Ansible London: Feb 2027",
                "timezone": "Europe/London",
                "url": "https://forum.ansible.com/t/ansible-london-feb-2027/12345",
            },
            "london-feb-2027",
        )

        event_patch = next(call[2] for call in requests if call[0] == "PATCH" and call[1] == "events/london-feb-2027")
        assert event_patch["name"] == {"en": "Ansible London: Feb 2027"}
        assert event_patch["date_from"] == "2027-02-24T18:00:00Z"
        assert event_patch["date_to"] == "2027-02-24T21:00:00Z"
        assert event_patch["plugins"] == [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN, "pretix_other_plugin"]
        event_settings = next(call[1] for call in requests if call[0] == "SETTINGS")
        organiser_message_url = create_event._organiser_message_url("london", "london-feb-2027")
        assert event_settings["invoice_address_asked"] is False
        assert event_settings["attendee_names_asked"] is True
        assert event_settings["attendee_names_required"] is True
        assert event_settings[create_event.PRETIX_CHECKOUT_SSO_SETTING] is True
        assert event_settings[create_event.PRETIX_DIRECT_CHECKOUT_SETTING] is True
        assert event_settings["checkout_success_text"] == {
            "en": (
                "Thanks for registering! We’re happy you’re coming. See you at **Ansible London: Feb 2027** on "
                "**24 February 2027**.\n\n"
                "- **Join in:** [Reply to the event post]"
                "(https://forum.ansible.com/t/ansible-london-feb-2027/12345). What would you like to learn about "
                "Ansible?\n"
                "- **Would you like to speak?** Share an Ansible tip, demo, or short talk for this or a future meetup. "
                "Rough ideas are welcome; reply to the post and we’ll help shape them.\n"
                "- **Invite others:** [Share the event post]"
                "(https://forum.ansible.com/t/ansible-london-feb-2027/12345).\n\n"
                "New to Ansible or a long-time user? You’re welcome. Check the event post for each session’s level and "
                "prerequisites. For personal access needs, "
                f"[message the organisers privately]({organiser_message_url}).\n\n"
                "New to the Ansible Forum?\n\n"
                "- [Read the welcome post]"
                "(https://forum.ansible.com/t/welcome-to-the-ansible-community/5)\n"
                "- [Get help with Ansible](https://forum.ansible.com/c/help/6/none)\n"
                "- [Follow Ansible project updates](https://forum.ansible.com/c/project/7)\n"
                "- [Read the Bullhorn newsletter](https://forum.ansible.com/c/news/bullhorn/17)"
            )
        }

    def test_existing_pretix_event_with_utc_dates_is_not_repatched(self, monkeypatch):
        from tools.events import create_event, sync_luma
        from tools.environment import provision_environment

        event = {
            "slug": "london-feb-2027",
            "name": {"en": "Ansible London: Feb 2027"},
            "date_from": "2027-02-24T18:00:00Z",
            "date_to": "2027-02-24T21:00:00Z",
            "timezone": "Europe/London",
            "plugins": [create_event.PRETIX_DISCOURSE_AUTH_PLUGIN, "pretix_other_plugin"],
        }
        requests = []

        def request(method, endpoint, payload=None):
            requests.append((method, endpoint, payload))
            if endpoint == "events/london-feb-2027":
                return event.copy()
            if endpoint == "events/london-feb-2027/settings":
                return {create_event.PRETIX_CHECKOUT_SSO_SETTING: True}
            raise AssertionError(f"Unexpected Pretix request: {method} {endpoint}")

        monkeypatch.setattr(create_event, "pretix_req", request)
        monkeypatch.setattr(provision_environment, "reconcile_pretix_event_settings", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(create_event, "pretix_list_all", lambda _endpoint: [{"id": 7, "name": {"en": "RSVP"}}])
        create_event._reconcile_pretix_event(
            {
                "start": sync_luma.datetime(2027, 2, 24, 18, 0),
                "end": sync_luma.datetime(2027, 2, 24, 21, 0),
                "name": "Ansible London: Feb 2027",
                "city": create_event.get_city("london"),
                "timezone": "Europe/London",
                "url": "https://forum.ansible.com/t/ansible-london-feb-2027/12345",
            },
            "london-feb-2027",
        )

        assert not any(method == "PATCH" for method, _, _ in requests)

    def test_final_forum_update_removes_legacy_share_sections_and_preserves_luma_footer(self, monkeypatch):
        from tools.events import create_event, sync_luma

        raw = create_event.build_forum_draft_markdown(
            city="london",
            event_name="Ansible London: Feb 2027",
            start=sync_luma.datetime(2027, 2, 24, 18, 0),
            end=sync_luma.datetime(2027, 2, 24, 21, 0),
            timezone="Europe/London",
            capacity=100,
            organiser="alice",
            venue="Red Hat, 20 York Road, London, SE1 7ND",
            agenda="Two talks and community networking.",
            cfp="Reply with a title and short abstract.",
        )
        # Model a post that still has both obsolete generated share sections.
        raw = raw.split("### Accessibility and getting there", maxsplit=1)[0].rstrip()
        raw += "\n\n<!-- organiser message link pending -->\n"
        raw += "\n\n### Share\n\nOld plain-text share copy.\n\n### Share this event\n\nOld broken social links.\n"
        luma_url = "https://luma.com/ansible-london"
        raw += (
            f"\n\n{sync_luma.FOOTER_START}\n\n"
            f"Also listed on Luma: [View the event]({luma_url})\n\n{sync_luma.FOOTER_END}\n"
        )
        discourse_update = Mock(return_value={})
        monkeypatch.setattr(create_event, "discourse_req", discourse_update)

        updated = create_event._update_forum_post(
            post_id=123,
            raw=raw,
            run_as="alice",
            pretix_url="https://rsvp.ansible.com/ansible-meetups/london-feb-2027/",
            luma_url=luma_url,
        )

        assert f"Also listed on Luma: [View the event]({luma_url}?utm_source=forum)" in updated
        assert "### Share" not in updated
        assert "Share this event" not in updated
        assert "Old broken social links" not in updated
        pretix_url = "https://rsvp.ansible.com/ansible-meetups/london-feb-2027/"
        assert f"[RSVP via Pretix]({pretix_url})" in updated
        assert "organiser message link pending" not in updated
        assert (
            "[Message the organisers privately]("
            + create_event._organiser_message_url("london", "london-feb-2027")
            + ")"
        ) in updated
        assert "Example after provisioning:" not in updated
        assert updated.count(sync_luma.FOOTER_START) == 1
        metadata = create_event.parse_event_metadata(updated)
        assert metadata["luma_url"] == luma_url
        assert metadata["pretix_url"] == pretix_url
        discourse_update.assert_called_once()

    def test_public_readability_does_not_control_luma_release_visibility(self):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london/123",
            raw="Agenda",
            start_at=sync_luma.datetime(2027, 3, 12, 18, 0, tzinfo=sync_luma.UTC),
            end_at=None,
            timezone="Etc/UTC",
            location=None,
            recurring=False,
            can_edit=True,
            pretix_url="https://rsvp.ansible.com/ansible-meetups/london-mar-2027/",
            forum_is_public=True,
            luma_is_public=False,
        )

        assert sync_luma._create_payload(event)["visibility"] == "private"

    def test_event_metadata_round_trips_and_updates_only_requested_fields(self):
        from tools.events import create_event

        raw = create_event.event_metadata(city="London", capacity=80, organiser="alice")
        assert create_event.parse_event_metadata(raw) == {
            "city": "london",
            "capacity": 80,
            "organiser": "alice",
            "pretix_url": None,
            "luma_url": None,
        }
        updated = create_event.update_event_metadata(
            raw, pretix_url="https://rsvp.ansible.com/ansible/london-mar-2027/"
        )
        metadata = create_event.parse_event_metadata(updated)
        assert metadata["pretix_url"] == "https://rsvp.ansible.com/ansible/london-mar-2027/"
        assert metadata["luma_url"] is None

    @pytest.mark.parametrize(
        "raw",
        [
            "no metadata",
            "<!-- meetup-event-meta:v1 {bad json} -->",
            "<!-- meetup-event-meta:v1 {} --><!-- meetup-event-meta:v1 {} -->",
        ],
    )
    def test_event_metadata_rejects_missing_malformed_or_duplicate_markers(self, raw):
        from tools.events import create_event

        with pytest.raises(create_event.ApiError):
            create_event.parse_event_metadata(raw)

    def test_forum_draft_uses_canonical_city_and_includes_editable_capacity(self):
        from tools.events import create_event

        markdown = create_event.build_forum_draft_markdown(
            city="london",
            event_name="Ansible Community Meetup — London",
            start=create_event.datetime(2027, 3, 12, 18, 0),
            end=create_event.datetime(2027, 3, 12, 21, 0),
            timezone="Europe/London",
            capacity=80,
            organiser="alice",
            venue="Community Hall",
            agenda="Ansible automation stories",
            cfp="Reply with a title and abstract",
        )

        assert '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00"' in markdown
        assert '<!-- meetup-event-meta:v1 {"city":"london","capacity":80,"organiser":"alice"' in markdown
        assert "### Details" not in markdown
        assert "**Date**" not in markdown
        assert "**Time**" not in markdown
        assert "**Venue:** Community Hall" in markdown
        assert "Reply with a title and abstract" in markdown
        assert "Pretix registration link will be added after review." in markdown
        assert "Looking for another meetup?" in markdown
        assert "https://forum.ansible.com/c/events/8" in markdown
        assert "Forum account:" in markdown
        assert "most Ansible Community events have moved from Meetup Pro" in markdown
        assert "Would you like to share your story at this or a future meetup?" in markdown
        assert "Coming on your own?" not in markdown
        assert "https://forum.ansible.com/tag/event-slides/440" in markdown
        assert markdown.count("organiser message link pending") == 1

    def test_local_event_time_rejects_offsets_and_end_must_follow_start(self):
        from tools.events import create_event

        with pytest.raises(create_event.ApiError, match="without a timezone offset"):
            create_event._local_datetime("2027-03-12T18:00+01:00", "Start")
        with pytest.raises(create_event.ApiError, match="for example 2030-05-05T18:00"):
            create_event._local_datetime("2030-05-0518:00", "Start")
        with pytest.raises(create_event.ApiError):
            create_event._forum_topic_id("https://forum.ansible.com/events")

    def test_source_validation_reports_each_content_check_and_rejects_placeholders(self, capsys):
        from tools.events import create_event

        valid_post = (
            "## Ansible Meetup in London\n"
            "### RSVP\nPretix registration link will be added after review.\n"
            "### Agenda\nWelcome, two talks, and community networking.\n"
            "### Call for proposals\nReply with a title, short abstract, and one-line speaker bio.\n"
        )
        create_event.validate_forum_event_content(
            valid_post,
            event_name="Ansible Meetup in London",
            pretix_url=None,
        )
        output = capsys.readouterr().out
        assert "[PASS] Post heading" in output
        assert "[PASS] Call for proposals" in output
        assert "[PASS] RSVP" in output

        story_post = valid_post.replace("### Call for proposals", "## Share your story")
        create_event.validate_forum_event_content(
            story_post,
            event_name="Ansible Meetup in London",
            pretix_url=None,
        )
        assert "[PASS] Call for proposals" in capsys.readouterr().out

        invalid_story_post = story_post.replace("## Share your story", "### Share your story")
        with pytest.raises(create_event.ApiError, match="Call for proposals"):
            create_event.validate_forum_event_content(
                invalid_story_post,
                event_name="Ansible Meetup in London",
                pretix_url=None,
            )

        invalid_post = valid_post.replace(
            "Welcome, two talks, and community networking.", "Agenda to be confirmed."
        ).replace(
            "Reply with a title, short abstract, and one-line speaker bio.",
            "CFP details to be added.",
        )
        with pytest.raises(create_event.ApiError, match="Call for proposals"):
            create_event.validate_forum_event_content(
                invalid_post,
                event_name="Ansible Meetup in London",
                pretix_url=None,
            )
        output = capsys.readouterr().out
        assert "[FAIL] Call for proposals" in output
        assert "[PASS] RSVP" in output
        with pytest.raises(create_event.ApiError, match="RSVP"):
            create_event.validate_forum_event_content(
                valid_post.replace(
                    "Pretix registration link will be added after review.",
                    "[RSVP via Pretix](https://rsvp.ansible.com/wrong-event/)",
                ),
                event_name="Ansible Meetup in London",
                pretix_url="https://rsvp.ansible.com/london-mar-2027/",
            )

    def test_source_validation_ignores_agenda_and_accepts_h2_rsvp(self, capsys):
        from tools.events import create_event

        forum_post = (
            "## Ansible London: Feb 2027\n"
            "## Agenda\n\n* Topic 1\n* Topic 2\n* Your talk here?\n\n"
            "## Share your story\n\nReply with a talk title and abstract for review.\n\n"
            "## RSVP\n\n"
            "**[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/london-feb-2027/)**\n"
        )
        create_event.validate_forum_event_content(
            forum_post,
            event_name="Ansible London: Feb 2027",
            pretix_url="https://rsvp.ansible.com/ansible-meetups/london-feb-2027/",
        )
        output = capsys.readouterr().out
        assert "Agenda" not in output
        assert "[PASS] Call for proposals" in output
        assert "[PASS] RSVP: matches the URL in hidden metadata" in output

    def test_luma_events_stay_private_until_human_release_and_registration_stays_closed(self):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london/123",
            raw="<!-- meetup-event-meta:v1 {} -->",
            start_at=sync_luma.datetime(2027, 3, 12, 18, 0, tzinfo=sync_luma.ZoneInfo("Europe/London")),
            end_at=sync_luma.datetime(2027, 3, 12, 21, 0, tzinfo=sync_luma.ZoneInfo("Europe/London")),
            timezone="Europe/London",
            location="Community Hall",
            recurring=False,
            can_edit=True,
            pretix_url="https://rsvp.ansible.com/ansible-meetups/london-mar-2027/",
            source_managed=True,
            forum_is_public=False,
        )
        payload = sync_luma._create_payload(event)
        assert payload["visibility"] == "private"
        assert payload["registration_open"] is False
        assert "is_visible" not in payload

        event.forum_is_public = True
        payload = sync_luma._create_payload(event)
        assert payload["visibility"] == "private"
        assert payload["registration_open"] is False
        assert payload["theme"] == "standard"
        assert payload["tint_color"] == "#5bbdbf"
        assert payload["cover_url"] == "https://images.lumacdn.com/uploads/hs/5de7e060-4fad-4529-9019-880dedf2c76c.png"
        assert payload["show_guest_list"] is False
        assert payload["feedback_email"] == {"enabled": False}

    def test_private_forum_topic_is_skipped_by_general_sync(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 123
        topic = {
            "id": topic_id,
            "title": "Ansible Meetup in London",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00" '
            'timezone="Europe/London"]\n[/event]\n\n## Ansible Meetup in London\n\nAgenda\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/london-mar-2027/)\n"
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))
        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", Mock(return_value=False))

        candidates = sync_luma.build_candidates(
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
        )

        assert len(candidates) == 1
        assert candidates[0].action == "skip"
        assert candidates[0].reason == "Forum topic is not publicly readable yet"

    def test_explicit_private_topic_provisioning_creates_private_luma_event(self, monkeypatch):
        from tools.events import sync_luma

        topic_id = 123
        topic = {
            "id": topic_id,
            "title": "Ansible Meetup in London",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        raw = (
            '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00" '
            'timezone="Europe/London"]\n[/event]\n\n## Ansible Meetup in London\n\nAgenda\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/london-mar-2027/)\n"
        )
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[]))
        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", Mock(return_value=False))

        candidates = sync_luma.build_candidates(
            selected_topic_ids={topic_id},
            selected_topics={topic_id: topic},
            allow_private_forum_topics=True,
        )

        assert len(candidates) == 1
        assert candidates[0].action == "create"
        payload = sync_luma._create_payload(candidates[0])
        assert payload["visibility"] == "private"
        assert payload["registration_open"] is False

    @pytest.mark.parametrize("existing_visibility", ["private", "public"])
    def test_sync_preserves_human_luma_visibility_without_opening_registration(self, monkeypatch, existing_visibility):
        from tools.events import sync_luma

        topic_id = 123
        luma_url = "https://luma.com/london-meetup"
        raw = (
            '[event start="2026-10-17T18:00:00" end="2026-10-17T21:00:00" '
            'timezone="Europe/London"]\n[/event]\n\n## Ansible Meetup in London\n\nAgenda\n\n'
            "[RSVP via Pretix](https://rsvp.ansible.com/ansible-meetups/london-oct-2026/)\n\n"
            f"{sync_luma.FOOTER_START}\n\nAlso listed on Luma: [View the event]({luma_url}?utm_source=forum)\n\n"
            f"{sync_luma.FOOTER_END}"
        )
        topic = {
            "id": topic_id,
            "title": "Ansible Meetup in London",
            "tags": ["meetup"],
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "can_edit": True}]},
        }
        source_event = sync_luma._topic_event(topic, topic, raw)
        assert source_event is not None
        source_event.forum_is_public = existing_visibility == "public"
        existing_details = sync_luma._create_payload(source_event)
        existing_details["visibility"] = existing_visibility
        existing_details["tint_color"] = "#000000"
        existing_details.update({"api_id": "evt-123", "slug": "london-meetup", "access": "manage"})
        monkeypatch.setattr(sync_luma, "list_forum_topics", Mock(return_value=[topic]))
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock(return_value=topic))
        monkeypatch.setattr(sync_luma, "safe_discourse_text_req", Mock(return_value=raw))
        monkeypatch.setattr(sync_luma, "list_luma_events", Mock(return_value=[existing_details]))
        monkeypatch.setattr(sync_luma, "_luma_event_details", Mock(return_value=existing_details))
        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", Mock(return_value=True))

        candidates = sync_luma.build_candidates(
            now=sync_luma.datetime(2026, 9, 1, tzinfo=sync_luma.UTC),
        )

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate.outside_window is False
        assert candidate.action == "update"
        assert candidate.reason == "Luma fields differ: Tint"
        luma_request = Mock(return_value={})
        monkeypatch.setattr(sync_luma, "luma_req", luma_request)
        monkeypatch.setattr(sync_luma, "safe_discourse_req", Mock())
        monkeypatch.setattr(sync_luma, "_sync_luma_format_tags", Mock())

        sync_luma._apply_one(candidate)

        payload = luma_request.call_args.kwargs["payload"]
        assert "visibility" not in payload
        assert payload["registration_open"] is False

    def test_apply_aborts_if_forum_public_read_status_changed_after_plan(self, monkeypatch):
        from tools.events import sync_luma

        event = sync_luma.ForumEvent(
            topic_id=123,
            post_id=456,
            title="Ansible Meetup in London",
            event_type="meetup",
            url="https://forum.ansible.com/t/london-meetup/123",
            raw="Event details",
            start_at=sync_luma.datetime(2027, 3, 12, 18, 0, tzinfo=sync_luma.ZoneInfo("Europe/London")),
            end_at=None,
            timezone="Europe/London",
            location=None,
            recurring=False,
            can_edit=True,
            forum_is_public=False,
            action="create",
        )
        monkeypatch.setattr(sync_luma, "discourse_topic_is_public", Mock(return_value=True))
        luma_request = Mock()
        monkeypatch.setattr(sync_luma, "luma_req", luma_request)

        with pytest.raises(sync_luma.ApiError, match="public-read status changed after the plan"):
            sync_luma._apply_one(event)

        luma_request.assert_not_called()

    def test_load_forum_event_reads_metadata_without_requiring_a_category(self, monkeypatch):
        from tools.events import create_event

        raw = (
            '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00" '
            'timezone="Europe/London" name="Ansible Meetup in London"]\n[/event]\n'
            "\n## Ansible Meetup in London\n\n"
            "### RSVP\n\nPretix registration link will be added after review.\n\n"
            "### Agenda\n\nWelcome, two talks, and community networking.\n\n"
            "### Call for proposals\n\nReply with a talk title, short abstract, and one-line speaker bio.\n\n"
            + create_event.event_metadata(city="london", capacity=80, organiser="alice")
        )
        topic = {
            "id": 123,
            "slug": "london-meetup",
            "category_id": 999,
            "title": "Ansible Meetup in London",
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "username": "alice"}]},
        }
        group_checks = []

        def user_in_group(username, group_name):
            group_checks.append((username, group_name))
            return True

        monkeypatch.setattr(create_event, "discourse_user_in_group", user_in_group)
        monkeypatch.setattr(
            create_event,
            "discourse_req",
            lambda method, endpoint, **kwargs: topic if endpoint == "t/123.json" else raw,
        )

        source = create_event.load_forum_event("https://forum.ansible.com/t/london-meetup/123")
        assert source["topic_id"] == 123
        assert source["post_id"] == 456
        assert source["city"].slug == "london"
        assert source["capacity"] == 80
        assert source["name"] == "Ansible Meetup in London"
        assert group_checks == [
            ("alice", create_event.ALL_ORGANISERS_GROUP),
            ("alice", "meetup-organisers-london"),
        ]

    def test_load_forum_event_rejects_organizer_missing_city_group(self, monkeypatch, capsys):
        from tools.events import create_event

        raw = (
            '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00" '
            'timezone="Europe/London" name="Ansible Meetup in London"]\n[/event]\n'
            "\n## Ansible Meetup in London\n\n"
            "### RSVP\n\nPretix registration link will be added after review.\n\n"
            "### Agenda\n\nWelcome, two talks, and community networking.\n\n"
            "### Call for proposals\n\nReply with a talk title, short abstract, and one-line speaker bio.\n\n"
            + create_event.event_metadata(city="london", capacity=80, organiser="alice")
        )
        topic = {
            "id": 123,
            "slug": "london-meetup",
            "category_id": 999,
            "title": "Ansible Meetup in London",
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "username": "alice"}]},
        }

        def user_in_group(_username, group_name):
            return group_name == create_event.ALL_ORGANISERS_GROUP

        monkeypatch.setattr(create_event, "discourse_user_in_group", user_in_group)
        monkeypatch.setattr(
            create_event,
            "discourse_req",
            lambda method, endpoint, **kwargs: topic if endpoint == "t/123.json" else raw,
        )

        with pytest.raises(create_event.ApiError, match="City organizer group"):
            create_event.load_forum_event("https://forum.ansible.com/t/london-meetup/123")

        output = capsys.readouterr().out
        assert "[PASS] Organizer group: @alice belongs to meetup-all-organizers" in output
        assert "[FAIL] City organizer group" in output

    def test_load_forum_event_shows_got_and_expected_for_title_mismatch(self, monkeypatch, capsys):
        from tools.events import create_event

        raw = (
            '[event start="2027-03-12T18:00:00" end="2027-03-12T21:00:00" '
            'timezone="Europe/London" name="Ansible Meetup in London"]\n[/event]\n'
            "\n## Ansible Meetup in London\n\n"
            "### RSVP\n\nPretix registration link will be added after review.\n\n"
            "### Agenda\n\nAgenda to be confirmed.\n\n"
            "### Call for proposals\n\nReply with a talk title, short abstract, and one-line speaker bio.\n\n"
            + create_event.event_metadata(city="london", capacity=80, organiser="alice")
        )
        topic = {
            "id": 123,
            "slug": "london-meetup",
            "category_id": 999,
            "title": "Ansible London, 24 February 2027",
            "post_stream": {"posts": [{"id": 456, "post_number": 1, "username": "alice"}]},
        }
        monkeypatch.setattr(create_event, "discourse_user_in_group", lambda *_: True)
        monkeypatch.setattr(
            create_event,
            "discourse_req",
            lambda method, endpoint, **kwargs: topic if endpoint == "t/123.json" else raw,
        )

        with pytest.raises(create_event.ApiError, match="Forum topic title"):
            create_event.load_forum_event("https://forum.ansible.com/t/london-meetup/123")

        output = capsys.readouterr().out
        assert "[FAIL] Forum topic title: does not match the Event block name" in output
        assert 'Got: "Ansible London, 24 February 2027"' in output
        assert 'Expected: the Event block name "Ansible Meetup in London"' in output

    def test_draft_prints_raw_markdown_without_posting(self, monkeypatch, capsys):
        from argparse import Namespace

        from tools.events import create_event

        answers = iter(["", "", "", "Community Hall", "Welcome, talks, and networking", "Reply with a proposal"])
        monkeypatch.setattr(create_event, "input", lambda _prompt: next(answers), raising=False)
        monkeypatch.setattr(create_event.sys, "stdin", Mock(isatty=Mock(return_value=True)))
        monkeypatch.setattr(create_event, "discourse_req", Mock(side_effect=AssertionError("must not create")))
        create_event.draft_forum_post(
            Namespace(
                organiser="alice",
                city="London",
                date="2027-03-12T18:00",
                capacity=80,
                venue=None,
            )
        )
        output = capsys.readouterr().out
        assert "Raw Forum Markdown (not posted)" in output
        assert '[event start="2027-03-12T18:00:00"' in output
        assert '"city":"london"' in output
        assert "Welcome, talks, and networking" in output
        assert "### Share" not in output
        assert "Share on X" not in output
