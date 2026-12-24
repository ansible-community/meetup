# Meetup tooling specification

---

## 1. Executive Summary

The Ansible Community events tooling supports community-owned Meetups using two external systems. Meetup Pro migration utilities are temporary and documented separately under [Meetup Pro migration guides](../community-team/meetup-pro/member-migration.md).

- **Pretix** (self-hosted, open-source): Event ticketing, RSVP, QR code generation, check-in, and attendee management. Pretix stores no passwords and has no native user registration.
- **Discourse** (`forum.ansible.com`): Identity provider (SSO), community discussion, event agenda hosting, group permissions, and moderation. Discourse is the single source of truth for user identity.

The platform provides:

1. **Zero-friction RSVP** for free community meetups via Discourse SSO into Pretix.
2. **Regional isolation** so local organizers can only see their own city's attendee data.
3. **Template-driven consistency** so every meetup worldwide has identical checkout settings, branding, and QR code delivery.
4. **Community-first event pages** where the Forum topic is the canonical event information page and Pretix handles RSVP and attendee management.
5. **Direct event links** from Luma to Pretix RSVP and the Forum discussion.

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
| `PRETIX_URL` | No | `https://rsvp.ansible.com` | Pretix base URL. Non-local URLs must use HTTPS. Set `http://localhost:8000` explicitly for local development. |
| `PRETIX_API_TOKEN` | Yes | None | Pretix API authentication. |
| `DISCOURSE_API_KEY` | For Forum operations | None | Discourse API authentication. |

`DISCOURSE_URL=https://forum.ansible.com`, `DISCOURSE_API_USER=system`, the API timeout, and the User-Agent are constants in the shared library, not environment variables.

Scripts that call `pre_flight_checks(require_pretix=True)` verify the Pretix token against a read-only `GET events/` request before starting their workflow. This confirms that the token is accepted and can read the organizer event inventory; it cannot prove create or update permissions without a mutation. Scripts that do not use Pretix pass `require_pretix=False` and skip this check.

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

### Combined community report

`tools.reports.generate_all` requires Forum and Pretix API access. It lists Pretix events linked through `meta_data.forum_topic_url`, follows pagination for customer and order inventories, and reports paid or pending orders as RSVPs (one order per RSVP). Per-event attendee rows map Pretix customer `external_identifier` values in the `forum:{user_id}` format to Forum users. The report uses Forum profile dates and current meetup group memberships, and does not render attendee email, name, or order identifiers. RSVP-to-attendance and event-driven membership changes are not inferred; those require check-in records and a retained baseline.

### 3.3 Master Template

A hidden Pretix event (`ansible-meetup-template-v6`) that is never published. All new meetup events are cloned from it via the Pretix API's `clone_from` parameter.

**Template Settings (enforced on every run of day0):**

| Setting | Value | Purpose |
|---|---|---|
| `max_items_per_order` | `1` | One RSVP per person |
| `invoice_address_asked` | `False` | Free events — no billing |
| `attendee_names_asked` | `True` | Collect real name at checkout |
| `attendee_names_required` | `True` | Name is mandatory |
| `redirect_to_checkout_directly` | `True` | Go straight to checkout after adding the free RSVP |
| `attendee_emails_asked` | `False` | Email comes from SSO |
| `order_email_asked_twice` | `False` | No email confirmation step |
| `ticket_download` | `True` | Make RSVP ticket PDFs available |
| `mail_attach_tickets` | `True` | Attach ticket PDFs to order emails |
| `mail_attach_ical` | `True` | Attach an `.ics` calendar snapshot to order emails |
| `payment_term_last` | `null` | No payment deadline (free) |
| `pretix_discourse_auth_require_checkout_sso` | `True` | Require Forum sign-in before attendee orders |

```text
New to the Ansible community?
Welcome: https://forum.ansible.com/t/welcome-to-the-ansible-community/5
Get help: https://forum.ansible.com/c/help/6/none
Ansible project updates: https://forum.ansible.com/c/project/7
Bullhorn newsletter: https://forum.ansible.com/c/news/bullhorn/17
```

Email content is not exposed by the public event settings API, and PDF plugin/provider activation is not managed by the provisioner. Set up the template and update existing events. For PDF tickets, enable **PDF ticket output** in **Settings → Plugins**, then enable it under **Settings → Tickets → Download formats**. Confirm the layout includes the ticket-secret QR code for Pretix Device. Template changes apply to future clones only. The RSVP item must have `generate_tickets: true`; `ticket_download` and `mail_attach_tickets` alone do not generate a PDF.

Email subjects and bodies are configured in **Settings → E-Mail → E-mail content**. Set the **Free order**, **Placed order**, and **Order requires approval** subjects to `{event}`. Include the community links above, the live calendar URL `https://rsvp.ansible.com/ansible-meetups/{event_slug}/ical/`, and the event's Forum post URL. `{event_slug}` is available as a placeholder; the Forum URL is not. The attached `.ics` is a snapshot, while `/ical/` provides the live calendar feed.


**Template Event Properties:**

| Property | Value |
|---|---|
| Slug | `ansible-meetup-template-v6` |
| Name | `TEMPLATE: Standard Meetup` |
| Live | `False` (never published) |
| Public listing | `False` |
| Timezone | `UTC` |
| Currency | `USD` |
| Plugins | `pretix_discourse_auth` is enabled; provisioning preserves other enabled plugins |
| Default Item | `RSVP` — price `0.00`, `active: True`, `admission: True`, `generate_tickets: True` |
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
**Phase 3: Pretix Template**

5. Create or reconcile template event:
   - Find the exact template slug in the paginated event list.
   - If absent:
     - `POST /api/v1/organizers/ansible-meetups/events/`
     - Payload sets the name, slug, `live=false`, `is_public=false`, `timezone="UTC"`, currency, and start date.
   - On every run, reconcile `live=false`, `is_public=false`, and `timezone="UTC"`.
   - Do not send or verify `is_template`: Pretix's public event API does not expose that field. The private event is used as the clone source by its stable slug through `clone_from`.

6. Enforce template settings:
   - `PATCH /api/v1/organizers/ansible-meetups/events/ansible-meetup-template-v6/settings/`
   - Payload: See "Master Template Settings" in Section 3.3.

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

Run `uv run python -m tools.environment.check_setup` to inspect local credentials, Pretix and Forum API access, managed resources, and template configuration. It checks that the Forum API identity is available and not suspended or silenced. It does not check organizer-group membership; Forum admins manage that externally, and the provisioning command checks the named organizer's membership in both `meetup-all-organizers` and the city's `meetup-organisers-{city}` group.

The Pretix `GET teams` endpoint is permission-gated by `organizer.teams:write`, so a successful request verifies that permission for the configured API token. The checker does not validate an individual staff member's email; each staff member's Pretix control-panel account is created by their own Forum SSO login. Required write permissions that cannot be established without mutation are listed by name as `MANUAL`: `organizer.settings.general:write`, `organizer.events:create`, `event.settings.general:write`, and `event.items:write`. Forum write access is also `MANUAL`; the checker never probes write endpoints.

Pretix teams do not require Pretix-managed 2FA. Privileged SSO logins require Forum 2FA through the signed DiscourseConnect assertion, independently of Pretix team settings.

### 4.2 Forum-first event workflow (`tools.events.create_event`)

**Purpose:** Keep the human-authored Forum post as the source of truth. The CLI prints a Markdown draft for the organizer to review and post manually in the Forum category they choose. Community Team members own API credentials and approve Pretix/Luma provisioning.

#### Stage 1: Organizer prepares the Forum Markdown

`--draft` prompts for event details and prints raw Markdown to stdout. It never calls the Forum API. The organizer reviews and manually creates or edits the Forum post in the chosen category. During provisioning, the named organizer must belong to both `meetup-all-organizers` and the city's `meetup-organisers-{city}` group.

```console
uv run python -m tools.events.create_event --draft
uv run python -m tools.events.create_event --draft --organiser alice --city london --date 2027-03-12T18:00 --capacity 80
```

The interactive prompts are organizer username, registered city slug, event name, local start, local end, IANA timezone, capacity, venue, agenda, and CFP instructions. City input is lowercased before registry validation and storage, so `London` and `london` both resolve to `london`. Flags can supply organizer, city, start (`--date`), capacity, and venue. The script prints the complete Markdown and exits without making API requests.

Example prompt sequence (the script then prints the complete Markdown, including the Event block and hidden metadata):

```text
Organizer's Forum username: alice
City slug (choose a registered city): london
Event name [Ansible Meetup London]: Ansible Meetup London
Local start date/time (YYYY-MM-DDTHH:MM): 2027-03-12T18:00
Local end date/time (YYYY-MM-DDTHH:MM) [2027-03-12T21:00]: 2027-03-12T21:00
IANA timezone [Europe/London]: Europe/London
Capacity: 80
Venue (or 'To be announced') [To be announced]: Community Hall
Agenda (optional; can be edited in the Forum post): Welcome, two talks, and community networking.
CFP instructions (optional; can be edited in the Forum post): Reply with a title, short abstract, and one-line speaker bio.

Raw Forum Markdown (not posted):
...
```

**Validation:** The city slug must resolve to the canonical city registry; username syntax is checked. Capacity must be a positive integer. Start/end must be local ISO date-times without offsets, the end must follow the start, the IANA timezone must exist, and ambiguous or nonexistent DST wall times are rejected. Draft generation does not require API credentials or write to the Forum.

The hidden editable HTML comment `meetup-event-meta:v1` stores the lowercase city slug, capacity, organizer, Pretix URL, and Luma URL. Discourse renders it as a comment while organizers can edit it. The Event block carries the event name/date/time; the topic title and first level-two heading must match its name.

#### Stage 2: Human review of the Forum post

The organizer and Community Team review the manually created or edited post. Check that the title matches the Event block and that its displayed date/time/timezone are right; the agenda may still be in progress during draft provisioning; the `### Call for proposals` or `## Share your story` section explains how to submit a proposal; venue/access details are clear; and the city, capacity, and organizer metadata are correct. Agenda and CFP quality remains a human judgment; the script rejects empty and obvious CFP placeholders but does not validate the agenda. Complete and review the agenda before announcing the event. The draft can be in any Forum category. Forum-first provisioning reports its category ID and Events-tree membership; it does not probe anonymous public readability. Keep the post outside Events until its Pretix RSVP link is present and tested. Moving it into a public Events category can notify thousands of users and is a human release gate.

#### Stage 3: Community Team provisions Pretix and staged Luma

First run a read-only plan:

```console
uv run python -m tools.events.create_event --forum-topic https://forum.ansible.com/t/london-meetup/12345
```

After reviewing the plan and the Forum post, run:

```console
uv run python -m tools.events.create_event --forum-topic https://forum.ansible.com/t/london-meetup/12345 --apply
```

`--apply` still requires an interactive `y` confirmation. The command requires Forum, Pretix, and Luma credentials. Before reading the Forum source, it verifies the Pretix template exists, has the `pretix_discourse_auth` plugin, and requires Forum SSO checkout. It then validates the HTTPS Forum topic URL, exactly one Event block, required name/start/end/timezone attributes, timezone/DST rules, matching topic title and first H2, non-placeholder CFP, registered city, positive capacity, organizer membership in both `meetup-all-organizers` and the city's `meetup-organisers-{city}` group, opening-post authorship, city team, and Luma calendar scope before writing. The agenda is not validated while the Forum post is in draft. The draft may be in any category; the plan reports its category ID and Events-tree membership. New Luma events stay private until a human publishes them. Independent Forum checks appear together under Passed, Failed, and Skipped headings; failed checks show the actual (`Got`) and required (`Expected`) values on separate lines.

Pretix is matched by the Forum URL stored in event metadata so retries can recover after a partial run. The command clones the configured template, sets the schedule and capacity, publishes the event, and grants the city team order/check-in permissions. Checkout requires Forum SSO, redirects directly to checkout, skips invoice-address collection, and requires attendee names. The command reconciles the per-event success page, RSVP item, and email attachment settings, plus event name, schedule, timezone, and plugin list. Email content and PDF plugin/provider activation remain manual; see Section 3.3. It writes the Pretix and Luma links to Forum metadata and the opening post. Luma events are created as private and registration remains closed. A human makes a Luma event public after reviewing the Forum and Pretix links; later syncs preserve that visibility choice.

If a write fails, stop and inspect the printed error and service state before retrying. Pretix can be recovered through its Forum backlink, and Luma can be recovered through its Forum URL in the description. Never create a second event manually before checking those links.

#### Stage 4: Community Team releases the Forum post and Luma listing

A Community Team member verifies the Pretix registration page, capacity, Forum-to-Pretix RSVP link, and private Luma event. Test the direct Luma URL signed out. Luma `visibility: private` keeps the event unlisted from calendars while allowing access by direct link. `registration_open` remains `false`, so Luma does not accept registrations. Keep the topic outside Events during these checks; moving it under Events may notify thousands of users. A public Sandbox topic remains in the draft/test phase.

Only after the Pretix RSVP link and Luma link are verified in the Forum draft, a Community Team member moves the Forum post under the appropriate Events category. A human then reviews the Luma page and changes **Overview → Visibility & Discovery → Change Visibility** to Public. Keep Luma RSVP closed. The sync can still be used to reconcile event details; it does not change visibility and will preserve the human’s public release. New events are always created private.

#### CLI options

| Argument | Use | Validation |
|---|---|---|
| `--draft` | Prompt for event details and print raw Forum Markdown | Interactive terminal; never writes to Forum |
| `--organiser USERNAME` | Supply organizer account | Syntax check; API group check before creation |
| `--city SLUG` | Supply city prompt answer | Must be present in `CITIES` |
| `--date LOCAL_DATETIME` | Supply start prompt answer | Local `YYYY-MM-DDTHH:MM[:SS]`, no offset |
| `--capacity INTEGER` | Supply capacity answer | Positive integer |
| `--venue TEXT` | Supply venue answer | Free text |
| `--forum-topic URL` | Validate and plan from a Forum source | HTTPS `forum.ansible.com` topic URL in any category; reports the category and creates the Luma event as private; mutually exclusive with draft-only details |
| `--apply` | Provision Pretix and Luma from the Forum post | Requires `--forum-topic`, TTY, and explicit confirmation |

The tool never creates Forum topics. Use `--draft` to print Markdown, post it manually, then review and use `--forum-topic`.

### 4.3 Forum Events to Luma Sync (`tools.events.sync_luma`)

**Purpose:** Review and synchronize eligible topics from the Events category and its subcategories to the Ansible Community Luma calendar. This is a separate tool from Pretix event creation and applies to event topics of every type, not only Meetup topics.

**Current operating mode:** Manual testing only. No scheduled or background runner is configured. Running without `--apply` is a read-only plan. Applying changes always displays the plan and requires a terminal confirmation; `--select` can limit changes to selected Forum topic IDs.

Run from the repository root after configuring `DISCOURSE_API_KEY` and `LUMA_API_KEY`:

```console
uv run python -m tools.events.sync_luma
uv run python -m tools.events.sync_luma --preflight-only
uv run python -m tools.events.sync_luma --apply --select 46470 46320
uv run python -m tools.events.sync_luma --select 45418 --verbose
uv run python -m tools.events.sync_luma --calendar-settings
uv run python -m tools.events.sync_luma --calendar-settings --apply
```

**Pre-flight:** Before building a plan, verify that the Forum credentials can read Events category 8 and its descendants, that the API user can edit an opening post, that the Luma key is valid and scoped to the `ansible-community` calendar, and that the calendar event inventory is readable. The Luma API does not expose a non-mutating create/update permission probe; the key's calendar scope is the basis for those write permissions. `--preflight-only` performs these checks and exits without building a plan or writing data.

**Plan and apply behavior:**

- The plan lists every Forum topic found in category 8 and nested subcategories, with an inferred type (`meetup`, `conference`, `meeting`, `virtual event`, `recurring`, or `other`) and a proposed action. It maps explicit Forum format tags such as `virtual-event` to Luma’s `virtual` tag; otherwise, a structured or specific venue is used to identify in-person events. Unknown formats do not remove existing tags.
- The exact title `Announcing Our Official Code Freeze Schedule & Process` is excluded.
- The default event-date window is events starting in the previous 30 days and all future events. Older events show `skip: outside date window`, except a linked Luma event with a changed Forum start, end, or timezone. Schedule changes always sync so Luma cannot retain stale event times.
- `--select TOPIC_ID ...` accepts space-separated or comma-separated topic IDs. Pre-flight fetches the category tree and selected topic details, confirms every selected topic belongs to category 8 or a descendant, and checks that its opening post is editable. The plan uses those selected topic details without crawling the full category topic list. Explicitly selected topics bypass the normal date window without an age warning or prompt. Missing date/time/timezone metadata and recurring-event skips still apply.
- Applying requires `--apply`; after the full plan is displayed, the CLI asks for confirmation. No non-interactive or scheduled apply mode is provided during testing.
- The Forum-first provisioning plan prints ❓ reminders for per-event location and Auto display checks, human-controlled visibility, and the one-time per-calendar cover and social-preview settings.
- `--calendar-settings` is a separate calendar-only plan. It shows the current and desired values for the supported calendar fields; adding `--apply` asks for confirmation, updates only changed fields, and reads them back to verify. It sets the calendar title to `Ansible Community`, keeps the approved avatar/tint and Forum/YouTube links, clears the calendar location, and defaults new events to private with the guest list and feedback email disabled. Calendar cover and social-preview images remain UI-managed because the API update request does not expose those fields.
- Plans use a separate heading for each event and list the current and proposed values for every field an update would change. Description comparison ignores Markdown presentation changes (headings, emphasis, whitespace, horizontal rules, and relative-link markup) while retaining absolute link destinations; a meaningful description change prints a readable Luma-to-Forum diff.
- Topics without a usable event start date/time and IANA timezone, or whose opening posts the API user cannot edit, are skipped with a reason. Event dates are parsed from the `[event]` block in Discourse's `/raw/{topic_id}` response. `--verbose` prints the exact opening-post text inspected for each topic.
- Recurring topics are classified and skipped during the test phase. No Luma recurrence series are created.
- Luma registration is always closed with `registration_open: false`. A topic needs a visible Pretix RSVP link before it can create or update a Luma event; the sync skips otherwise. The top and bottom of the Luma description each show a direct Pretix RSVP link and a Forum link for updates and discussion. Promotion copy links to the Forum post, where attendees follow the Pretix RSVP link.
- The general Luma sync uses public-read checks to decide whether it can create or update events from a Forum topic, but does not control Luma visibility. New events are created private; updates preserve the existing visibility so a human can publish or unpublish them. The Forum-first provisioning flow can provision a topic in any category as a private Luma event. Luma registration is always closed.
- Events created or updated by the sync use the standard Luma theme, the Sphinx Ansible Theme teal (`#5bbdbf`), and the Ansible Community logo as the default event cover. They hide the Luma guest list, disable Luma feedback email, and keep Luma registration closed. The Forum source controls the attendee-facing `in-person` and `virtual` calendar tags.
- Forum publication is a human Community Team action and the release gate; the CLI does not move the topic or send Forum notifications. The sync treats HTTP 401, 403, or 404 from its unauthenticated topic JSON check as not public; unexpected status, response, or network errors stop the plan before writes.
- A bold `Venue:` line in the Forum post is sent to Luma as a location lookup when structured location metadata is absent. Luma resolves the query to its top place result. The sync checks whether Luma returned coordinates, and the HTML report checks that an in-person venue is public and mapped. Visually confirm the resolved place is correct before publishing; correct a wrong match in Luma’s location picker. Keep location restriction off for public venues so attendees can see the precise location.
- The tool never deletes or cancels Luma events. Missing, deleted, or untagged Forum topics do not trigger Luma deletion.

**Stateless matching:** No local database is used. The script appends a marked Luma link footer to the Forum opening post and includes the canonical Forum topic link in the Luma description. On each run, it paginates the Forum and Luma event inventories and matches first by Forum topic link in the Luma description, then by the Luma URL saved in Forum metadata or the managed footer. Public URLs containing an Luma event ID are matched directly to the inventory's event ID; other saved URLs are matched by public URL or slug, with entity lookup as a final fallback restricted to the target calendar inventory. If a source-to-Luma match is ambiguous, it skips the topic for review rather than creating a duplicate. If Luma creation succeeds but updating the Forum footer fails, the Forum URL already in the Luma description lets a later run rediscover the event.

**API handling and logs:** The script reuses shared Discourse request helpers, including HTTPS, connection retries, same-origin GET redirect handling, and `429` handling. A separate unauthenticated Discourse client checks whether event topics are publicly readable; it never sends the API key and validates same-origin redirects. HTTP 401, 403, and 404 mean not public; other failures stop the plan before writes. Public-read state is checked again immediately before each apply, and a changed result aborts that action. The sync fetches category 8 once: Discourse's default category topic listing includes topics from descendant categories, then paginates the combined result. Forum pagination detects repeated pages and overlapping topics, verifies a stable reported `topic_count` when provided, confirms the final count, and stops with an error after the shared 1,000-page safety limit. Its Discourse error mode suppresses response bodies. Luma requests are paced below the documented calendar-key limit; the Luma request layer owns its bounded retries, honors `Retry-After`, retries safe reads with backoff, and does not retry ambiguous failed writes. The shared HTTP client has connection retries disabled for Luma so failures are not retried twice. Both inventories use pagination and detect repeated cursors/pages. Logs include pre-flight status, pagination counts, action, Forum topic ID, Luma event ID and URL, Forum link-update status, and duration; successful apply output also prints the public Luma URL and whether the Forum opening post was updated or already current. Response bodies, credentials, and attendee data are not logged.

### 4.4 SSO Authentication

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

Pretix `next` links must stay on the configured host and within the organizer API path. If a TLS-terminated Pretix deployment returns an `http://` next link for the same host, the client upgrades it to the configured HTTPS origin before sending the API token. Other hosts, ports, and paths are rejected.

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
| `GET` | `events` | Check existence among events visible to the configured API token |
| `POST` | `events?clone_from={template}` | Create event cloned from the template |
| `PATCH` | `events/{slug}` | Update event (publish, set name) |
| `PATCH` | `events/{slug}/settings` | Update template checkout settings |
| `GET` | `events/{slug}/items` | List ticket items |
| `POST` | `events/{slug}/items` | Create ticket item |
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
| `PUT` | `posts/{id}.json` | Add verified Pretix/Luma links to the existing opening post |
| `GET` | `t/{id}.json`, `raw/{id}` | Validate the topic, author, metadata, and event content |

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
| `--city` | City slug, lowercased then checked against the canonical registry | Reject unknown slugs before Forum write |
| `--date`, Event `start`/`end` | Local ISO date-time with no UTC offset; end later than start; no ambiguous/nonexistent DST time | Shared local-time and IANA timezone validation |
| `--capacity` / hidden metadata | Positive integer | CLI parse and Forum source validation |
| `--organiser` | Valid Forum username in `meetup-all-organizers` and the city's `meetup-organisers-{city}`; must own opening post | Both Forum group checks and post-author check |
| Forum title/Event `name` | Exactly one Event block; topic title and first H2 match `name` | Forum source validation |
| Event schedule | Parsed from the Event block; end later than start, IANA timezone valid, DST gaps/folds rejected | Forum source validation |
| CFP | Nonempty and obvious placeholders rejected; clarity is human-reviewed. Agenda is not validated during draft provisioning and must be reviewed before announcement. | Forum source validation and review checklist |
| RSVP link | Pending placeholder before provisioning; then visible Pretix URL must equal hidden metadata | Forum source validation |
| `--forum-topic` | HTTPS `forum.ansible.com` topic URL in any category | URL parser and Forum topic lookup |
| `--apply` | Boolean flag | Requires `--forum-topic`, an interactive terminal, and explicit confirmation |

### SSO Security

The separate `meetup-pretix-discourse-auth` plugin owns SSO signature, nonce, rate-limit, and session security.

### Log Sanitization

- API error response bodies truncated to 200 characters: `resp.text[:200]`.
- API tokens are in headers only, never in URLs or log messages.
- Requests exception messages do not include request headers.

### Attack and Misconfiguration Model

- A Pretix lookup returning an error or unknown status is never treated as proof that an event does not exist; the operation stops with `ApiError`.
- A city slug must match `^[a-z]+$`, be registered in `CITIES`, and equal its Pretix team display-name suffix normalized with Unicode NFKD, retaining only ASCII letters and lowercasing (`New York` → `newyork`, `São Paulo` → `saopaulo`). Update and deploy this tooling registry before provisioning or event creation. The auth plugin is city agnostic and resolves existing city teams dynamically; adding a city requires no edits or release in `pretix-discourse-auth`.
- The auth plugin accepts only exact `^meetup-organisers-([a-z]+)$` Forum group claims for city access. Staff privileges come only from Pretix's `Ansible Meetup Staff` team or Pretix-managed `is_staff`; Forum claims cannot grant them. Organizer, staff-team, and Pretix staff accounts require a signed `confirmed_2fa=true` assertion. Every claimed organiser group must resolve to a unique Pretix team or that organizer login is denied; missing teams, duplicate teams, and normalization collisions fail closed.
- The auth callback limits requests to 10 weighted attempts per client IP per 60 seconds; signature and nonce failures count twice. Rate-limit state uses the shared Pretix cache and fails closed if the cache is unavailable.
- Discourse groups are reconciled by name on every provisioning run. Organiser groups are hidden (level 4), have staff-only member lists (level 3), allow private messages from Everyone (`messageable_level=99`), and are managed by Forum admins; attendee groups and their member lists are staff-only (level 3). Organiser group permissions and moderator assignments are removed from every category except that group's own city subcategory. City Pretix teams are reconciled to the exact canonical event slug pattern; the Pretix-only staff team retains access to all events and is never populated by Forum claims. Provisioning errors are fatal.
- New city categories receive a useful About-topic description with public and private contact actions. Existing category descriptions are manually maintained and are not reconciled, so provisioning does not overwrite an existing About post.
- Non-local `PRETIX_URL` values must use HTTPS so API tokens are not sent over cleartext HTTP.
- Pretix session expiry is controlled by Pretix core, not its organizer API. The auth plugin disables “keep me logged in” and sets a browser-session cookie; Pretix core enforces its configured relative idle timeout (three hours in this deployment) and 12-hour absolute limit. Changing the absolute limit requires a Pretix server override, so `provision_environment.py` does not attempt to set an unsupported API field.

---

## 7. Forum Post Template

The CLI prints Markdown for the organizer to post manually in the chosen Forum category. The post includes one Discourse Event block with `start`, `end`, `timezone`, and `name`, followed by one hidden editable `meetup-event-meta:v1` HTML comment. The comment stores the lowercase city slug, capacity, organizer username, Pretix URL, and Luma URL. The generated post has no duplicate Details table; the Event block displays the schedule. Topic validation groups pass/fail/skip rows for the Forum topic, schedule, metadata, organizer, post title, CFP, and RSVP checks. It reports all independent failures together with a final summary; fix the failed rows before retrying. The agenda is not validated during draft provisioning.

The body includes Venue, Agenda, Call for proposals, RSVP, accessibility/travel prompts, and Code of Conduct. The agenda may be incomplete during draft provisioning; complete and review it before announcement. The CFP section heading must be `### Call for proposals` or `## Share your story`. Humans remain responsible for deciding whether the agenda is clear and the CFP instructions make sense. The title must match the Event block name.

Before provisioning, RSVP shows a placeholder. The provisioning command replaces it with the Pretix link and fills Pretix/Luma metadata. No social-share section or composer links are added. The Event block remains the authority for date/time; the source post remains the authority for details and event description.

---

## 8. Event Link Behavior

The Forum post is the event discussion and update page. Its visible Pretix link is the RSVP route. The Luma page links directly to Pretix and the Forum at both the top and bottom of its description. The event tooling does not generate social-share copy or composer links.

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
- **Per-file ignores:** test assertions (`S101`); event CLI output and long lines (`T201`, `E501`); the Meetup Pro credential example (`S105`); and long organiser export output (`E501`).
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
  - `pre_flight_checks`: both vars set and Pretix inventory read, missing discourse key, `require_discourse=False`, invalid Pretix token rejected before workflow work.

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

The Pretix public shop and embedded widget require an Ansible Forum sign-in before order placement for events cloned from the current Meetup template. Pretix redirects attendees through DiscourseConnect and returns them to the selected event with the cart intact. The plugin creates or retrieves the Pretix customer from the stable Forum user ID and binds that customer to the cart and order. Pretix checks sign-in server-side before confirming an order; a Pretix password login alone does not satisfy the requirement. Invalid, cancelled, expired, and replayed callbacks fail closed.

After sign-in, checkout shows the event name, required editable attendee name fields in the format configured by Pretix, and the RSVP action. There is no email confirmation, payment, invoice-address, or copy-answers step. The attendee receives a confirmation email with a PDF ticket and an `.ics` calendar attachment. The `.ics` is a point-in-time attachment; for automatic date/time updates, attendees can subscribe to the Pretix event's `/ical/` URL, with refresh timing determined by their calendar app. Organizer-issued Pretix admin/API orders remain administrative actions and do not use public checkout enforcement.

**Name Behavior:**
- Pre-populated from the DiscourseConnect `name` field during sign-in.
- User CAN edit their name during Pretix checkout.
- Edits are stored ONLY in Pretix. The Discourse profile is NEVER modified.

**The checkout settings are enforced on the template and inherited by cloned events; see the master template table in Section 3.3. The event creation workflow also adjusts the event quota to the requested capacity.**

---

## 11. Implicit Assumptions & Shortcuts

### Template Must Exist Before Event Creation

`create_event.py` passes `clone_from=ansible-meetup-template-v6` as a query parameter. It checks that the template exists before mutation. Run `provision_environment.py` to create or reconcile it, including the Forum SSO plugin and required checkout setting.

### Hardcoded Cities Registry

The `CITIES` tuple is defined in `tools/common/cities.py` as `MEETUP_PRO_CITIES + ADDED_CITIES`. Add an active Meetup Pro city to `MEETUP_PRO_CITIES`; add another active city, including a reactivated archived location, to `ADDED_CITIES`. `ARCHIVED_CITIES` is reference data only and is not provisioned. Adding an active city requires a code change and deployment in this repo, followed by provisioning of its Forum group and Pretix team. The auth plugin resolves city teams dynamically and requires no city-specific code change or release. There is no database, config file, or API for dynamic city management.

### Currency

All events use `"currency": "USD"` (inherited from the template). No per-city currency configuration exists. Since all events are free, this only affects display on confirmation emails.

---

## 12. Operational Assumptions & Remaining Questions

### Partial failure recovery

The Forum-first flow is designed for idempotent retry using the Forum backlink in Pretix metadata and the Forum topic URL in Luma description. Operators still inspect every service after an interrupted write and before releasing the Forum topic. Unknown Pretix/Luma state is never treated as absence.

### Scale & pagination

**How many cities will this system support at maturity?** The current implementation reads paginated inventories and reconciles events sequentially; monitor API latency and rate limits as the city count grows.

### City registry

Who adds new cities? Should the registry be:
- **Hardcoded** (current) — requires code deployment for each new city.
- **Config file** (YAML/JSON) — editable without code changes.
- **Discourse-driven** — auto-discover cities from existing `meetup-organisers-*` groups.
- **Database** — for API-managed CRUD.

### Pretix staff team

The provisioner creates `Ansible Meetup Staff` with access to all meetup events. Only Pretix admins manage its membership. The Forum contains no `meetup-admin` or `meetup-staff` groups, and the auth plugin never maps Forum groups to this team.

### Pretix API rate limits

What are the Pretix instance's API rate limits? `provision_environment.py` makes multiple API calls per city during reconciliation. At 50 cities, that's hundreds of sequential requests. **Do we need request throttling or backoff?** What about the Discourse API rate limits?


## Canonical documentation

This specification is maintained in the Ansible Meetup documentation repository. For the Forum-first workflow, the Forum topic is the canonical event information page and Pretix stores its backlink. The Forum Event block is authoritative for name and schedule; service URLs and capacity are recorded in editable hidden Forum metadata. Pretix remains the RSVP service; Luma is a discovery listing with registration closed.
