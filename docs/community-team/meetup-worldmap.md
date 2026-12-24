# World Map: objectives, implementation, and operations

## Objectives

The World Map should help people discover an Ansible meetup location and reach the community for that city with one clear action.

- Show active locations from the canonical city registry, with accurate city names, countries, regions, time zones, and coordinates.
- Let visitors find a location through search, a region filter, the directory, or the map. Map interaction must not be required to find or join a group.
- Provide two clear actions for every city: **Join the {city} community**, or **Suggest a talk or offer to help** in the public local topic.
- Welcome people who are new to Ansible and people who have used it for years. Encourage visitors to share the group with colleagues who may want to learn or exchange practical experience.
- Attribute successful joins to the World Map invite source, separately from Meetup Pro migration invites.
- Keep the public page static. Visitors should not need API access, sign in to browse locations, or send their location to a server.

The map is a location and community directory. Event dates, registration, and RSVP remain on their event pages. The invite report measures successful redemptions and current group membership; it does not measure map visits, link clicks, or abandoned signups.

## Visitor journey

1. Open the [Ansible meetup map](../map.html).
2. Search for a city, country, or region, or browse by region. Search accepts accented and unaccented spellings.
3. Choose **Join the {city} community** to accept its city invite, or **Suggest a talk or offer to help** to open the local topic. Reply there with a talk idea, an event question, or an offer to help. Use the private contact link in that post for venue, sponsorship, or personal questions.
4. New Ansible users and long-time practitioners are welcome. Share the group with colleagues who may enjoy learning together or comparing how they use automation.
5. Continue on the Forum invite page. A visitor may sign in or create a Forum account to accept the invitation.

Accepting a World Map invite adds the member to the matching `meetup-attendee-{slug}` group and `meetup-worldmap`. The invite does not grant moderator or administrator access. Meetup Pro migration links remain a separate route and add `meetup-migrated-attendees` instead.

For event dates and registration, visit the [Forum Events category](https://forum.ansible.com/c/events/8). The [Ansible Community Luma calendar](https://luma.com/ansible-community) lists some, but not all, Ansible events.

## Current implementation status

The generator reads the complete pending invite list and the Events category tree through the shared Forum API client. For every active city, it validates one exact World Map invite and reads the matching direct child category's `topic_url`. Both URLs must be on the configured Forum host before they are embedded in `docs/map.html`. It stops before writing the page if category matching, API completeness, invite configuration, expiry, uses, or URL validation fails. It never creates or repairs invites.

The generated page is `docs/map.html`. The page provides search, region filtering, a grouped directory, and an interactive MapLibre map. Each city directory item and map popup has separate **Join the {city} community** and **Suggest a talk or offer to help** actions. The latter opens the public About topic using the `topic_url` from the matching direct child category returned by `discourse_categories(root_id=DISCOURSE_PARENT_CATEGORY_ID)`; do not derive a topic ID from a city name.

The public About post is the only place for the city contact link. New city categories get this copy when provisioning creates them; provisioning leaves existing About posts untouched. The contact link preselects `meetup-admins` and leaves the message body empty. The About post itself tells the visitor to add `@meetup-organisers-{city}` as a recipient. Do not repeat that contact link in the invite, map-wide sections, or other city entries.

Suggested About-post copy:

> Welcome to Ansible meetups in {city}. New to Ansible or have you used it for years? You’re welcome here. See the [Meetup guide](https://docs.ansible.com/projects/meetup/en/latest/) for what to expect and ways to take part.
>
> Have a question about meetups in {city}, a talk idea, or time to help? Reply here to start a public conversation. For venue, sponsorship, or personal questions, [message the organisers privately]({contact_url}). Please add `@meetup-organisers-{city}` as a recipient.

Create a city-specific prefilled Forum message URL manually with `urlencode`, then place that contact link in the public About post only. Do not place it on the map or in the city entry. The message body stays empty; the instruction to add the city group belongs in the About post. Use the verified Forum compose route and these values:

```python
from urllib.parse import urlencode

parameters = {
    "groupname": "meetup-admins",
    "title": f"{city} — Meetup planning",
}
contact_url = f"https://forum.ansible.com/new-message?{urlencode(parameters)}"
```

Here, `city` is the display name and `slug` is the canonical lowercase city slug from `CITIES`. Keep the message body open-ended so the sender can add their context.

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

### Add the About-topic action

- Read the category's `topic_url` from the complete `discourse_categories(root_id=DISCOURSE_PARENT_CATEGORY_ID)` result. Match the canonical city name and direct `parent_category_id`; validate the URL with `safe_discourse_url` before publishing it.
- Keep the invite and About-topic links as separate actions. The invite joins the attendee group; the public topic invites questions, talk ideas, and offers to help, and contains the only private contact link.
- Put the welcome and action copy in the public About post, including the instruction to add `@meetup-organisers-{city}` as a recipient. The contact link must preselect `meetup-admins` and leave the message body empty.
- Never publish a guessed or placeholder topic ID as a working link.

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

Review the generated diff before publishing. Confirm every active city has its correct invite and About-topic actions in both the directory and map popup, and no credentials or unrelated private data are present. Both Forum URLs are public and intentionally appear in the generated page.

## Acceptance checks

### Automated checks

- Fixture paginated Forum responses and verify the generator reads the complete invite list.
- Verify exact per-city title matching and the required group set.
- Verify failure on missing and duplicate titles, bad group grants, role grants, invalid URLs, invalid expiry, and exhausted invites.
- Verify a failed generation leaves the previous `docs/map.html` unchanged.
- Verify the invite and About-topic URLs appear in both the city entry and map popup, while credentials and invite keys are not logged or embedded separately.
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
