# World Map: objectives, implementation, and operations

## Objectives

The World Map should help people discover an Ansible meetup location and reach the community for that city with one clear action.

- Show active locations from the canonical city registry, with accurate city names, countries, regions, time zones, and coordinates.
- Let visitors find a location through search, a region filter, the directory, or the map. Map interaction must not be required to find or join a group.
- Provide a direct, city-specific **Join the {city} community** link to the Forum.
- Attribute successful joins to the World Map invite source, separately from Meetup Pro migration invites.
- Keep the public page static. Visitors should not need API access, sign in to browse locations, or send their location to a server.

The map is a location and community directory. Event dates, registration, and RSVP remain on their event pages. The invite report measures successful redemptions and current group membership; it does not measure map visits, link clicks, or abandoned signups.

## Visitor journey

1. Open the [Ansible meetup map](../map.html).
2. Search for a city, country, or region, or browse by region. Search accepts accented and unaccented spellings.
3. Choose **Join the {city} community** from the city entry or its map popup. Selecting a city and opening its invite are separate actions.
4. Continue on the Forum invite page. A visitor may sign in or create a Forum account to accept the invitation.

Accepting a World Map invite adds the member to the matching `meetup-attendee-{slug}` group and `meetup-worldmap`. The invite does not grant moderator or administrator access. Meetup Pro migration links remain a separate route and add `meetup-migrated-attendees` instead.

For event dates and registration, visit the [Forum Events category](https://forum.ansible.com/c/events/8). The [Ansible Community Luma calendar](https://luma.com/ansible-community) lists some, but not all, Ansible events.

## Current implementation status

The generator reads the complete pending invite list through the shared Forum API client, validates one exact World Map invite for each active city, and embeds the validated URLs in `docs/map.html`. It stops before writing the page if access, pagination, invite configuration, expiry, uses, or URL validation fails. It never creates or repairs invites.

The generated page is `docs/map.html`. The page already provides search, region filtering, a grouped directory, and an interactive MapLibre map. The directory should remain useful if the map cannot load.

## Invite and data contract

The Forum invite tooling is the source of truth for invite creation and source attribution. The map generator consumes existing links; it does not create, expire, rotate, or invalidate them.

For each active city in `CITIES`, select exactly one pending reusable invite with:

| Field | Required value |
|---|---|
| Description | `World Map invite: {city display name}` |
| Groups | Exactly `meetup-attendee-{slug}` and `meetup-worldmap` |
| Expiry | A valid future expiry |
| Uses | At least one redemption remaining |
| Role grants | Admin and moderator grants both disabled |
| URL | A valid invite URL on the configured Forum host |

The city display name and slug come from the same `CityInfo` record. Meetup Pro migration invites use `Join Ansible {city display name}` and must never be used for the World Map action.

## Implementation instructions

### Retrieve and validate links during generation

1. Use the shared Discourse API client and invite constants from `tools/common/ansible_events_lib.py`. The generator should read the full pending invite list as `gundalow`, following pagination and validating that the response is complete before using it.
2. Build the expected title for every active city from `CITIES`. Match exact titles; do not select by prefix alone.
3. Require exactly one matching invite for each city. Validate its complete group set, role grants, expiry, remaining uses, and URL host/path.
4. Complete all API reads and validation before writing `docs/map.html`. If any city link is absent, duplicated, expired, exhausted, malformed, or misconfigured, report the affected city and stop. Leave the previous generated page unchanged.
5. Add the validated URL to that city’s generated data. Treat the URL as a public bearer link: it is expected in the public HTML, but API credentials and invite keys must never appear separately in logs, source constants, or error messages.

The map generator must not make requests from the visitor’s browser to the Forum API. Visitors receive the rendered static page and follow the generated invite URL directly.

### Add the join action to the interface

- Show **Join the {city} community** on each city directory entry and in the matching map popup.
- Use the same validated city URL in both places. Do not reconstruct it from a slug.
- Open the Forum invite in a new tab with `rel="noopener noreferrer"`.
- Give the link an accessible name that includes the city. Preserve the existing city selection control so it can focus the map without opening the invite.
- Keep search, region filtering, and directory selection usable by keyboard and touch. The directory remains available if map tiles fail.

### Handle city updates

Follow [Add a city](adding-a-city.md) for approvals and registry changes. Each active `CityInfo` entry needs a stable lowercase ASCII slug, display name, country, region, IANA time zone, and paired latitude/longitude coordinates in WGS 84. The generator does not geocode locations; confirm coordinates independently and use a representative point for regional groups.

When a city is added or renamed:

1. Update the canonical registry and review the map point and normalized region.
2. Reconcile the Forum environment so the city groups and exact World Map invite exist. Follow [Provision the event environment](provisioning.md); provisioning is an authorized maintainer operation.
3. Generate the map and verify the city’s join action resolves to the correct invite.
4. Review and commit the registry, generated page, documentation, and tests together.

When a World Map invite is rotated or corrected, regenerate the static page so it embeds the current URL. The map branch must not attempt to repair the Forum invite itself.

## Generate and preview

Run from the repository root with the authorized Forum API configuration available to the shared client:

```console
uv run python tools/website/generate_worldmap.py
```

Use verbose output to inspect progress and runtime:

```console
uv run python tools/website/generate_worldmap.py -v
```

Build the Read the Docs site with strict checks, then start Zensical's preview server. It serves the site over HTTP and rebuilds it when documentation files change:

```console
uv run zensical build --strict
uv run zensical serve --dev-addr 127.0.0.1:8000
```

Then open <http://127.0.0.1:8000/map.html>. HTTP serving avoids browser restrictions that can affect pages opened with `file://`.

Review the generated diff before publishing. Confirm every active city has one correct join action, both the directory and map popup work, and no credentials or unrelated private data are present. The city invite URL itself is public and intentionally appears in the generated page.

## Acceptance checks

### Automated checks

- Fixture paginated Forum responses and verify the generator reads the complete invite list.
- Verify exact per-city title matching and the required group set.
- Verify failure on missing and duplicate titles, bad group grants, role grants, invalid URLs, invalid expiry, and exhausted invites.
- Verify a failed generation leaves the previous `docs/map.html` unchanged.
- Verify the invite URL appears in both the city entry and map popup, while credentials and invite keys are not logged or embedded separately.
- Verify search, region filtering, map/list selection, accessible names, and static-page behavior remain intact.

Run focused tests and repository checks:

```console
uv run pytest tests/test_worldmap.py
uv run python tools/lint.py
```

### Manual review before publishing

- Preview on desktop and mobile, with light and dark system themes.
- Search by city, country, region, accented spelling, and unaccented spelling.
- Select a city from the directory and from the map; confirm selection does not open the invite.
- Open the city join link from both the directory and popup. Confirm the Forum invite names the expected city and represents the World Map source.
- Check the invite configuration in the private community audit. It should show `World Map`, the expected attendee and tracking groups, and a passing group/role check.
- Use a dedicated test account for a redemption test only when authorized. Confirm it gains the city attendee group and `meetup-worldmap`; do not redeem a production link with a personal account as a preview step.
- Review the final generated HTML diff before merging or publishing the documentation site.

## Troubleshooting

| Symptom | Action |
|---|---|
| A city is missing from the page | Check that it is in active `CITIES`, regenerate the page, and review the generated output. |
| Generator reports no matching invite | Check that the Forum provisioner has created the exact `World Map invite: {city}` title and that the invite is pending. |
| Generator reports duplicate invites | Stop and resolve duplicate titles in the Forum before regenerating. Do not choose one arbitrarily. |
| Invite has unexpected groups or role grants | Stop publication and resolve the invite through the authorized provisioning process. The map must not publish a misleading link. |
| Invite is expired or exhausted | Reconcile or rotate the invite through the Forum tooling, then regenerate the map. |
| The map loads but tiles do not | Check network access to the OpenFreeMap and MapLibre assets. Keep the city directory available as a fallback. |
| A city point appears in the wrong place | Correct the registry coordinates, regenerate, and review the location on more than one map zoom level. |

The community audit reports successful invite redemptions and current group membership. It does not count map views or link clicks, and a person can redeem both a Meetup Pro link and a World Map link. Do not add the source counts together to estimate unique people.
