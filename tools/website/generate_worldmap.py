#!/usr/bin/env python3
"""Generate the public Ansible meetup locations map."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "docs/map.html"
MAP_MARKER_COLOR = "#5bbdbf"
MAPLIBRE_VERSION = "^5"
MAPLIBRE_CSS_URL = f"https://unpkg.com/maplibre-gl@{MAPLIBRE_VERSION}/dist/maplibre-gl.css"
MAPLIBRE_JS_URL = f"https://unpkg.com/maplibre-gl@{MAPLIBRE_VERSION}/dist/maplibre-gl.js"
LOGGER = logging.getLogger(__name__)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.common.ansible_events_lib import (  # noqa: E402
    ApiError,
    DISCOURSE_PARENT_CATEGORY_ID,
    DISCOURSE_URL,
    INVITE_API_USERNAME,
    LUMA_CALENDAR_URL,
    WORLD_MAP_GROUP_NAME,
    WORLD_MAP_INVITE_DESCRIPTION_PREFIX,
    discourse_categories,
    normalize_discourse_invite_url,
    safe_discourse_url,
)
from tools.common.cities import CITIES, CityInfo  # noqa: E402
from tools.common.reporting import discourse_get_json, parse_utc_timestamp, response_records  # noqa: E402


def fetch_world_map_invite_urls(cities: Sequence[CityInfo], *, now: dt.datetime | None = None) -> dict[str, str]:
    """Fetch and validate the one pending World Map invite required for each active city."""
    expected_groups = {city: frozenset({city.attendee_group, WORLD_MAP_GROUP_NAME}) for city in cities}
    expected_titles = {f"{WORLD_MAP_INVITE_DESCRIPTION_PREFIX}{city.city}": city for city in cities}
    if len(expected_titles) != len(cities):
        raise ApiError("The active city registry contains duplicate World Map invite titles")

    endpoint = f"u/{INVITE_API_USERNAME}/invited/pending.json"
    offset = 0
    expected_count: int | None = None
    seen_ids: set[int] = set()
    matching_invites: dict[str, list[dict[str, Any]]] = {title: [] for title in expected_titles}
    while True:
        response = discourse_get_json(endpoint, run_as=INVITE_API_USERNAME, offset=offset)
        if response.get("error") or response.get("can_see_invite_details") is not True:
            raise ApiError("Discourse did not allow access to complete pending invite details")
        invites = response_records(response, "invites", endpoint)
        counts = response.get("counts")
        if not isinstance(counts, dict):
            raise ApiError("Discourse pending invite response is missing its count")
        page_count = counts.get("pending")
        if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 0:
            raise ApiError("Discourse pending invite response has an invalid count")
        if expected_count is not None and page_count != expected_count:
            raise ApiError("Discourse pending invite count changed during pagination; rerun generation")
        expected_count = page_count
        if offset + len(invites) > expected_count:
            raise ApiError("Discourse pending invite page exceeds its reported count")
        if not invites and offset < expected_count:
            raise ApiError("Discourse pending invite pagination ended before all records were read")

        for invite in invites:
            invite_id = invite.get("id")
            if not isinstance(invite_id, int) or isinstance(invite_id, bool) or invite_id < 1:
                raise ApiError("Discourse pending invite response contains an invalid invite ID")
            if invite_id in seen_ids:
                raise ApiError("Discourse pending invite pages overlap; rerun generation")
            seen_ids.add(invite_id)
            title = invite.get("description")
            if isinstance(title, str) and title in matching_invites:
                matching_invites[title].append(invite)

        offset += len(invites)
        if offset == expected_count:
            break

    if expected_count is None or offset != expected_count:
        raise ApiError(f"Discourse returned {offset} of {expected_count} pending invites")

    generated_at = now or dt.datetime.now(dt.UTC)
    if generated_at.tzinfo is None:
        generated_at = generated_at.replace(tzinfo=dt.UTC)
    generated_at = generated_at.astimezone(dt.UTC)

    invite_urls: dict[str, str] = {}
    for title, city in expected_titles.items():
        matches = matching_invites[title]
        if len(matches) != 1:
            raise ApiError(f"City {city.city}: expected exactly one pending World Map invite, found {len(matches)}")
        invite = matches[0]
        if invite.get("email") or invite.get("domain"):
            raise ApiError(f"City {city.city}: World Map invite is not a reusable link")

        raw_groups = invite.get("groups")
        if not isinstance(raw_groups, list):
            raise ApiError(f"City {city.city}: World Map invite is missing its group list")
        group_names: list[str] = []
        for group in raw_groups:
            name = group.get("name") if isinstance(group, dict) else group
            if not isinstance(name, str) or not name:
                raise ApiError(f"City {city.city}: World Map invite contains an invalid group")
            group_names.append(name)
        if len(group_names) != len(set(group_names)) or frozenset(group_names) != expected_groups[city]:
            raise ApiError(f"City {city.city}: World Map invite has unexpected group grants")
        if invite.get("grants_admin") is not False or invite.get("grants_moderator") is not False:
            raise ApiError(f"City {city.city}: World Map invite has unexpected staff-role grants")

        expires_at = parse_utc_timestamp(invite.get("expires_at"))
        if expires_at is None or expires_at <= generated_at or invite.get("expired") is True:
            raise ApiError(f"City {city.city}: World Map invite has no valid future expiry")
        max_uses = invite.get("max_redemptions_allowed")
        used = invite.get("redemption_count")
        if (
            not isinstance(max_uses, int)
            or isinstance(max_uses, bool)
            or max_uses < 1
            or not isinstance(used, int)
            or isinstance(used, bool)
            or used < 0
            or used >= max_uses
        ):
            raise ApiError(f"City {city.city}: World Map invite has no valid remaining uses")

        invite_url = normalize_discourse_invite_url(invite.get("link"))
        if invite_url is None:
            raise ApiError(f"City {city.city}: World Map invite URL is invalid or outside the Forum invite path")
        invite_urls[city.slug] = invite_url

    return invite_urls


def fetch_city_about_topic_urls(cities: Sequence[CityInfo]) -> dict[str, str]:
    """Fetch the public About topic URL for each direct city child of Events."""
    categories = discourse_categories(root_id=DISCOURSE_PARENT_CATEGORY_ID, include_response_body=False)
    about_topic_urls: dict[str, str] = {}
    for city in cities:
        matches = [
            category
            for category in categories
            if category.get("parent_category_id") == DISCOURSE_PARENT_CATEGORY_ID
            and isinstance(category.get("name"), str)
            and category["name"].casefold() == city.city.casefold()
        ]
        if len(matches) != 1:
            raise ApiError(f"City {city.city}: expected exactly one Forum category under Events, found {len(matches)}")
        topic_url = matches[0].get("topic_url")
        if not isinstance(topic_url, str) or not topic_url.strip():
            raise ApiError(f"City {city.city}: Forum category is missing its About topic URL")
        about_topic_urls[city.slug] = safe_discourse_url(topic_url)
    return about_topic_urls


def write_page_atomically(output: Path, page: str) -> None:
    """Replace generated HTML only after a complete page has been written."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, prefix=f".{output.name}.", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(page)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, output)
    except OSError:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise


def generate_page(output: Path, *, cities: Sequence[CityInfo] = CITIES) -> int:
    """Validate invites, render the map, then replace the output file."""
    invite_urls = fetch_world_map_invite_urls(cities)
    about_topic_urls = fetch_city_about_topic_urls(cities)
    locations = [
        {
            "slug": city.slug,
            "city": city.city,
            "country": city.country,
            "region": normalise_region(city.region),
            "timezone": city.timezone,
            "lat": city.latitude,
            "lon": city.longitude,
            "invite_url": invite_urls[city.slug],
            "about_topic_url": about_topic_urls[city.slug],
        }
        for city in cities
    ]
    generated_at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")
    write_page_atomically(output, render_page(locations, generated_at))
    return len(locations)


def normalise_region(region: str) -> str:
    """Map historical registry labels onto current broad regions."""
    return {
        "APAC": "Asia Pacific",
        "EMEA": "Europe, Middle East and Africa",
        "Europe": "Europe, Middle East and Africa",
        "LATAM": "Latin America",
        "NA": "Americas",
    }.get(region, region)


def render_page(locations: list[dict[str, object]], generated_at: str) -> str:
    """Render a self-contained interactive meetup-location map and directory."""
    payload = json.dumps({"locations": locations}, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    safe_json = payload
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Ansible Meetup locations</title>
<link rel="icon" type="image/png" href="https://raw.githubusercontent.com/ansible/logos/refs/heads/main/community-marks/Ansible-Community-Mark-Pool.png">
<link rel="stylesheet" href="https://fonts.googleapis.com/css?family=Red+Hat+Display:300,300i,400,400i,700,700i%7CRed+Hat+Mono:400,400i,700,700i&display=fallback">
<link rel="stylesheet" href="assets/stylesheets/ansible.css">
<style>
:root {{
  color-scheme: light dark;
  --brand: {MAP_MARKER_COLOR};
  --ink: #000000de;
  --muted: #52606d;
  --line: #d7dde2;
  --surface: #fff;
  --link: #2980b9;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; color: var(--ink); font: 16px/1.55 "Red Hat Display", -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif; background: var(--surface); }}
main {{ max-width: 1440px; margin: auto; padding: 24px clamp(16px, 3vw, 40px) 48px; }}
h1 {{ font-size: clamp(2rem, 3vw, 2.7rem); line-height: 1.15; margin: .3em 0; }}
h2 {{ font-size: 1.55rem; margin: 1.4em 0 .5em; }}
p {{ color: var(--muted); }}
a {{ color: var(--link); }}
.subtle {{ font-size: .86rem; }}
.intro {{ max-width: 850px; margin-bottom: 1.25rem; }}
.controls {{ display: flex; gap: 10px; flex-wrap: wrap; margin: 18px 0; }}
input, select {{ font: inherit; padding: 10px 12px; border: 1px solid #9aa4ae; border-radius: 4px; color: var(--ink); background: var(--surface); }}
input {{ min-width: 230px; flex: 1; }}
button, .subscribe, .about-link {{ font: inherit; display: inline-block; padding: 7px 11px; border-radius: 4px; border: 1px solid var(--brand); background: color-mix(in srgb, var(--brand) 12%, var(--surface)); color: var(--ink); text-decoration: none; cursor: pointer; white-space: nowrap; }}
button:hover, .subscribe:hover, .about-link:hover {{ background: color-mix(in srgb, var(--brand) 24%, var(--surface)); }}
button:focus-visible, a:focus-visible, input:focus-visible, select:focus-visible {{ outline: 3px solid var(--link); outline-offset: 2px; }}
.controls label {{ display: flex; align-items: center; gap: 8px; }}
.discovery-grid {{ display: flex; flex-direction: column; gap: 20px; }}
.results-panel, .map-panel {{ min-width: 0; }}
.results-panel h2 {{ margin-top: 0; }}
#results {{ max-height: min(72vh, 780px); overflow: auto; border: 1px solid var(--line); border-radius: 4px; padding: 8px 12px; }}
.region {{ border-bottom: 1px solid var(--line); padding: 8px 0; }}
.region:last-child {{ border-bottom: 0; }}
.region summary {{ cursor: pointer; }}
.region summary h3 {{ display: inline; margin: 0; font-size: 1.25rem; line-height: 1.3; }}
.country {{ margin: 12px 0 5px; color: var(--ink); font-size: 1.1rem; font-weight: 700; line-height: 1.35; }}
.location-list {{ display: grid; gap: 7px; }}
.location {{ display: flex; align-items: center; gap: 10px; width: 100%; min-height: 62px; padding: 8px; border: 1px solid var(--line); border-radius: 4px; background: var(--surface); }}
.location.is-selected {{ border-color: var(--brand); box-shadow: 0 0 0 2px color-mix(in srgb, var(--brand) 28%, transparent); }}
.location-select {{ flex: 1; min-width: 0; padding: 3px; border: 0; background: transparent; text-align: left; white-space: normal; }}
.location-select:hover {{ background: transparent; }}
.location-select strong, .location-select span, .location-select small {{ display: block; }}
.location-select strong {{ font-size: 1rem; }}
.location-select span {{ color: var(--muted); }}
.location-select small {{ color: var(--muted); font-family: "Red Hat Mono", monospace; font-size: .78rem; }}
.subscribe, .about-link {{ font-size: .8rem; padding: 6px 8px; }}
.about-link {{ margin-left: 6px; }}
.community-links {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr)); gap: 12px; margin: 24px 0; }}
.community-link {{ min-width: 0; padding: 16px; border: 1px solid var(--line); border-radius: 6px; background: color-mix(in srgb, var(--surface) 96%, var(--brand)); }}
.community-link p {{ margin: 8px 0 0; font-size: .9rem; }}
.community-link code {{ overflow-wrap: anywhere; }}
#map {{ height: min(72vh, 780px); min-height: 430px; border: 1px solid var(--line); border-radius: 4px; z-index: 0; }}
.map-panel h2 {{ margin-top: 0; }}
.map-note {{ font-size: .85rem; margin: .45em 0; }}
#map-status.map-error {{ display: block; margin: 0 0 .65rem; padding: .75rem 1rem; border: 1px solid var(--line); border-left: .3rem solid var(--brand); border-radius: 4px; background: color-mix(in srgb, var(--surface) 92%, var(--brand)); color: var(--ink); font-size: 1rem; font-weight: 600; line-height: 1.5; }}
.marker-count {{ font-weight: 700; align-self: center; }}
.maplibregl-popup-content {{ color: var(--ink) !important; background: var(--surface) !important; font: inherit; }}
.maplibregl-popup-content .subscribe, .maplibregl-popup-content .about-link {{ display: inline-block; margin-top: 8px; }}
.maplibregl-popup-close-button {{ color: var(--ink); background: transparent; font-size: 1.25rem; }}
.maplibregl-popup-close-button:hover {{ background: transparent; }}
.maplibregl-popup-anchor-bottom .maplibregl-popup-tip {{ border-top-color: var(--surface); }}
.maplibregl-popup-anchor-top .maplibregl-popup-tip {{ border-bottom-color: var(--surface); }}
.maplibregl-popup-anchor-left .maplibregl-popup-tip {{ border-right-color: var(--surface); }}
.maplibregl-popup-anchor-right .maplibregl-popup-tip {{ border-left-color: var(--surface); }}
.maplibregl-ctrl-group {{ border-radius: 4px !important; background: var(--surface) !important; border: 1px solid var(--line) !important; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --ink: #f1f3f4; --muted: #c4c9ce; --line: #4b5258; --surface: #202428; --link: #8ab4f8; }}
  .maplibregl-ctrl button {{ filter: invert(1); }}
}}
@media (max-width: 760px) {{
  #results {{ max-height: none; }}
  #map {{ height: 62vh; min-height: 340px; }}
}}
@media (max-width: 480px) {{
  .controls {{ display: grid; }}
  .controls input {{ min-width: 0; }}
  .location {{ align-items: flex-start; }}
  .subscribe, .about-link {{ white-space: normal; }}
}}
</style>
</head>
<body>
<main>
  <section aria-labelledby="community-links-heading">
    <h2 id="community-links-heading">Stay connected</h2>
    <div class="community-links">
      <article class="community-link">
        <a class="subscribe" href="https://docs.ansible.com/projects/meetup/" target="_blank" rel="noopener noreferrer">Explore the Ansible Meetup guide</a>
        <p>Find events, learn what to expect, and discover ways to take part.</p>
      </article>
      <article class="community-link">
        <a class="subscribe" href="https://forum.ansible.com/c/events/8" target="_blank" rel="noopener noreferrer">See all events</a>
        <p>Browse upcoming and past meetups in the Forum Events category.</p>
      </article>
      <article class="community-link">
        <a class="subscribe" href="https://forum.ansible.com/c/news/bullhorn/17" target="_blank" rel="noopener noreferrer">Subscribe to the Ansible Bullhorn</a>
        <p>Open the Bullhorn category, select the bell, then choose Watching.</p>
      </article>
      <article class="community-link">
        <a class="subscribe" href="{LUMA_CALENDAR_URL}?utm_source=worldmap" target="_blank" rel="noopener noreferrer"><svg aria-hidden="true" focusable="false" width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M19 4h-1V2h-2v2H8V2H6v2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 16H5V10h14v10zm0-12H5V6h14v2z"/></svg>Follow on Luma</a>
        <p>The Ansible Community calendar shares some, but not all, Ansible events.</p>
      </article>
      <article class="community-link">
        <strong>Subscribe to all Forum events</strong>
        <p>Choose your calendar to subscribe and receive updates:</p>
        <p><a href="webcal://forum.ansible.com/discourse-post-event/events.ics">Apple Calendar / Outlook</a> |
          <a href="https://calendar.google.com/calendar/r?cid=https%3A%2F%2Fforum.ansible.com%2Fdiscourse-post-event%2Fevents.ics" target="_blank" rel="noopener noreferrer">Google Calendar</a> |
          <a href="https://outlook.live.com/calendar/0/addfromweb?url=https%3A%2F%2Fforum.ansible.com%2Fdiscourse-post-event%2Fevents.ics&amp;name=Ansible%20Events" target="_blank" rel="noopener noreferrer">Outlook.com</a>
        </p>
        <p>For other calendar apps, add this feed by URL: <code>https://forum.ansible.com/discourse-post-event/events.ics</code></p>
      </article>
    </div>
  </section>
  <h1>Find your local Ansible meetup</h1>
  <p class="intro">Search by city, country, or region to find a nearby Ansible meetup. Choose a location to see it on the map.</p>
  <div class="controls">
    <input id="search" type="search" placeholder="Search city, country, or region" aria-label="Search city, country, or region">
    <label>Browse by region
      <select id="region-filter" aria-label="Browse by region"><option value="">All regions</option></select>
    </label>
    <span id="location-count" class="marker-count" aria-live="polite"></span>
  </div>
  <div class="discovery-grid">
    <section class="map-panel" aria-labelledby="map-heading">
      <h2 id="map-heading">Meetup map</h2>
      <div id="map" role="application" aria-label="Interactive map of Ansible meetup locations"></div>
      <p class="map-note"><span id="map-status" aria-live="polite">Loading interactive map…</span> Map style <a href="https://openfreemap.org/">OpenFreeMap</a> © <a href="https://openmaptiles.org/">OpenMapTiles</a>; data © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>.</p>
    </section>
    <section class="results-panel" aria-labelledby="results-heading">
      <h2 id="results-heading">Meetup locations</h2>
      <div id="results" aria-live="polite"></div>
    </section>
  </div>

  <p class="subtle">Page data generated {html.escape(generated_at)}. Visit the <a href="https://docs.ansible.com/projects/meetup/">Ansible Meetup guide</a> for help and ways to take part.</p>
</main>
<script id="meetup-data" type="application/json">{safe_json}</script>
<script id="maplibre-script" defer src="{MAPLIBRE_JS_URL}"></script>
<script>
const locations = JSON.parse(document.getElementById('meetup-data').textContent).locations;
const regions = [...new Set(locations.map(location => location.region))].sort();
const styleFor = isDark => `https://tiles.openfreemap.org/styles/${{isDark ? 'dark' : 'liberty'}}`;
let activeStyle = null;
let colorScheme = null;
let map = null;
const regionSelect = document.getElementById('region-filter');
const searchInput = document.getElementById('search');
const results = document.getElementById('results');
let selectedSlug = null;
let mapReady = false;
let initialViewSet = false;
regions.forEach(region => {{
  const option = document.createElement('option');
  option.value = region;
  option.textContent = region;
  regionSelect.append(option);
}});
function normaliseSearch(value) {{
  return value.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLocaleLowerCase();
}}
function searchMatches(location, query) {{
  if (!query) return true;
  const fields = [location.city, location.slug, location.country, location.region, location.timezone]
    .map(normaliseSearch);
  const compactQuery = query.replace(/[^\\p{{L}}\\p{{N}}]/gu, '');
  if (!compactQuery) return false;
  return fields.some(field => field.includes(query) || field.replace(/[^\\p{{L}}\\p{{N}}]/gu, '').includes(compactQuery));
}}
function formatTimezone(timezone) {{
  const now = new Date();
  const name = new Intl.DateTimeFormat(undefined, {{timeZone: timezone, timeZoneName: 'longGeneric'}})
    .formatToParts(now).find(part => part.type === 'timeZoneName')?.value;
  const offset = new Intl.DateTimeFormat(undefined, {{timeZone: timezone, timeZoneName: 'shortOffset'}})
    .formatToParts(now).find(part => part.type === 'timeZoneName')?.value.replace('GMT', 'UTC');
  return offset ? `${{name}} · ${{offset}}` : (name || timezone);
}}
function featureCollection(rows) {{
  return {{
    type: 'FeatureCollection',
    features: rows.map(location => ({{
      type: 'Feature',
      geometry: {{type: 'Point', coordinates: [location.lon, location.lat]}},
      properties: {{slug: location.slug, city: location.city, country: location.country, invite_url: location.invite_url, about_topic_url: location.about_topic_url, selected: location.slug === selectedSlug}}
    }}))
  }};
}}
function createJoinLink(location) {{
  const link = document.createElement('a');
  link.className = 'subscribe';
  link.href = location.invite_url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.setAttribute('aria-label', `Join the ${{location.city}} community`);
  link.textContent = `Join the ${{location.city}} community`;
  return link;
}}
function createAboutLink(location) {{
  const link = document.createElement('a');
  link.className = 'about-link';
  link.href = location.about_topic_url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.setAttribute('aria-label', `Suggest a talk or offer to help in the ${{location.city}} community`);
  link.textContent = 'Suggest a talk or offer to help';
  return link;
}}
function renderLocations() {{
  const query = normaliseSearch(searchInput.value.trim());
  const selectedRegion = regionSelect.value;
  const shown = locations.filter(location =>
    (!selectedRegion || location.region === selectedRegion) &&
    searchMatches(location, query)
  ).sort((first, second) => first.city.localeCompare(second.city));
  document.getElementById('location-count').textContent = `${{shown.length}} of ${{locations.length}} locations`;
  const source = map?.getSource('meetup-locations');
  if (source) source.setData(featureCollection(shown));
  if (mapReady) {{
    document.getElementById('map-status').textContent = `${{shown.length}} locations shown. Click a circle to zoom in, or a pin for details.`;
  }}

  results.replaceChildren();
  if (!shown.length) {{
    const empty = document.createElement('p');
    empty.textContent = 'No meetup locations match that search.';
    results.append(empty);
    return;
  }}
  regions.filter(region => !selectedRegion || region === selectedRegion).forEach(region => {{
    const regionRows = shown.filter(location => location.region === region);
    if (!regionRows.length) return;
    const details = document.createElement('details');
    details.className = 'region';
    const summary = document.createElement('summary');
    const regionHeading = document.createElement('h3');
    regionHeading.textContent = `${{region}} · ${{regionRows.length}} locations`;
    summary.append(regionHeading);
    details.append(summary);

    [...new Set(regionRows.map(location => location.country))].sort().forEach(country => {{
      const countryRows = regionRows
        .filter(location => location.country === country)
        .sort((first, second) => first.city.localeCompare(second.city));
      const heading = document.createElement('h4');
      heading.className = 'country';
      heading.textContent = `${{country}} · ${{countryRows.length}}`;
      details.append(heading);
      const grid = document.createElement('div');
      grid.className = 'location-list';
      countryRows.forEach(location => {{
        const card = document.createElement('article');
        card.className = `location${{location.slug === selectedSlug ? ' is-selected' : ''}}`;
        card.id = `location-${{location.slug}}`;
        const select = document.createElement('button');
        select.type = 'button';
        select.className = 'location-select';
        select.setAttribute('aria-pressed', String(location.slug === selectedSlug));
        const city = document.createElement('strong');
        city.textContent = location.city;
        const country = document.createElement('span');
        country.textContent = location.country;
        const timezone = document.createElement('small');
        timezone.textContent = formatTimezone(location.timezone);
        select.append(city, country, timezone);
        select.addEventListener('click', () => selectLocation(location.slug));
        card.append(select, createJoinLink(location), createAboutLink(location));
        grid.append(card);
      }});
      details.append(grid);
    }});
    results.append(details);
  }});
}}
function selectLocation(slug, fromMap = false) {{
  const location = locations.find(candidate => candidate.slug === slug);
  if (!location) return;
  selectedSlug = slug;
  renderLocations();
  if (mapReady && !fromMap) map.flyTo({{center: [location.lon, location.lat], zoom: 8}});
  requestAnimationFrame(() => document.getElementById(`location-${{slug}}`)?.scrollIntoView({{block: 'nearest', behavior: 'smooth'}}));
}}
async function expandCluster(event) {{
  const feature = event.features?.[0];
  if (!feature || !map) return;
  const zoom = await map.getSource('meetup-locations').getClusterExpansionZoom(feature.properties.cluster_id);
  map.easeTo({{center: feature.geometry.coordinates, zoom}});
}}
function addMeetupLayers() {{
  map.addSource('meetup-locations', {{
    type: 'geojson', data: featureCollection(locations), cluster: true, clusterMaxZoom: 5, clusterRadius: 48
  }});
  map.addLayer({{
    id: 'meetup-clusters', type: 'circle', source: 'meetup-locations', filter: ['has', 'point_count'],
    paint: {{'circle-color': '{MAP_MARKER_COLOR}', 'circle-radius': ['step', ['get', 'point_count'], 15, 10, 19, 50, 24], 'circle-stroke-width': 2, 'circle-stroke-color': '#fff'}}
  }});
  map.addLayer({{
    id: 'meetup-cluster-count', type: 'symbol', source: 'meetup-locations', filter: ['has', 'point_count'],
    layout: {{'text-field': ['get', 'point_count_abbreviated'], 'text-size': 12}},
    paint: {{'text-color': '#102326'}}
  }});
  map.addLayer({{
    id: 'meetup-points', type: 'circle', source: 'meetup-locations', filter: ['!', ['has', 'point_count']],
    paint: {{'circle-color': '{MAP_MARKER_COLOR}', 'circle-radius': ['case', ['get', 'selected'], 11, 7], 'circle-stroke-width': ['case', ['get', 'selected'], 3, 2], 'circle-stroke-color': '#fff'}}
  }});

  if (!initialViewSet) {{
    const bounds = new maplibregl.LngLatBounds();
    locations.forEach(location => bounds.extend([location.lon, location.lat]));
    map.fitBounds(bounds, {{padding: 24, maxZoom: 1.6, duration: 0}});
    initialViewSet = true;
    if (selectedSlug) {{
      const selected = locations.find(location => location.slug === selectedSlug);
      if (selected) map.flyTo({{center: [selected.lon, selected.lat], zoom: 8}});
    }}
  }}
  mapReady = true;
  renderLocations();
}}
function initializeMap() {{
  if (typeof maplibregl === 'undefined') {{
    showMapFailure('The map library could not load. Try reloading the page. You can still search or browse the locations below.');
    return;
  }}
  const mapStyles = document.createElement('link');
  mapStyles.rel = 'stylesheet';
  mapStyles.href = '{MAPLIBRE_CSS_URL}';
  mapStyles.addEventListener('load', startMap, {{once: true}});
  mapStyles.addEventListener('error', () => {{
    showMapFailure('The map styles could not load. Try reloading the page. You can still search or browse the locations below.');
  }}, {{once: true}});
  document.head.append(mapStyles);
}}
function showMapFailure(message) {{
  document.getElementById('map').hidden = true;
  const status = document.getElementById('map-status');
  status.classList.add('map-error');
  status.textContent = message;
}}
function startMap() {{
  try {{
    colorScheme = window.matchMedia('(prefers-color-scheme: dark)');
    activeStyle = styleFor(colorScheme.matches);
    map = new maplibregl.Map({{container: 'map', style: activeStyle, center: [0, 20], zoom: 1.2}});
    map.addControl(new maplibregl.NavigationControl(), 'top-right');
    map.addControl(new maplibregl.FullscreenControl(), 'top-right');
  }} catch (error) {{
    showMapFailure('The map could not start. WebGL may be disabled or unavailable in this browser. Try enabling WebGL or using another browser, then reload. You can still search or browse the locations below.');
    return;
  }}
  map.on('style.load', addMeetupLayers);
  map.on('error', () => {{
    if (!mapReady) showMapFailure('The map could not load. Check your connection and try reloading the page. You can still search or browse the locations below.');
  }});
  map.on('click', event => {{
    const layers = ['meetup-clusters', 'meetup-cluster-count', 'meetup-points'].filter(layer => map.getLayer(layer));
    if (!layers.length) return;
    const feature = map.queryRenderedFeatures(event.point, {{layers}})[0];
    if (!feature) return;
    if (feature.layer.id === 'meetup-clusters' || feature.layer.id === 'meetup-cluster-count') {{
      expandCluster({{features: [feature]}});
      return;
    }}
    const location = feature.properties;
    selectLocation(location.slug, true);
    const popup = document.createElement('div');
    const city = document.createElement('strong');
    city.textContent = location.city;
    const country = document.createElement('div');
    country.textContent = location.country;
    popup.append(city, country, createJoinLink(location), createAboutLink(location));
    new maplibregl.Popup({{offset: 12}}).setLngLat(feature.geometry.coordinates).setDOMContent(popup).addTo(map);
  }});
  map.on('mousemove', event => {{
    const layers = ['meetup-clusters', 'meetup-cluster-count', 'meetup-points'].filter(layer => map.getLayer(layer));
    if (!layers.length) return;
    map.getCanvas().style.cursor = map.queryRenderedFeatures(event.point, {{layers}}).length ? 'pointer' : '';
  }});
  colorScheme.addEventListener('change', event => {{
    const nextStyle = styleFor(event.matches);
    if (nextStyle !== activeStyle) {{
      activeStyle = nextStyle;
      mapReady = false;
      map.setStyle(nextStyle, {{diff: false}});
    }}
  }});
}}
searchInput.addEventListener('input', renderLocations);
regionSelect.addEventListener('change', renderLocations);
// Render the directory before starting the optional map dependency.
// A blocked CDN or unavailable tile server must not hide meetup locations.
renderLocations();
const maplibreScript = document.getElementById('maplibre-script');
maplibreScript.addEventListener('load', initializeMap, {{once: true}});
maplibreScript.addEventListener('error', initializeMap, {{once: true}});
</script>
</body>
</html>"""


def main() -> None:
    """Build the generated HTML page from the canonical location registry."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT,
        help="HTML output path (default: docs/map.html)",
    )
    parser.add_argument("-v", action="store_true", help="show timestamped progress logs")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.v else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s" if args.v else "%(levelname)s: %(message)s",
        force=True,
    )
    started_at = time.monotonic()
    try:
        location_count = generate_page(args.output)
    except ApiError as exc:
        LOGGER.error("%s", exc)
        raise SystemExit(1) from exc
    LOGGER.info(
        "Generated %s (%s locations) in %.1f seconds",
        args.output,
        location_count,
        time.monotonic() - started_at,
    )


if __name__ == "__main__":
    main()
