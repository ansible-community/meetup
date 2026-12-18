# Meetup tooling specification

---

## 1. Executive Summary

The Ansible Community events tooling supports community-owned Meetups using two external systems. Meetup Pro migration utilities are temporary and documented separately under [Meetup Pro migration guides](../community-team/meetup-pro/member-migration.md).

- **Pretix** (self-hosted, open-source): Event ticketing, RSVP, QR code generation, check-in, and attendee management. Public attendee accounts are linked through Forum SSO and do not use Pretix passwords.
- **Discourse** (`forum.ansible.com`): Identity provider (SSO), community discussion, event agenda hosting, group permissions, and moderation. Discourse is the single source of truth for user identity.

The platform provides:

1. **Forum-authenticated RSVP** for free community meetups via DiscourseConnect into Pretix.
2. **Regional isolation** so local organizers can only see their own city's attendee data.
3. **Template-driven consistency** so every meetup worldwide has identical checkout settings, branding, and QR code delivery.
4. **Community-first event pages** where the Forum topic is the canonical event information page and Pretix handles RSVP and attendee management.
5. **Automated social media promotion** with ready-to-paste copy for 6 platforms.

The system is operated by the Ansible Community Team via CLI scripts. Local organizers interact only through the Discourse forum (to manage event content) and the Pretix dashboard (to view attendees and check in at the door).

---

## 2. System Context

### External Systems

| System | Role | API | Auth |
|---|---|---|---|
| **Pretix** | Event ticketing, RSVP, QR codes, check-in | REST API v1 (`/api/v1/`) | Token-based (`Authorization: Token {token}`) |
| **Discourse** | Identity (SSO), forum, group permissions, event content | REST API (`/posts.json`, `/admin/groups.json`, etc.) | Global API key (`Api-Key` + `Api-Username` headers) |

The Forum/Pretix tools use reusable Requests clients with shared base URLs, headers, and 10-second timeouts. Redirects are disabled so credentials are not forwarded to another URL. Meetup Pro OAuth uses a separate 10-second client; Meetup GraphQL uses a 30-second client. Discourse retries HTTP 429 responses up to three times (four attempts total), honoring `Retry-After` or Discourse wait metadata and otherwise using exponential backoff. Meetup GraphQL waits 60 seconds after HTTP 429 and retries indefinitely until the response is no longer 429. Other non-200 Meetup GraphQL responses are logged and returned as an empty object without retrying.

### Trust Model

- Discourse is the **single source of truth** for identity. Pretix's `NativeAuthBackend` is disabled.
- All user authentication flows through DiscourseConnect (HMAC-SHA256 SSO). Pretix stores the Discourse `external_id` as the identity key.
- API tokens (`PRETIX_API_TOKEN`, `DISCOURSE_API_KEY`) are operator secrets. They are never embedded in URLs, logged in error output, or exposed to end users.
- The Discourse API key has global admin scope. The `Api-Username` header determines which user the action is performed as (impersonation via `run_as`).

### Operator Model

| Actor | Access | How |
|---|---|---|
| **Ansible Community Team** | Full: create events, manage templates, run all scripts | CLI scripts + API tokens |
| **Local Organizer** | Scoped: view attendees + check in for their city only | Discourse SSO → Pretix dashboard (mapped via `meetup-organisers-{city}` group → Pretix Team) |
| **Attendee** | RSVP only: register for events, receive QR code | Discourse SSO → Pretix checkout |

### Configuration: environment variables and constants

The Forum/Pretix tools read these environment variables in `tools/common/ansible_events_lib.py`; the city registry is maintained separately in `tools/common/cities.py` and imported by the event, provisioning, and attendee scripts:

| Variable | Required | Default | Used for |
|---|---|---|---|
| `PRETIX_URL` | No | `http://localhost:8000` | Pretix base URL. Non-local URLs must use HTTPS. Production: `https://rsvp.ansible.com`. |
| `PRETIX_API_TOKEN` | Yes | None | Pretix API authentication. |
| `DISCOURSE_API_KEY` | For Forum operations | None | Discourse API authentication. |

`DISCOURSE_URL=https://forum.ansible.com`, `DISCOURSE_API_USER=system`, the API timeout, and the User-Agent are constants in the shared library, not environment variables.

The Meetup Pro export tools use a separate set of credentials, required only by `tools/meetup_pro/meetup_list_groups` and `tools/meetup_pro/meetup_list_organisers`:

| Variable | Required | Purpose |
|---|---|---|
| `MEETUP_CLIENT_KEY` | Yes | OAuth client key. |
| `MEETUP_SIGNING_KEY_ID` | Yes | Key identifier used in the signed OAuth assertion. |
| `MEETUP_MEMBER_ID` | Yes | Meetup member ID used as the assertion subject. |
| `MEETUP_PRIVATE_KEY` | Yes | Path to the private key file used to sign the OAuth assertion. |

Do not put credentials or private keys in source control, documentation, terminal transcripts, or exported reports.

---

## 3. Data Models

### 3.1 CityInfo

A frozen, slotted dataclass representing a meetup city.

**Fields:**

| Field | Type | Example | Description |
|---|---|---|---|
| `region` | `str` | `"Europe"` | Geographic region |
| `country` | `str` | `"UK"` | Country name or code |
| `slug` | `str` | `"london"` | Explicit lowercase ASCII identifier matching `^[a-z]+$` |
| `city` | `str` | `"London"` | Display name of the city |
| `timezone` | `str` | `"Europe/London"` | IANA timezone identifier |
| `latitude` | `float \| None` | `51.507446` | Latitude in decimal degrees (WGS 84), from -90 to 90 |
| `longitude` | `float \| None` | `-0.127765` | Longitude in decimal degrees (WGS 84), from -180 to 180 |

**Current Registry (immutable tuple):**

`CITIES` is assembled from `MEETUP_PRO_CITIES` and `ADDED_CITIES` in
`tools/common/cities.py`. `ADDED_CITIES` contains the active India and Ireland
locations, NOVA, and retained New York, Portland, Quebec City, and Vancouver
locations. `ARCHIVED_CITIES` preserves inactive historic locations for possible
reactivation; active tooling does not include it in `CITIES`.
Country-level Meetup Pro groups are recorded separately and are not treated as
event cities. Keep each registry section sorted by region, country, and city.

**Constraints:**
- Each registry city must have both coordinates. `CityInfo` permits omitted coordinates for non-registry instances, but `CITIES` entries cannot omit them.
- Coordinates are finite decimal-degree numbers: latitude is in `[-90, 90]` and longitude in `[-180, 180]`. Both must be present together.
- The active registry is an immutable `tuple[CityInfo, ...]`. City slugs and case-insensitive display names must be unique across `CITIES`; registry tests also check slugs within `MEETUP_PRO_CITIES`, `ADDED_CITIES`, and `ARCHIVED_CITIES`.
- Each slug must match `^[a-z]+$`; each timezone must resolve through Python's IANA `zoneinfo` database.
- CityInfo instances are frozen — no attribute mutation after construction.
- Keep accepted Unicode spelling in city display names; Pretix and Discourse receive those labels in JSON. Slugs stay lowercase ASCII for identifiers.

### 3.2 API Results and Errors

`pretix_req` and `discourse_req` return `dict[str, Any]` for JSON responses and `{}` for successful empty responses. Network errors, non-success status codes, invalid JSON, and non-object JSON raise `ApiError`; they are never represented as `None` or `False`. The CLI boundary catches `ApiError`, reports a concise failure, and exits non-zero. `check_event_exists` checks the paginated organizer event inventory visible to the configured API token; it does not use detail lookups, which can return 403 for either missing or inaccessible events.

### 3.3 Master Template

A hidden Pretix event (`ansible-meetup-template-v6`) that is never published. All new meetup events are cloned from it via the Pretix API's `clone_from` query parameter.

**Template Settings (enforced on every run of day0):**

| Setting | Value | Purpose |
|---|---|---|
| `max_items_per_order` | `1` | One RSVP per person |
| `invoice_address_asked` | `False` | Free events — no billing |
| `attendee_names_asked` | `True` | Collect real name at checkout |
| `attendee_names_required` | `True` | Name is mandatory |
| `attendee_emails_asked` | `False` | Email comes from SSO |
| `name_scheme` | `"full"` | Single name field (not given/family) |
| `order_email_asked_twice` | `False` | No email confirmation step |
| `payment_term_last` | `null` | No payment deadline (free) |
| `pretix_discourse_auth_require_checkout_sso` | `True` | Require Ansible Forum sign-in for every public checkout |

**Template Event Properties:**

| Property | Value |
|---|---|
| Slug | `ansible-meetup-template-v6` |
| Name | `TEMPLATE: Standard Meetup` |
| Live | `False` (never published) |
| Public listing | `False` |
| Timezone | `UTC` |
| Currency | `USD` |
| Plugins | Includes `pretix_discourse_auth`; provisioning preserves other enabled plugins |
| Default Item | `RSVP` — price `0.00`, `active: True`, `admission: True` |
| Default Quota | `Capacity` — size `100`, linked to RSVP item |

### 3.4 Naming Conventions

| Entity | Pattern | Example |
|---|---|---|
| Discourse organiser group | `meetup-organisers-{slug}` | `meetup-organisers-london` |
| Discourse attendee group | `meetup-attendee-{slug}` | `meetup-attendee-london` |
| Discourse category | City name under parent category | `London` (child of Events, ID 8) |
| Pretix team | `Ansible Meetup Organisers - {City}` | `Ansible Meetup Organisers - London` |
| Pretix staff team | `Ansible Meetup Staff` | `Ansible Meetup Staff` |
| Pretix event slug | `{slug}-{mon}-{yyyy}` | `london-oct-2026` |
| Forum topic title | `Ansible Meetup: {City} - {Month Year}` | `Ansible Meetup: London - October 2026` |

### 3.5 Constants

| Constant | Value | Purpose |
|---|---|---|
| `ORGANIZER_SLUG` | `ansible-meetups` | Pretix organizer path segment |
| `TEMPLATE_SLUG` | `ansible-meetup-template-v6` | Template event identifier |
| `CONTACT_EMAIL` | `ansible-community-events@redhat.com` | Organizer contact email |
| `DISCOURSE_PARENT_CATEGORY_ID` | `8` | Parent category for regional subcategories |
| `STAFF_TEAM_NAME` | `Ansible Meetup Staff` | Pretix event-access team populated only by Pretix admins |

---

## 4. Core Workflows

### 4.1 Environment Reconciliation (`tools.environment.provision_environment`)

**Purpose:** Reconcile Pretix and Discourse resources to desired state. Resources are resolved by stable name, created if absent, and updated when security-relevant settings drift.

**Prerequisites:** Set the API credential for each selected phase: `PRETIX_API_TOKEN` for `--pretix` and `DISCOURSE_API_KEY` for `--forum`. Discourse's `enable_category_group_moderation` setting must be enabled for the Forum phase; provisioning fails before changing Forum resources if it is disabled or cannot be read.

Run it from the repository root after configuring the environment:

```console
uv run python -m tools.environment.provision_environment --pretix --forum
```

Pass `--pretix`, `--forum`, or both to select the reconciliation phases. At least one is required; running without either prints the help text. When both are selected, provisioning completes Pretix setup before reconciling Discourse groups and categories. Each phase checks only its own API credentials, and the Forum phase validates the full meetup-named Discourse group inventory before making changes.

**Phase 1: Pretix Global Settings**

1. Configure organizer settings:
   - `PATCH /api/v1/organizers/ansible-meetups/`
   - Payload: `{"timezone": "UTC", "contact_mail": "ansible-community-events@redhat.com", "settings": {"organizer_team_creation": false}}`

**Phase 2: Pretix Teams and Metadata**

2. Reconcile regional teams with Pretix `require_2fa=false`:
   - Fetch all teams using `pretix_list_all("teams")` (paginated).
   - For each city, create a missing team or reconcile its `all_events`, `all_event_permissions`, `limit_event_permissions`, and `limit_events`. The desired event list is rebuilt from all Pretix events whose slug exactly matches `{city-slug}-{three-letter-month}-{four-digit-year}`; stale and cross-city assignments are removed.
3. Reconcile the Pretix staff team `Ansible Meetup Staff` with access to all events and all event permissions in the meetup organizer, also with `require_2fa=false`. The provisioner never changes its membership; Pretix admins add and remove staff members. No Forum group grants staff-team membership.
4. Ensure `forum_topic_url` meta property exists:
   - `GET /api/v1/organizers/ansible-meetups/event_meta_properties/`
   - If no property named `forum_topic_url` in results:
     - `POST /api/v1/organizers/ansible-meetups/event_meta_properties/`
     - Payload: `{"name": "forum_topic_url", "default": "https://forum.ansible.com/c/events/8", "choices": []}`

The Pretix phase also provisions the control-panel accounts named by `BOOTSTRAP_ADMIN_USERNAMES` in the auth plugin. It calls `POST /api/v1/organizers/ansible-meetups/discourse/bootstrap-users/`, an endpoint supplied by the plugin because Pretix's standard API has no user-creation endpoint. The provisioner authenticates with Pretix's team-level API token (`Authorization: Token`). The complete `--pretix` phase needs organizer permissions `organizer.settings.general:write`, `organizer.events:create`, and `organizer.teams:write`, plus event permissions `event.settings.general:write` and `event.items:write` for all events, including the template. A token belonging to `Ansible Meetup Staff` or a token scoped only to the bootstrap endpoint may not have enough permission for the full reconciliation. The endpoint itself accepts the staff-team token or team tokens with `organizer.teams:write` or template `event.settings.general:write`. The response includes each Forum username, Pretix user ID, and current `is_staff` state. Pretix's standard `/api/v1/me` endpoint only reports this flag for the authenticated user. The plugin endpoint reads it for the configured bootstrap accounts; the provisioner reports the result and warns if site-admin access still needs to be enabled manually. See the [local Pretix development guide](../community-team/contributing/pretix-discourse-auth.md#create-the-local-pretix-provisioning-token) for the local token setup procedure.

**Phase 3: Pretix Template**

5. Create or reconcile template event:
   - Find the exact template slug in the paginated event list.
   - If absent:
     - `POST /api/v1/organizers/ansible-meetups/events/`
     - Payload sets the name, slug, `live=false`, `is_public=false`, `timezone="UTC"`, currency, and start date.
   - On every run, reconcile `live=false`, `is_public=false`, `timezone="UTC"`, and ensure `pretix_discourse_auth` is enabled while preserving other plugins.
   - Do not send or verify `is_template`: Pretix's public event API does not expose that field. The private event is used as the clone source by its stable slug through `clone_from`.
   - Reconcile `pretix_passbook_backfield` through `events/{template}/item_meta_properties/`. This is separate from the organizer-level `forum_topic_url` event metadata property.

6. Enforce template settings:
   - `PATCH /api/v1/organizers/ansible-meetups/events/ansible-meetup-template-v6/settings/`
   - Payload: See "Master Template Settings" in Section 3.3, including `pretix_discourse_auth_require_checkout_sso=true`.
   - This event-level setting applies to every product on the event, including tickets added later. Template cloning carries the setting to new events; existing events are not altered.

7. Ensure template has a default item + quota:
   - `GET /api/v1/organizers/ansible-meetups/events/ansible-meetup-template-v6/items/`
   - If no items:
     - `POST .../items/` → `{"name": {"en": "RSVP"}, "default_price": "0.00", "active": true, "admission": true}`
     - `POST .../quotas/` → `{"name": "Capacity", "size": 100, "items": [item_id]}`

**Phase 4: Discourse Groups**

8. Fetch the paginated Discourse group directory, retaining only groups whose name contains `meetup` (case-insensitive). Before any mutations, fail if a name in the `meetup-organisers` namespace does not match `^meetup-organisers-[a-z]+$`.
9. Reconcile organiser group `meetup-organisers-{slug}` by exact name; set group and member-list visibility level 4 (group owners only), disable public admission and membership requests, clear automatic email-domain membership and group owners, and update its description. Forum admins manage membership.
10. Reconcile attendee group `meetup-attendee-{slug}` by exact name; force group and member-list visibility level 3 (staff only).
11. Reconcile the migration tracking group `meetup-migrated-attendees` and World Map tracking group `meetup-worldmap` with staff-only group and member-list visibility (level 3), public admission and membership requests disabled, automatic email-domain membership cleared, and no group owners. These groups record source membership and receive members only through their invite links.
12. Fetch every page of `u/gundalow/invited/pending.json` as `gundalow`, requiring `can_see_invite_details: true` and using the returned pending count with `offset` pagination. Do not create or reconcile invites from an inaccessible, incomplete, or partial page. Keep two city invite types separate:
    - Meetup Pro migration links use description `Join Ansible {city display name}` and exactly the groups `meetup-attendee-{slug}` and `meetup-migrated-attendees`.
    - World Map links use description `World Map invite: {city display name}` and exactly the groups `meetup-attendee-{slug}` and `meetup-worldmap`. Keep the source marker at the beginning of the description so it cannot be mistaken for the Meetup Pro name.

   Validate all registered-city descriptions before creating anything. Reuse an existing invite only when its description and complete group set match exactly; fail before creating links if multiple pending invites have the same description or a pending invite has conflicting group settings. Create only descriptions with no pending invite, with email delivery disabled, a 5,000-redemption limit, and `expires_at` set to `2035-05-01`. Serialize invite provisioning runs from the same checkout. Invalid, inaccessible, incomplete, or changing pagination data stops invite creation. Both invite types add the city attendee group, but only Meetup Pro links add membership to the migrated tracking group.

The read-only `tools.environment.generate_invite_city_map` command reads the complete pending invite list and validates one reusable invite for each registered city and source. It prints JavaScript mapping each invite code to the canonical display name, ready to paste into the Forum theme common JavaScript editor.

**Phase 5: Discourse Subcategories and Access**

13. For each city in the `CITIES` registry, reconcile its regional subcategory by parent and name. On creation only, extract the About topic ID from the category response's `topic_url` and call `PUT t/{id}/make_unlisted.json` to hide the auto-created topic. Set `everyone` to `create_post` (level 2: view and reply, but no new topics), and grant `full` (level 1) only to that city's organiser group. Do not grant category permissions to attendee groups; they are used for notifications. Set `moderating_group_ids` to that city's organiser group. Then remove registered organiser permissions and moderator assignments from every other category, considering only meetup-named groups. Set each organiser group's default notification level to Tracking for its own subcategory and apply that default to existing group members.

#### Read-only Setup Diagnostics (`tools.environment.check_setup`)

Run `uv run python -m tools.environment.check_setup` to inspect local credentials, Pretix and Forum API access, managed resources, and template configuration. It checks `gundalow`'s Forum identity and whether a usable primary email is set, without displaying the email. It does not check organiser-group membership: Forum admins manage those memberships city by city, and event creation with `--forum` checks the named organiser against the selected city's group.

The Pretix `GET teams` endpoint is permission-gated by `organizer.teams:write`, so a successful request verifies that permission for the configured API token. The Admin API identity endpoint may omit email, so the checker reads `u/gundalow/emails.json` as `gundalow` and reports only whether a usable primary email is set. Pretix requires email in the signed DiscourseConnect identity payload at login. Required write permissions that cannot be established without mutation are listed by name as `MANUAL`: `organizer.settings.general:write`, `organizer.events:create`, `event.settings.general:write`, and `event.items:write`. Forum write access is also `MANUAL`; the checker never probes write endpoints.

Pretix teams do not require Pretix-managed 2FA. Privileged SSO logins require Forum 2FA through the signed DiscourseConnect assertion, independently of Pretix team settings.

### 4.2 Event Creation (`tools.events.create_event`)

**Purpose:** Provision a Pretix event and social media copy. Forum topic creation and cross-linking are opt-in with `--forum`. City input must be a registered lowercase ASCII slug.

Run it from the repository root. The default command creates a Pretix event without a Forum post:

```console
uv run python -m tools.events.create_event --city london --date 2026-10-31T18:00:00 --capacity 100
```

Add `--forum --organiser FORUM_USERNAME` to create a Forum topic and link it to Pretix.

**CLI Arguments:**

| Argument | Required | Type | Validation | Example |
|---|---|---|---|---|
| `--city` | Yes | string | `^[a-z]+$`; must resolve in `CITIES` | `london` |
| `--date` | Yes | string | Event local time, ISO-8601 parsed by `datetime.fromisoformat` | `2026-10-31T18:00:00` |
| `--capacity` | Yes | int | `argparse type=int` enforcement | `100` |
| `--organiser` | With `--forum` | string | Discourse username; must be a member of the registered city's organiser group | `gundalow` |
| `--forum` | No | flag | Create and link a Forum topic; without it, no Forum API requests or posts are made | `--forum` |

**Derived Values:**

| Value | Derivation |
|---|---|
| `event_timezone` | Registered `get_city(city).timezone`; unknown city is rejected before API calls |
| `end_dt` | `dt + 3 hours` |
| `start_str` | `dt.strftime("%Y-%m-%dT%H:%M:%S")` (no Z suffix — local time) |
| `end_str` | `end_dt.strftime("%Y-%m-%dT%H:%M:%S")` (no Z suffix — local time) |
| `event_name` | `f"Ansible Meetup {city_info.city}"` |
| `target_slug` | `f"{city_info.slug}-{month_slug}-{year}"` (e.g., `manchester-oct-2026`) |

**Phase 0: Validation and Pre-flight**

- Reject city names outside `^[a-z]+$` and names absent from `CITIES` before API calls.
- Parse local date and validate positive capacity before API calls. With `--forum`, also require and validate the organiser username, exact organiser-group membership, and Forum API availability.
- `check_event_exists` checks the paginated event inventory visible to the configured API token.
- Require HTTPS for `PRETIX_URL` except localhost and loopback development endpoints.

- Check if `target_slug` already exists in Pretix via `check_event_exists(target_slug)`.
- If it exists, **abort** (exit 1) with a clear error. API failures are not interpreted as absence.

**Optional Phase 1: Create Discourse Topic (`--forum`)**

- `POST /posts.json`
- Headers: `Api-Username: {organiser}` (impersonation)
- Resolve the exact city subcategory under parent category `8` by name. Abort if missing or ambiguous.
- Payload: `{"title": "Ansible Meetup: {City} - {Month Year}", "raw": {initial_markdown}, "category": {city_category_id}}`
- **MUST abort** (exit 1) if this fails. When `--forum` is selected, no Pretix event is created without its Forum topic.
- Extract `post_id`, `topic_slug`, and `topic_id` from response.
- Construct `forum_url = f"{DISCOURSE_URL}/t/{topic_slug}/{topic_id}"`

**Phase 2: Create Pretix Event**

- `POST /api/v1/organizers/ansible-meetups/events/?clone_from=ansible-meetup-template-v6`
- The `clone_from` source is a query parameter. The JSON payload includes the name, slug, dates, timezone, and `meta_data`. With `--forum`, `meta_data` contains `forum_topic_url`; otherwise it is empty so no Forum backlink is inherited.
- **MUST abort** (exit 1) if this fails.
- If event creation fails after topic creation, attempt to delete the topic. If the result has no ID or cleanup fails, report that the operator must inspect and remove any orphan before retrying.
- Extract `final_slug` from response (may differ from `target_slug` if Pretix appends a suffix).
- Construct `pretix_public_url = f"{PRETIX_URL}/{ORGANIZER_SLUG}/{final_slug}/"`

**Optional Phase 3: Update Discourse Post (`--forum`)**

- Replace placeholder URL in event block: `url="https://link-pending.local"` → `url="{forum_url}"`
- Replace RSVP placeholder: `*[RSVP link pending...]*` → `**[Click here to RSVP via Pretix]({pretix_public_url})**`
- Replace the share placeholder with the forum topic URL and set the JSON-LD event URL to the forum topic and its Offer URL to the Pretix event.
- `PUT /posts/{post_id}.json`
- Payload: `{"post": {"raw": final_markdown}}`
- Headers: `Api-Username: {organiser}` (impersonation)
- `ApiError` aborts the workflow; request failures do not become false success values.

**Phase 4: Adjust Quota**

- `GET /api/v1/organizers/ansible-meetups/events/{slug}/quotas/`
- If quota exists (inherited from template): `PATCH .../quotas/{id}/` → `{"size": capacity}`
- If no quota:
  - `GET .../items/` to find existing items
  - If no items: create one (`POST .../items/` → `{"name": {"en": "RSVP"}, "default_price": "0.00", "active": true, "admission": true}`)
  - `POST .../quotas/` → `{"name": "Capacity", "size": capacity, "items": [item_id]}`

**Optional Phase 5: Set Wallet Pass Back Field (`--forum`)**

- Update ticket item metadata with a link to the Forum topic. This is skipped when `--forum` is absent.

**Phase 6: Publish**

- `PATCH /api/v1/organizers/ansible-meetups/events/{slug}/` → `{"live": true}`

**Phase 7: Assign Team**

- Fetch all teams using `pretix_list_all("teams")` (paginated).
- Find team named `Ansible Meetup Organisers - {City}`.
- The provisioner derives each city's complete `limit_events` list from the paginated Pretix event inventory using the exact canonical event-slug pattern. It replaces the current list, removing stale or cross-city event grants.
- Event creation adds its new slug to the matching team's list; the provisioner later recomputes that list from event slugs.
- `PATCH /api/v1/organizers/ansible-meetups/teams/{id}/` → `{"limit_events": [...], "all_event_permissions": false, "limit_event_permissions": ["event.orders:read", "event.orders:checkin"]}`

**Phase 8: Social Media Copy**

- Print to stdout (not file, not API).
- See Section 8 for full specification.

**Read-only Luma data in the combined report:** `tools.reports.inspect_luma_api` is the read-only data collector used by `tools.reports.generate_all`. The combined `community-audit.html` includes a Luma Progress snapshot, contact record growth and cumulative totals, calendar events, and aggregate guest data for managed events. No separate Luma HTML report is generated. Configure `LUMA_API_KEY` to include the Luma sections; when the key is missing, the calendar scope does not match, or Luma data cannot be read, the report marks those sections unavailable and still generates the Forum/Meetup audit.

The Luma report collector verifies the key's scope against the Ansible Community calendar before reading its inventory. It paginates events, contacts, and guest records; guest data is fetched only for events with confirmed `access=manage`. It includes guest-record counts and aggregate counts for standard UTM fields (`utm_source`, `utm_medium`, `utm_campaign`, `utm_term`, and `utm_content`). Guest names, emails, registration answers, contact values, and click IDs are never included. Contact creation counts describe only contacts currently returned by the API, may include imports and event registrants, and are not follower totals or net growth. The cumulative contact series represents the current-list cohort from its earliest available month; historical growth requires periodic snapshots.

The `inspect_luma_api` command remains available for read-only JSON investigation of API response shapes. It prints the public OpenAPI operation catalog, supports aggregate contact inspection and guest attribution checks for selected managed event IDs, uses cursor pagination with repeated-cursor detection and a page safety limit, and follows the shared request pacing and retry rules.

```console
uv run python -m tools.reports.generate_all
uv run python -m tools.reports.inspect_luma_api --include-contacts
uv run python -m tools.reports.inspect_luma_api --search-contact-value meetup
uv run python -m tools.reports.inspect_luma_api --include-report-aggregates
uv run python -m tools.reports.inspect_luma_api --catalog-only
```

After finding a managed event ID under `calendar_events.event_references`, run `uv run python -m tools.reports.inspect_luma_api --guest-event-id REAL_EVENT_ID` to inspect its aggregate attribution fields.


### 4.3 SSO Authentication

Authentication is provided by the separate `meetup-pretix-discourse-auth` plugin. This repository provisions the Forum and Pretix resources used by that plugin; it does not implement or diagnose the SSO flow.

---

## 5. API Integration Contracts

### 5.1 Pretix API

**Base URL Construction:**

```
{PRETIX_URL}/api/v1/organizers/{ORGANIZER_SLUG}/{endpoint}
```

Trailing slash rules:
- If URL has no query string: ensure it ends with `/`.
- If URL has a query string: split on first `?`, ensure the base ends with `/`, rejoin.
- Never produce double slashes (except in `://`).

**Authentication:** `Authorization: Token {PRETIX_API_TOKEN}` header on every request.

**Content-Type:** `application/json` on every request.

**Timeout:** 10 seconds on all requests.

**Response Handling:**

| Status | Behavior |
|---|---|
| 200, 201, 204 | Success. Return JSON object, or `{}` for an empty body. |
| Any other | Raise `ApiError` with status and bounded response excerpt. |
| Connection error | Raise `ApiError`; never infer resource absence. |
| Invalid/non-object JSON | Raise `ApiError`. |

**Endpoints Used:**

| Method | Endpoint | Purpose |
|---|---|---|
| `PATCH` | *(empty — targets organizer)* | Update organizer settings |
| `GET` | `event_meta_properties` | List meta properties |
| `POST` | `event_meta_properties` | Create `forum_topic_url` property |
| `GET` | `events/{slug}/item_meta_properties` | List event item metadata properties |
| `POST` | `events/{slug}/item_meta_properties` | Create template wallet-pass back-field property |
| `GET` | `events` | Check existence among events visible to the configured API token |
| `POST` | `events?clone_from={template}` | Create event cloned from template |
| `PATCH` | `events/{slug}` | Update event (publish, set name) |
| `PATCH` | `events/{slug}/settings` | Update template checkout settings |
| `GET` | `events/{slug}/items` | List ticket items |
| `POST` | `events/{slug}/items` | Create ticket item |
| `PATCH` | `events/{slug}/items/{id}` | Set Forum link in wallet pass metadata (only with `--forum`) |
| `GET` | `events/{slug}/quotas` | List quotas |
| `POST` | `events/{slug}/quotas` | Create quota |
| `PATCH` | `events/{slug}/quotas/{id}` | Update quota size |
| `GET` | `teams` | List all teams (paginated via `pretix_list_all`) |
| `GET` | `events` | Paginated inventory used to reconcile city team event scope |
| `POST` | `teams` | Create team |
| `PATCH` | `teams/{id}` | Update team permissions/event limits |

### 5.2 Discourse API

**Base URL Construction:**

```
{DISCOURSE_URL.rstrip('/')}/{endpoint}
```

No trailing slash appended (Discourse endpoints include their own suffixes like `.json`).

**Authentication:** `Api-Key: {DISCOURSE_API_KEY}` + `Api-Username: {run_as or DISCOURSE_API_USER}` headers.

**Content-Type:** `application/json`.

**Timeout:** 10 seconds.

**Response Handling:**

Same typed contract as Pretix. Duplicate creation errors are not swallowed; provisioning first resolves resources by name and updates them.

**Endpoints Used:**

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `admin/groups.json` | Create Discourse group |
| `POST` | `categories.json` | Create regional subcategory |
| `PUT` | `t/{id}/make_unlisted.json` | Unlist the auto-created About topic after category creation |
| `GET` | `u/gundalow/invited/pending.json` | List pending migration and World Map invites for reconciliation |
| `POST` | `invites.json` | Create a source-specific city attendee invite link |
| `PUT` | `invites/{id}.json` | Update the expiry of an owned migration or World Map invite during the one-time expiry update |
| `GET` | `u/gundalow/invited/{pending,expired}.json` | Inventory invites for one-time archived-city cleanup |
| `DELETE` | `invites/{id}.json` | Remove an exact archived-city invite during one-time cleanup |
| `DELETE` | `admin/groups/{id}.json` | Remove an exact archived-city attendee or organiser group |
| `DELETE` | `categories/{id}.json` | Remove the exact archived-city subcategory and its auto-created About topic |
| `POST` | `posts.json` | Create forum topic (only with `--forum`) |
| `PUT` | `posts/{id}.json` | Update post content (only with `--forum`) |

**SSO Toolkit Additional Endpoints (urllib):**

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/admin/users/{external_id}.json` | Fetch moderation/status data; 2FA is asserted by signed DiscourseConnect response |
| `GET` | `/user-badges/{username}.json` | Fetch user badges |

---

## 6. Security Requirements

### Input Validation

| Input | Rule | Enforcement Point |
|---|---|---|
| `--city` | `^[a-z]+$`, registered in `CITIES` | Reject before API calls or mutations |
| `--date` | Valid ISO-8601 | `datetime.fromisoformat()` — raises `ValueError` |
| `--capacity` | Integer | `argparse type=int` — rejects non-integers |
| `--organiser` | Optional Discourse username | Required with `--forum`; membership-checked, then used as the Discourse `Api-Username` |
| `--forum` | Boolean flag | When present, create the Forum topic and backlinks; absent by default |

### SSO Security

The separate `meetup-pretix-discourse-auth` plugin owns SSO signature, nonce, rate-limit, and session security.

### Log Sanitization

- API error response bodies truncated to 200 characters: `resp.text[:200]`.
- API tokens are in headers only, never in URLs or log messages.
- Requests exception messages do not include request headers.

### Attack and Misconfiguration Model

- A Pretix lookup returning an error or unknown status is never treated as proof that an event does not exist; the operation stops with `ApiError`.
- A city slug must match `^[a-z]+$`, be registered in `CITIES`, and match its Pretix team display-name suffix normalized with Unicode NFKD, retaining only ASCII letters and lowercasing (`New York` → `newyork`, `São Paulo` → `saopaulo`). When a suffix starts with the branding prefix `Ansible `, the auth plugin also tries the suffix without that prefix (`Ansible Benelux` → `benelux`). Update and deploy this tooling registry before provisioning or event creation. The auth plugin is city agnostic and resolves existing city teams dynamically; adding a city requires no edits or release in `pretix-discourse-auth`.
- The auth plugin accepts only exact `^meetup-organisers-([a-z]+)$` Forum group claims for city access. The Pretix phase creates or retrieves control-panel accounts for Forum usernames in the plugin's `BOOTSTRAP_ADMIN_USERNAMES` constant; an existing Pretix site administrator must manually set `is_staff` for any account that needs site-wide administration. Group claims cannot grant `is_staff`. Staff privileges also come from Pretix's `Ansible Meetup Staff` team. Organizers, staff-team members, and existing Pretix staff require a signed `confirmed_2fa=true` assertion. Every claimed organiser group must resolve to a unique Pretix team or that organizer login is denied; missing teams, duplicate teams, and normalization collisions fail closed.
- The auth callback limits requests to 10 weighted attempts per client IP per 60 seconds; signature and nonce failures count twice. Rate-limit state uses the shared Pretix cache and fails closed if the cache is unavailable.
- Discourse groups are reconciled by name on every provisioning run. Organiser groups are hidden (level 4), have staff-only member lists (level 3), and are managed by Forum admins; attendee groups and their member lists are staff-only (level 3). Organiser group permissions and moderator assignments are removed from every category except that group's own city subcategory. City Pretix teams are reconciled to the exact canonical event slug pattern; the Pretix-only staff team retains access to all events and is never populated by Forum claims. Provisioning errors are fatal.
- Non-local `PRETIX_URL` values must use HTTPS so API tokens are not sent over cleartext HTTP.
- Pretix session expiry is controlled by Pretix core, not its organizer API. The auth plugin disables “keep me logged in” and sets a browser-session cookie; Pretix core enforces its configured relative idle timeout (three hours in this deployment) and 12-hour absolute limit. Changing the absolute limit requires a Pretix server override, so `provision_environment.py` does not attempt to set an unsupported API field.

### Known Accepted Risks

1. **`run_as` scope:** `create_event.py --forum --organiser` impersonates the selected Discourse user when posting. Membership is validated first; API key scope remains important.

---

## 7. Forum Post Template

The forum post created by `create_event.py` has two distinct zones separated by a horizontal rule (`---`):

**Zone 1: Event Widget**

```markdown
[event start="{start_str}" end="{end_str}" timezone="{event_timezone}" minimal="true" name="{event_name}" url="https://link-pending.local"]
[/event]
```

- `minimal="true"`: Shows compact event widget without Interested/Attending buttons.
- No `status="public"`: Prevents RSVP buttons (RSVP is handled by Pretix).
- When `--forum` is enabled, `url` is initially a placeholder and is replaced with the Forum topic URL in Phase 3.

**Zone 2: Forum Event Content**

```markdown
## Welcome to Ansible Meetup {City}!

Join us for an evening of automation, collaboration, and community! ...

### What to Expect
- **Engaging Talks**: ...
- **Networking**: ...
- **Q&A**: ...
- **Community**: ...

### Location
**Venue details will be announced soon!** ...

### Agenda
* *Speaker 1: TBD*
* *Speaker 2: TBD*
*(Want to give a talk? Reply below with your proposal!)*

### RSVP
**[Click here to RSVP via Pretix]({pretix_public_url})**
**Please note:** To help us manage venue capacity ...

### Connect
Have questions? Want to propose a talk? ...
```

**Placeholder Replacements (Phase 3):**

| Placeholder | Replacement |
|---|---|
| `url="https://link-pending.local"` | `url="{forum_url}"` |
| RSVP and share placeholders | With `--forum`, link to the Pretix event and Forum topic; otherwise use the Pretix event URL |

When `--forum` is enabled, the Forum post is the event content source. Pretix stores `forum_topic_url` as a backlink and does not receive a copy of the Forum content. Without the flag, no Forum post or backlink is created.

---

## 8. Social Media Copy Specification

Generated after successful event provisioning. Printed to stdout for manual copy-paste.

| Platform | Char Limit | Hashtags | Link Target | Fallback |
|---|---|---|---|---|
| **X / Twitter** | 280 | `#Ansible #Meetup #OpenSource` | Forum URL with `--forum`, otherwise Pretix URL | Shorter text if over limit |
| **Bluesky** | 300 | `#Ansible #DevOps #Automation` | Forum URL with `--forum`, otherwise Pretix URL | Shorter text if over limit |
| **Mastodon** | 500 | `#Ansible #Meetup #DevOps #Automation #OpenSource #InfrastructureAsCode` | Forum URL with `--forum`, otherwise Pretix URL | None (always fits) |
| **LinkedIn** | None | `#Ansible #DevOps #Automation #InfrastructureAsCode #CommunityMeetup` | Forum URL with `--forum`, otherwise Pretix URL | None |
| **Reddit** | None | None (markdown) | Forum URL with `--forum`, otherwise Pretix URL | None |
| **Hacker News** | None | None | Forum URL with `--forum`, otherwise Pretix URL | Title only, link on separate line |

All platforms link to the Forum URL when a topic is created; otherwise they link directly to the Pretix event.

X and Bluesky include a fallback mechanism: if the primary text exceeds the character limit, a shorter version is used. Character count is printed after each payload.

---

## 9. Non-Functional Requirements

### HTTP

- **Timeout:** 10 seconds on all Pretix/Discourse API calls and urllib calls. Meetup Pro OAuth uses 10 seconds; GraphQL uses 30 seconds.
- **Rate-limit retries:** Discourse requests allow at most three retries after the initial request (four attempts total) for HTTP 429, using `Retry-After`, Discourse wait metadata, or exponential backoff. Meetup GraphQL requests wait 60 seconds and retry indefinitely while HTTP 429 continues. Pretix and Discourse wrapper errors stop the CLI; Meetup GraphQL logs other non-200 responses and returns an empty object without retrying.
- **Connection pooling:** Reusable `requests.Session` clients pool connections across API requests.

### Logging

- Python `logging` module, logger name `ansible_meetups`.
- Level: `INFO` by default.
- Format: `%(asctime)s - %(levelname)s - %(message)s`.
- Error responses: log at `ERROR` with status code + truncated body (200 chars max).
- Failures where script can continue: log at `WARNING`.

### Type Safety

- `from __future__ import annotations` in all files.
- Full type annotations on all function signatures (parameters + return types, including `-> None`).
- API wrappers return JSON objects and raise `ApiError` on failure; create/read operations require a JSON object response.
- Pyright with `typeCheckingMode = "standard"` (must pass with zero errors).
- Frozen slotted dataclasses for data models.

### Code Quality

- **Formatter:** `ruff format` (line-length 120).
- **Linter:** `ruff check` with rules `E`, `F`, `B`, `S`, `T20`, `DTZ`, `UP`, `SIM`, and `G`.
- **Per-file ignores:** test assertions (`S101`); event social-copy output and long lines (`T201`, `E501`); the Meetup Pro credential example (`S105`); and long organiser export output (`E501`).
- **Import ordering:** CI does not run a separate isort check.

### Testing

- **Framework:** pytest with `testpaths = ["tests"]`.
- **Organization:** Class-based (`Test<Feature>`), methods named `test_<verb>_<condition>`.
- **Coverage areas:**
  - `CityInfo.slug`: accepts lowercase ASCII letters and rejects non-matching forms such as hyphenated slugs.
  - `CityInfo` frozen: immutability enforcement.
  - `get_city`: exact lowercase match, rejects mixed-case and unregistered slugs, partial matches, empty strings, and surrounding spaces.
  - City registries in `tools/common/cities.py`: active cities resolve by slug, archived cities do not; required fields and coordinates validate; active country names match the expected set; sections stay sorted; accepted Unicode spellings are preserved; active and archived slugs do not overlap.
  - Pretix URL building: trailing slashes, query strings, double slashes, empty endpoint.
  - Discourse URL building: slash stripping, nested paths.
  - `pre_flight_checks`: both vars set, missing discourse key, `require_discourse=False`.

### Dependencies

- **Runtime:** `requests>=2.32` and `PyJWT[crypto]>=2.10` (used by the temporary Meetup Pro OAuth exporters).
- **Development group:** `pyright>=1.1`, `pytest>=8`, `ruff>=0.11`, and `types-requests>=2.32`.
- **Documentation group:** `mkdocs>=1.6` and `mkdocs-ansible>=0.1`.
- **Package manager and lock:** uv with `uv.lock`; `tool.uv.package = false`, so this tools-and-docs repository is not built as an installable Python package.
- **Python:** `>=3.13`.
- **CLI layout:** Active tools are Python modules under `tools/common/`, `tools/events/`, `tools/environment/`, `tools/attendees/`, and `tools/meetup_pro/`. The existing `tools/cfgmgmtcamp/` utility is separate from the Meetup tool workflows.
- **Docstrings:** Python functions and methods should use Google-style docstrings where appropriate; CI does not run a docstring-specific checker.
- **Discourse theme component:** Event JSON-LD source and metadata are maintained in this repository at `discourse-theme/event-jsonld/`.

### Continuous integration

GitHub Actions uses `astral-sh/setup-uv` to select Python 3.13, then runs `uv sync --locked --all-groups`. On pull requests and pushes to `main` or `master`, it runs `pytest`, Ruff lint and format checks on `tools/` and `tests/`, Pyright on `tools/`, `mkdocs build --strict`, and zizmor workflow analysis. The city-registry tests run as part of `pytest` and check required field types, float coordinates with valid finite ranges, and unique city slugs within both source sections and combined `CITIES`. CI does not build a Python wheel.

---

## 10. Checkout Experience Configuration

For events created from the current Meetup template, the public Pretix shop and embedded widget require an Ansible Forum sign-in before order placement. The checkout displays a sign-in step, redirects the attendee through DiscourseConnect, then returns to the selected tickets with the cart intact. The plugin creates or retrieves a Pretix customer account by stable Forum user ID, links the customer to the cart/order, and records the Forum-authenticated customer session. Pretix checks this step server-side before order confirmation, so password login alone cannot satisfy it. Invalid, cancelled, expired, and replayed callbacks fail closed.

After sign-in, the checkout shows the event name, a single editable full-name field, and the RSVP action. There is no email confirmation, payment, invoice-address, or copy-answers step. The attendee receives a confirmation email with the QR code and ICS calendar attachment. Organizer-issued orders through Pretix admin or API remain administrative actions and do not use public checkout enforcement.

**Name Behavior:**
- Pre-populated from DiscourseConnect `name` field during sign-in.
- User CAN edit their name during Pretix checkout.
- Edits are stored ONLY in Pretix. The Discourse profile is NEVER modified.
- Uses `name_scheme: "full"` — single text field, not given/family split.

**The checkout settings are enforced on the template and inherited by cloned events; see the master template table in Section 3.3. The event creation workflow also adjusts the event quota to the requested capacity.**

---

## 11. Implicit Assumptions & Shortcuts

### Retry boundaries

Pretix requests and non-429 Forum/Meetup failures are not retried. Forum API requests retry HTTP 429 at most three times after the initial attempt; if rate limiting persists, the command fails. Meetup GraphQL waits 60 seconds and retries HTTP 429 indefinitely; other non-200 responses are logged and produce an empty object. There is no general retry queue or circuit breaker.

### Recovery after Partial Failure

`create_event.py` validates configuration and remote prerequisites before mutation. When `--forum` is enabled and Pretix event creation fails after the Discourse topic was created, it attempts to delete that topic. If cleanup fails, an operator must remove the orphan before retrying. Later API failures can still leave a partially configured event and must be resolved before announcing it.

The script aborts on API errors. Review the event and, when `--forum` was used, the Forum topic before announcing it; later mutations can leave partially configured resources that require operator repair.

### Partial Pagination

The `teams` list endpoint is paginated via `pretix_list_all`. Other list endpoints (`items`, `quotas`, `event_meta_properties`) still assume results fit in a single page (<50 results). At scale, these may need migration to `pretix_list_all`.

### Template Must Exist Before Event Creation

`create_event.py` passes `clone_from=ansible-meetup-template-v6` as a query parameter. It checks that the template exists before mutation. Run `provision_environment.py` to create or reconcile it.

### Hardcoded Cities Registry

The `CITIES` tuple is defined in `tools/common/cities.py` as `MEETUP_PRO_CITIES + ADDED_CITIES`. Add an active Meetup Pro city to `MEETUP_PRO_CITIES`; add another active city, including a reactivated archived location, to `ADDED_CITIES`. `ARCHIVED_CITIES` is reference data only and is not provisioned. Adding an active city requires a code change and deployment in this repo, followed by provisioning of its Forum group and Pretix team. The auth plugin resolves city teams dynamically and requires no city-specific code change or release. There is no database, config file, or API for dynamic city management.

### Social Media Output

Social media copy is printed to stdout. There is no file output, clipboard integration, or API posting. The operator manually copies and pastes into each platform.

### Event Duration Fixed at 3 Hours

`create_event.py` hardcodes `end_dt = dt + timedelta(hours=3)`. There is no CLI argument for event duration.

### Currency

All events use `"currency": "USD"` (inherited from the template). No per-city currency configuration exists. Since all events are free, this only affects display on confirmation emails.

---

## 12. Open Questions & Clarifications

### Q1: Partial Failure Compensation

With `--forum`, the script attempts compensating cleanup if Pretix event creation fails. If the cleanup API call also fails, delete the topic manually before retrying. Unknown Pretix event state is fatal and never treated as absence.

### Q2: Scale & Pagination

**How many cities will this system support at maturity?** The current implementation performs sequential reconciliation. See “Partial Pagination” above for list-endpoint limits to consider as the city count grows.

### Q3: Cities Registry Storage

Who adds new cities? Should the registry be:
- **Hardcoded** (current) — requires code deployment for each new city.
- **Config file** (YAML/JSON) — editable without code changes.
- **Discourse-driven** — auto-discover cities from existing `meetup-organisers-*` groups.
- **Database** — for API-managed CRUD.

### Q5: Event Duration

Event duration is hardcoded at 3 hours. **Should the rebuild accept a `--duration` CLI argument?** Most meetups are 2-3 hours, but unconferences or all-day workshops may need longer.

### Q6: Pretix staff team

The provisioner creates `Ansible Meetup Staff` with access to all meetup events. Only Pretix admins manage its membership. The Forum contains no `meetup-admin` or `meetup-staff` groups, and the auth plugin never maps Forum groups to this team.

### Q7: Pretix API Rate Limits

What are the Pretix instance's API rate limits? `provision_environment.py` makes multiple API calls per city during reconciliation. At 50 cities, that's hundreds of sequential requests. **Do we need request throttling or backoff?** What about the Discourse API rate limits?


## Canonical documentation

This specification is maintained in the Ansible Meetup documentation repository. When requested with `--forum`, the Forum event topic is the canonical event information page. It links to Pretix for RSVP, and Pretix stores a backlink to the Forum topic; event details do not synchronize between the systems.
