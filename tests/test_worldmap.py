from __future__ import annotations

import json
import re
import datetime as dt
from pathlib import Path

import pytest

from tools.common.ansible_events_lib import (
    ApiError,
    DISCOURSE_PARENT_CATEGORY_ID,
    INVITE_API_USERNAME,
    WORLD_MAP_GROUP_NAME,
    WORLD_MAP_INVITE_DESCRIPTION_PREFIX,
    normalize_discourse_invite_url,
)
from tools.common.cities import ARCHIVED_CITIES, CITIES, CityInfo
from tools.website import generate_worldmap
from tools.website.generate_worldmap import MAP_MARKER_COLOR, OUTPUT, normalise_region, render_page

TEST_CITY = next(city for city in CITIES if city.slug == "london")
FIXED_NOW = dt.datetime(2026, 12, 6, tzinfo=dt.UTC)


def make_invite(city: CityInfo, invite_id: int, **changes: object) -> dict[str, object]:
    """Create a pending World Map invite fixture for one canonical city."""
    invite: dict[str, object] = {
        "id": invite_id,
        "description": f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{city.city}",
        "groups": [{"name": city.attendee_group}, {"name": WORLD_MAP_GROUP_NAME}],
        "expires_at": "2035-05-01T00:00:00Z",
        "max_redemptions_allowed": 5_000,
        "redemption_count": 4,
        "expired": False,
        "grants_admin": False,
        "grants_moderator": False,
        "link": f"/invites/worldmap-{city.slug}",
    }
    invite.update(changes)
    return invite


def pending_response(invites: list[dict[str, object]], count: int | None = None) -> dict[str, object]:
    """Create a complete pending invite response page."""
    return {
        "can_see_invite_details": True,
        "counts": {"pending": len(invites) if count is None else count},
        "invites": invites,
    }


@pytest.mark.parametrize(
    ("slug", "latitude_range", "longitude_range"),
    [
        ("mclean", (38.5, 39.5), (-78.0, -76.0)),
        ("pisa", (43.6, 43.8), (10.3, 10.5)),
        ("nova", (38.5, 39.3), (-77.6, -76.9)),
        ("sfbay", (36.7, 38.8), (-123.5, -121.3)),
    ],
)
def test_ambiguous_location_coordinates_are_in_the_expected_region(
    slug: str,
    latitude_range: tuple[float, float],
    longitude_range: tuple[float, float],
) -> None:
    city = next(city for city in CITIES + ARCHIVED_CITIES if city.slug == slug)
    assert city.latitude is not None and city.longitude is not None
    assert latitude_range[0] < city.latitude < latitude_range[1]
    assert longitude_range[0] < city.longitude < longitude_range[1]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Europe", "Europe, Middle East and Africa"),
        ("EMEA", "Europe, Middle East and Africa"),
        ("NA", "Americas"),
        ("LATAM", "Latin America"),
    ],
)
def test_normalise_region(source: str, expected: str) -> None:
    assert normalise_region(source) == expected


def test_rendered_page_uses_ansible_theme_and_map_controls() -> None:
    page = render_page(
        [
            {
                "slug": "london",
                "city": "<script>alert(1)</script>",
                "country": "UK",
                "region": "Europe",
                "timezone": "Europe/London",
                "lat": 51.5,
                "lon": -0.1,
                "invite_url": "https://forum.ansible.com/invites/worldmap-london",
                "about_topic_url": "https://forum.ansible.com/t/about-london/123",
            }
        ],
        "2026-11-06 10:00 UTC",
    )
    match = re.search(r'<script id="meetup-data" type="application/json">(.*?)</script>', page, re.S)
    assert match is not None
    data = json.loads(match.group(1))
    assert data["locations"][0]["city"] == "<script>alert(1)</script>"
    assert data["locations"][0]["timezone"] == "Europe/London"
    assert data["locations"][0]["invite_url"] == "https://forum.ansible.com/invites/worldmap-london"
    assert data["locations"][0]["about_topic_url"] == "https://forum.ansible.com/t/about-london/123"
    assert "generated_at" not in data
    assert r"\u003cscript\u003e" in match.group(1)
    assert "events" not in data
    assert "maplibre-gl@^5" in page
    assert "assets/stylesheets/ansible.css" in page
    assert "Red+Hat+Display" in page
    assert "#5bbdbf" in page
    assert MAP_MARKER_COLOR == "#5bbdbf"
    assert f"'circle-color': '{MAP_MARKER_COLOR}'" in page
    assert "new maplibregl.FullscreenControl()" in page
    assert "map.on('click', event =>" in page
    assert "async function expandCluster(event)" in page
    assert "await map.getSource('meetup-locations').getClusterExpansionZoom(feature.properties.cluster_id)" in page
    assert OUTPUT.name == "map.html"
    assert 'placeholder="Search city, country, or region"' in page
    assert "location.region" in page and "location.timezone" in page
    assert "timezone.textContent = formatTimezone(location.timezone)" in page
    assert "map.flyTo({center: [location.lon, location.lat], zoom: 8}" in page
    assert "scrollIntoView({block: 'nearest'" in page
    assert "value.normalize('NFD')" in page
    assert "location.slug" in page
    assert "function searchMatches(location, query)" in page
    assert "const regionHeading = document.createElement('h3');" in page
    assert "const heading = document.createElement('h4');" in page
    assert ".region summary h3 { display: inline; margin: 0; font-size: 1.25rem; line-height: 1.3; }" in page
    assert (
        ".country { margin: 12px 0 5px; color: var(--ink); "
        "font-size: 1.1rem; font-weight: 700; line-height: 1.35; }" in page
    )
    assert "#map-status.map-error" in page
    assert "WebGL may be disabled or unavailable in this browser." in page
    assert "function showMapFailure(message)" in page
    assert "button, .subscribe, .about-link" in page
    assert "button:hover, .subscribe:hover, .about-link:hover" in page
    assert "link.href = location.invite_url;" in page
    assert "link.href = location.about_topic_url;" in page
    assert "card.append(select, createJoinLink(location), createAboutLink(location));" in page
    assert "popup.append(city, country, createJoinLink(location), createAboutLink(location));" in page
    assert "link.setAttribute('aria-label', `Join the ${location.city} community`);" in page
    assert "link.rel = 'noopener noreferrer';" in page
    assert ".maplibregl-popup-content { color: var(--ink) !important; background: var(--surface) !important;" in page
    assert "America/Argentina/Buenos_Aires" not in page
    assert "https://luma.com/ansible-community" in page
    assert "https://luma.com/ansible-community?utm_source=worldmap" in page
    assert "https://forum.ansible.com/c/news/bullhorn/17" in page
    assert "https://forum.ansible.com/discourse-post-event/events.ics" in page
    assert ".discovery-grid { display: flex; flex-direction: column; gap: 20px; }" in page
    assert page.index('id="map"') < page.index('id="results-heading"')
    assert 'id="community-links-heading"' in page
    assert page.index('id="community-links-heading"') < page.index('id="map"')
    assert page.index("Explore the Ansible Meetup guide") < page.index("Subscribe to the Ansible Bullhorn")
    assert 'href="https://forum.ansible.com/c/events/8"' in page
    assert page.index("See all events") < page.index("Subscribe to the Ansible Bullhorn")
    assert 'href="https://docs.ansible.com/projects/meetup/"' in page
    assert 'Visit the <a href="https://docs.ansible.com/projects/meetup/">Ansible Meetup guide</a>' in page
    assert 'href="webcal://forum.ansible.com/discourse-post-event/events.ics"' in page
    assert "calendar.google.com/calendar/r?cid=https%3A%2F%2Fforum.ansible.com" in page
    assert "outlook.live.com/calendar/0/addfromweb?url=https%3A%2F%2Fforum.ansible.com" in page
    assert "Subscribe to all Forum events" in page
    assert "Subscribe to the Ansible Bullhorn" in page
    assert ">Follow on Luma</a>" in page
    assert page.count('class="subscribe"') >= 4
    assert 'target="_blank" rel="noopener noreferrer"' in page
    assert "The Ansible Community calendar shares some, but not all, Ansible events." in page
    assert "user_event_cities" not in page
    assert "Get event notices" not in page
    assert "Upcoming events" not in page
    assert "Location subscriptions are managed" not in page
    assert 'id="meetup-data"' in page
    assert "--surface: #202428" in page
    assert "prefers-color-scheme: dark" in page
    assert "https://tiles.openfreemap.org/styles/${isDark ? 'dark' : 'liberty'}" in page
    assert "colorScheme.addEventListener('change'" in page
    assert "map.setStyle(nextStyle, {diff: false})" in page
    assert "map.on('style.load', addMeetupLayers)" in page
    assert "if (typeof maplibregl === 'undefined')" in page
    assert "details.open = true" not in page
    assert (
        "The map could not start. WebGL may be disabled or unavailable in this browser. Try enabling WebGL or using "
        "another browser, then reload. You can still search or browse the locations below."
    ) in page
    assert "mapStyles.href = 'https://unpkg.com/maplibre-gl@^5/dist/maplibre-gl.css';" in page
    assert "mapStyles.addEventListener('load', startMap" in page
    assert "mapStyles.addEventListener('error'" in page
    assert '<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@^5/dist/maplibre-gl.css">' not in page
    assert (
        '<script id="maplibre-script" defer src="https://unpkg.com/maplibre-gl@^5/dist/maplibre-gl.js"></script>'
        in page
    )
    assert page.index("renderLocations();\nconst maplibreScript") < page.index(
        "maplibreScript.addEventListener('load', initializeMap"
    )
    assert "maplibreScript.addEventListener('error', initializeMap" in page
    assert "const source = map?.getSource('meetup-locations');" in page
    assert "tile.openstreetmap.org" not in page
    assert "OpenMapTiles" in page and "OpenStreetMap contributors" in page


def test_fetches_complete_paginated_pending_invites_for_every_active_city(monkeypatch: pytest.MonkeyPatch) -> None:
    invites = [make_invite(city, index + 1) for index, city in enumerate(CITIES)]
    invites.extend(
        [
            {
                "id": len(invites) + 1,
                "description": f"Join Ansible {TEST_CITY.city}",
            },
            {
                "id": len(invites) + 2,
                "description": f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{TEST_CITY.city} (old)",
            },
        ]
    )
    split = len(invites) // 2
    calls: list[tuple[str, str | None, int]] = []

    def get_page(endpoint: str, *, run_as: str | None = None, offset: int = 0) -> dict[str, object]:
        calls.append((endpoint, run_as, offset))
        rows = invites[:split] if offset == 0 else invites[split:]
        return pending_response(rows, len(invites))

    monkeypatch.setattr(generate_worldmap, "discourse_get_json", get_page)

    urls = generate_worldmap.fetch_world_map_invite_urls(CITIES, now=FIXED_NOW)

    assert len(urls) == len(CITIES)
    assert urls[TEST_CITY.slug] == f"https://forum.ansible.com/invites/worldmap-{TEST_CITY.slug}"
    assert calls == [
        (f"u/{INVITE_API_USERNAME}/invited/pending.json", INVITE_API_USERNAME, 0),
        (f"u/{INVITE_API_USERNAME}/invited/pending.json", INVITE_API_USERNAME, split),
    ]


def test_fetches_city_about_topic_url_from_category_under_events(monkeypatch: pytest.MonkeyPatch) -> None:
    categories = [
        {"id": DISCOURSE_PARENT_CATEGORY_ID, "name": "Events", "parent_category_id": None},
        {
            "id": 123,
            "name": TEST_CITY.city,
            "parent_category_id": DISCOURSE_PARENT_CATEGORY_ID,
            "topic_url": "/t/about-london/123",
        },
        {
            "id": 456,
            "name": "Other category",
            "parent_category_id": 999,
            "topic_url": "https://forum.ansible.com/t/other/456",
        },
    ]
    calls: list[tuple[int | None, bool]] = []

    def get_categories(*, root_id: int | None = None, include_response_body: bool = True) -> list[dict[str, object]]:
        calls.append((root_id, include_response_body))
        return categories

    monkeypatch.setattr(generate_worldmap, "discourse_categories", get_categories)

    urls = generate_worldmap.fetch_city_about_topic_urls((TEST_CITY,))

    assert urls == {TEST_CITY.slug: "https://forum.ansible.com/t/about-london/123"}
    assert calls == [(DISCOURSE_PARENT_CATEGORY_ID, False)]


@pytest.mark.parametrize(
    ("categories", "message"),
    [
        ([], "expected exactly one Forum category"),
        (
            [
                {
                    "id": 123,
                    "name": TEST_CITY.city,
                    "parent_category_id": DISCOURSE_PARENT_CATEGORY_ID,
                    "topic_url": "/t/about-london/123",
                },
                {
                    "id": 124,
                    "name": TEST_CITY.city,
                    "parent_category_id": DISCOURSE_PARENT_CATEGORY_ID,
                    "topic_url": "/t/about-london/124",
                },
            ],
            "expected exactly one Forum category",
        ),
        (
            [
                {
                    "id": 123,
                    "name": TEST_CITY.city,
                    "parent_category_id": DISCOURSE_PARENT_CATEGORY_ID,
                }
            ],
            "missing its About topic URL",
        ),
        (
            [
                {
                    "id": 123,
                    "name": TEST_CITY.city,
                    "parent_category_id": DISCOURSE_PARENT_CATEGORY_ID,
                    "topic_url": "https://evil.example/t/about-london/123",
                }
            ],
            "Discourse URL is outside the configured Forum origin",
        ),
    ],
)
def test_rejects_missing_duplicate_or_unsafe_city_about_topics(
    monkeypatch: pytest.MonkeyPatch, categories: list[dict[str, object]], message: str
) -> None:
    monkeypatch.setattr(generate_worldmap, "discourse_categories", lambda **_kwargs: categories)

    with pytest.raises(RuntimeError, match=message) as error:
        generate_worldmap.fetch_city_about_topic_urls((TEST_CITY,))
    assert error.type.__name__ == "ApiError"


@pytest.mark.parametrize("duplicate", [False, True])
def test_requires_exactly_one_pending_invite_per_city(monkeypatch: pytest.MonkeyPatch, duplicate: bool) -> None:
    rows = [make_invite(TEST_CITY, 1), make_invite(TEST_CITY, 2)] if duplicate else []
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_get_json",
        lambda *_args, **_kwargs: pending_response(rows),
    )

    with pytest.raises(ApiError, match=f"City {TEST_CITY.city}: expected exactly one pending World Map invite"):
        generate_worldmap.fetch_world_map_invite_urls((TEST_CITY,), now=FIXED_NOW)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"groups": [{"name": TEST_CITY.attendee_group}]}, "unexpected group grants"),
        (
            {"groups": [{"name": TEST_CITY.attendee_group}, {"name": TEST_CITY.attendee_group}]},
            "unexpected group grants",
        ),
        ({"grants_admin": True}, "unexpected staff-role grants"),
        ({"grants_moderator": True}, "unexpected staff-role grants"),
        ({"expires_at": "not-a-date"}, "no valid future expiry"),
        ({"expires_at": "2020-01-01T00:00:00Z"}, "no valid future expiry"),
        ({"expired": True}, "no valid future expiry"),
        ({"max_redemptions_allowed": 0}, "no valid remaining uses"),
        ({"redemption_count": 5_000}, "no valid remaining uses"),
        ({"redemption_count": True}, "no valid remaining uses"),
        ({"link": "https://evil.example/invites/key"}, "URL is invalid"),
        ({"link": "/users/key"}, "URL is invalid"),
        ({"email": "person@example.com"}, "not a reusable link"),
    ],
)
def test_rejects_misconfigured_city_invites(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, object], message: str
) -> None:
    invite = make_invite(TEST_CITY, 1, **changes)
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_get_json",
        lambda *_args, **_kwargs: pending_response([invite]),
    )

    with pytest.raises(ApiError, match=f"City {TEST_CITY.city}:.*{message}"):
        generate_worldmap.fetch_world_map_invite_urls((TEST_CITY,), now=FIXED_NOW)


@pytest.mark.parametrize(
    ("response", "message"),
    [
        ({"can_see_invite_details": False, "counts": {"pending": 0}, "invites": []}, "did not allow access"),
        ({"can_see_invite_details": True, "counts": {}, "invites": []}, "invalid count"),
        ({"can_see_invite_details": True, "counts": {"pending": True}, "invites": []}, "invalid count"),
        ({"can_see_invite_details": True, "counts": {"pending": 1}, "invites": "bad"}, "valid invites list"),
        (
            {"can_see_invite_details": True, "counts": {"pending": 1}, "invites": [{"id": True}]},
            "invalid invite ID",
        ),
    ],
)
def test_rejects_incomplete_or_malformed_api_responses(
    monkeypatch: pytest.MonkeyPatch, response: dict[str, object], message: str
) -> None:
    monkeypatch.setattr(generate_worldmap, "discourse_get_json", lambda *_args, **_kwargs: response)

    with pytest.raises(ApiError, match=message):
        generate_worldmap.fetch_world_map_invite_urls((TEST_CITY,), now=FIXED_NOW)


def test_rejects_overlapping_pages_and_count_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    invite = make_invite(TEST_CITY, 1)
    responses = {
        0: pending_response([invite], 2),
        1: pending_response([invite], 2),
    }
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_get_json",
        lambda _endpoint, *, offset, **_kwargs: responses[offset],
    )
    with pytest.raises(ApiError, match="pages overlap"):
        generate_worldmap.fetch_world_map_invite_urls((TEST_CITY,), now=FIXED_NOW)

    responses[1] = pending_response([make_invite(TEST_CITY, 2)], 3)
    with pytest.raises(ApiError, match="count changed during pagination"):
        generate_worldmap.fetch_world_map_invite_urls((TEST_CITY,), now=FIXED_NOW)


def test_failed_generation_keeps_previous_page_unchanged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    destination = tmp_path / "map.html"
    destination.write_text("existing page", encoding="utf-8")
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_get_json",
        lambda *_args, **_kwargs: pending_response([]),
    )

    with pytest.raises(ApiError, match=f"City {TEST_CITY.city}: expected exactly one"):
        generate_worldmap.generate_page(destination, cities=(TEST_CITY,))

    assert destination.read_text(encoding="utf-8") == "existing page"


def test_failed_about_topic_lookup_keeps_previous_page_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / "map.html"
    destination.write_text("existing page", encoding="utf-8")
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_get_json",
        lambda *_args, **_kwargs: pending_response([make_invite(TEST_CITY, 1)]),
    )
    monkeypatch.setattr(generate_worldmap, "discourse_categories", lambda **_kwargs: [])

    with pytest.raises(ApiError, match=f"City {TEST_CITY.city}: expected exactly one Forum category"):
        generate_worldmap.generate_page(destination, cities=(TEST_CITY,))

    assert destination.read_text(encoding="utf-8") == "existing page"


def test_invite_url_is_shared_by_directory_and_popup_without_exposing_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    invite = make_invite(TEST_CITY, 1, api_key="forum-api-secret")
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_get_json",
        lambda *_args, **_kwargs: pending_response([invite]),
    )
    monkeypatch.setattr(
        generate_worldmap,
        "discourse_categories",
        lambda **_kwargs: [
            {
                "id": 123,
                "name": TEST_CITY.city,
                "parent_category_id": DISCOURSE_PARENT_CATEGORY_ID,
                "topic_url": f"/t/about-{TEST_CITY.slug}/123",
            }
        ],
    )
    destination = tmp_path / "map.html"

    generate_worldmap.generate_page(destination, cities=(TEST_CITY,))

    page = destination.read_text(encoding="utf-8")
    match = re.search(r'<script id="meetup-data" type="application/json">(.*?)</script>', page, re.S)
    assert match is not None
    data = json.loads(match.group(1))
    assert data["locations"][0]["invite_url"] == normalize_discourse_invite_url(invite["link"])
    assert data["locations"][0]["about_topic_url"] == f"https://forum.ansible.com/t/about-{TEST_CITY.slug}/123"
    assert "forum-api-secret" not in page
    assert "forum-api-secret" not in caplog.text
    assert "link.href = location.invite_url;" in page
    assert "link.href = location.about_topic_url;" in page
    assert "card.append(select, createJoinLink(location), createAboutLink(location));" in page
    assert "popup.append(city, country, createJoinLink(location), createAboutLink(location));" in page
    assert "link.target = '_blank';" in page
    assert "link.rel = 'noopener noreferrer';" in page
    assert "Join the ${location.city} community" in page
    assert "Suggest a talk or offer to help" in page
    assert ".subscribe, .about-link { white-space: normal; }" in page
    assert (
        "link.setAttribute('aria-label', `Suggest a talk or offer to help in the ${location.city} community`);" in page
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/invites/valid_key-1", "https://forum.ansible.com/invites/valid_key-1"),
        ("/invites/valid_key-1/", "https://forum.ansible.com/invites/valid_key-1/"),
        ("invites/valid_key-1", "https://forum.ansible.com/invites/valid_key-1"),
        (
            "https://forum.ansible.com/invites/valid_key-1",
            "https://forum.ansible.com/invites/valid_key-1",
        ),
        ("https://evil.example/invites/key", None),
        ("//evil.example/invites/key", None),
        ("https://forum.ansible.com/invites/key?api_key=secret", None),
        ("https://forum.ansible.com/invites//key", None),
        ("javascript:alert(1)", None),
        ("/users/key", None),
    ],
)
def test_normalizes_only_valid_forum_invite_urls(value: str, expected: str | None) -> None:
    assert normalize_discourse_invite_url(value) == expected
