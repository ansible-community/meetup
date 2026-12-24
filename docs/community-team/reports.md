# Community reports

The combined HTML report is a private, point-in-time community audit. Run it from the `meetup-report-hosts` directory with authorized `DISCOURSE_API_KEY` and `PRETIX_API_TOKEN` credentials configured. Set `LUMA_API_KEY` to include Luma data.

The Luma sections also audit API-visible calendar settings and managed event setup. The report checks event map pins and public venue visibility without printing venue addresses or coordinates; it checks event cover presence, registration, guest-list and feedback settings, plus calendar defaults and branding values. It also fetches native Luma event pages to check embedded theme and tint values. A question mark means the API or page could not verify a setting, so an organizer must review it in Luma. Display mode remains a manual check; keep it on **Auto** so attendee preferences are honored. Cover and social-preview image presence is checked by API, while the actual artwork still needs a visual review.

## Data Explorer query specifications

This section specifies the result columns and relationships expected by reporting and provisioning. The live query in Forum Data Explorer is the source of truth for query logic; this document records only the result contract and how the tooling uses it. Keep nullable values as `NULL` rather than converting them to empty strings, `false`, or zero, unless a query explicitly defines a count that is zero when no related rows exist. The reports distinguish missing values from negative values.

Query 34 attributes invite redemptions. Reporting now runs query 37 (`meetup_group_membership`), query 38 (`meetup-organizers`), and query 39 (`meetup-user-audit`) for membership, organiser review, profile, and badge data. The remaining query specifications below are proposals for future integrations unless stated otherwise. Do not return email addresses or other user profile fields that are not listed here. Query results contain usernames, group memberships, security status, badge status, and invite keys, so restrict execution to authorized Forum administrators and the reporting API identity.

### Query 34 — Meetup invite redemption facts

**Overview (objective)**

Return one row for each invite redemption by the `gundalow` invite account across both Meetup Pro migration invites and World Map invites. Do not filter by invite description or granted group: the report attributes the source by joining each `invite_key` to the invite metadata. Preserve each redemption row; do not collapse to one row per invitee because a person may redeem more than one link.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `invitee` | Identifies the person who redeemed the link; used to count unique invitees and compare redemption with current group membership. |
| `inviter` | The report attributes only links issued by `gundalow`; the code checks this value. |
| `invite_key` | Joins a redemption to its invite metadata. Never display this key in the HTML report. |
| `redeemed_at` | UTC redemption time for daily graph and today/week/month counts. |
| `account_created_at` | Account creation time at redemption, used to classify each migration redemption as new, existing, or unknown. |

**Validation/defaults**

- Return a row per redemption and invite key; retain multiple redemptions by one invitee where they exist. The report performs its own distinct-person and first-redemption calculations.
- `invitee`, `inviter`, `invite_key`, and `redeemed_at` must be present. Return timestamps in UTC. Do not substitute the redemption timestamp for a missing account creation timestamp.
- `account_created_at` may be `NULL`; this produces an unknown account-age classification. Do not default it to the current time.
- `invitee_user_id` may be returned as an extra field for future stable joins, but the current report does not consume it; keep `invitee` because reports match and display usernames.
- The current caller requests at most 10,000 rows and errors if the result reports truncation. Ensure the query remains complete as redemptions grow; query creation alone does not remove this caller-side limit.

**How it's used**

- `tools.reports.audit_attendees.invite_link_redemptions` matches redemption rows to invite metadata, counts unique invitees by invite key and configured group, and builds migration timeline events.
- `tools.reports.generate_all._daily_event_data` and `_period_member_counts` use the timestamps for the graph and progress cards.
- The resulting invitee/group relationship feeds the source-specific “Meetup Pro invite-link members” and “World Map invite-link members” columns, plus the city-link redemption columns. If the `meetup-worldmap` group is absent, its summary reports “⚠ Not provisioned” and leaves membership counts unavailable rather than showing zero.

### Query 37 — Meetup group memberships (`meetup_group_membership`)

**Overview (objective)**

Return current memberships for all meetup attendee and invite-tracking groups, all meetup organiser groups, and the other non-automatic groups occupied by users in an organiser group. This includes the exact `meetup-migrated-attendees` and `meetup-worldmap` tracking groups. This replaces repeated per-group member-list requests and supplies the relationships needed by both reports. Keep the group inventory separate so empty groups are represented there; this query returns membership rows only.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `group_id` | Stable group identity and a reliable join to the group inventory. |
| `group_name` | Identifies attendee, migration, organiser, and other groups in report output and filtering. |
| `user_id` | Stable Forum identity for joining memberships to user audit fields. |
| `username` | Display and invite-redemption matching. Query 39 is joined by stable `user_id`, and Query 38 supplies organiser review state. |
| `active`, `staged` | Returned as extra fields by the current query; the report does not consume them from Query 37. The organiser review table uses Query 38 for these values. |
| `suspended_at`, `suspended_till`, `silenced_till` | Returned as extra fields by the current query; the report does not consume them from Query 37. The organiser review table uses Query 38 for these values. |
| `is_currently_suspended`, `is_currently_silenced` | Returned as extra fields by the current query; the report does not consume them from Query 37. The organiser review table uses Query 38 for these values. |

**Validation/defaults**

- Return one row per `(group_id, user_id)` pair; do not duplicate pairs if a user has multiple membership roles.
- Include groups whose name starts with `meetup-attendee-`, the exact groups `meetup-migrated-attendees` and `meetup-worldmap`, and groups matching the exact regex `^meetup-organisers-[a-z]+$`. Also include memberships in every non-automatic group for users who belong to an organiser group.
- Exclude automatic groups from **both** the named meetup groups and the organiser “all other groups” expansion by checking the Forum's `groups.automatic` value. Do not rely only on a hardcoded system-group name list.
- Membership rows must have non-null group and user IDs, group name, and username. Do not fabricate a membership row for an empty group.
- The report requires `group_id`, `group_name`, `user_id`, and `username`; it uses the IDs to deduplicate organiser memberships and join Query 39. Usernames remain display labels and are used to match invite-redemption data.
- Do not filter users by account or moderation status. Suspended, staged, inactive, and silenced organizer members must remain in the result so they can be reviewed.
- The current query also returns raw `active`, `staged`, `suspended_at`, `suspended_till`, and `silenced_till` values plus `is_currently_suspended` and `is_currently_silenced`; these are not required by the report because Query 38 is its organiser review source. If retained, derive the current-state flags from the corresponding `*_till` value being non-null and later than the query time. A non-null `suspended_at` alone can describe a past suspension.
- `active` is the Forum account activation flag; label it “Activated” or “Not activated” in the review table. It does not, by itself, establish that an account should be removed.
- Do not assume `users.deleted_at` exists. Confirm it in the Forum's Data Explorer schema before referencing it. A deleted user whose user and group-membership records have been removed cannot be discovered from a current `group_users` membership query; tracking deletions requires a retained prior roster or a separate audit/history source.

**How it's used**

- Replaces per-group member-list requests for attendee membership, organiser membership, organiser other-group membership, and invite-redemption membership intersections.
- The report still reads the group directory to retain groups with zero members. Query 37 returns membership rows only, so it cannot represent an empty group.
- Supplies the membership maps built by `tools.reports.audit_organisers.organizer_memberships` and `other_group_memberships`.
- Its user and group IDs are validated and used to build membership maps. Query 38 supplies the organiser review table's status fields; users are deduplicated by `user_id` there.
- Query results must be complete. The current query is a full roster with no parameters; verify that Data Explorer does not truncate its output at the current and expected group/member volume.

### Query 39 — Meetup user profile and badge audit (`meetup-user-audit`)

**Overview (objective)**

Return one row per distinct current user in non-automatic meetup attendee, invite-tracking, and organiser groups. Include the profile dates and badge-award counts required by the combined community report. Query 39 complements Queries 37 and 38: they supply memberships and organiser security/status review, while this query supplies profile dates and badge awards.

**Rationale**

Before Query 39, the report retrieved account creation time once per attendee/migrated user, badge awards once per attendee/migrated user, and profile plus badge data for each organiser. These requests grew with the number of people in the meetup groups. Query 39 now returns the shared user data in one Data Explorer result, keyed by `user_id`, so the report aggregates it against Query 37 memberships without those per-person reads.

Query 38 remains the source for organiser 2FA and review reasons. Do not duplicate its security logic in Query 39; keeping one source of truth avoids different 2FA definitions in different report sections. Query 39 should not return email addresses or other fields that the report does not use.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `user_id` | Stable join key to Query 37's memberships; prevents username changes or multi-group membership from duplicating user data. |
| `username` | Display and validation field; confirms the profile row belongs to the expected Forum user. |
| `created_at` | Drives rolling 1, 2, 3, 4, 5, and 10 day account-creation counts in attendee and migrated-member tables, and the organiser account-created column. |
| `last_seen_at` | Populates the organiser report's Last seen column. |
| `speaker_badge_award_count` | Drives the organiser speaker-badge indicator using badge ID `123`. |
| `organiser_badge_award_count` | Drives the organiser badge indicator using badge ID `124`. |
| `attendee_badge_award_count` | Drives the organiser attendee-badge indicator and the attendee-group award totals using badge ID `127`. |
| `migrated_badge_award_count` | Drives the migrated-member badge award totals using badge ID `165`. |

**Validation/defaults**

- Return exactly one row per distinct `user_id` in the union of current memberships in non-automatic `meetup-attendee-*`, `meetup-migrated-attendees`, `meetup-worldmap`, and `meetup-organisers-[a-z]+` groups. Use `groups.automatic = false` and the same organiser regex as Query 37. Do not filter out staged, inactive, suspended, or silenced users.
- Include users who have no badge awards. Use a left join or equivalent and return `0` for each missing badge count; do not omit those users or return `NULL` for a known zero.
- Badge counts are counts of award records, not distinct badge IDs per user. Preserve repeatable awards because the attendee and migrated tables display award totals.
- Aggregate badge awards by user before joining them to group memberships. A user in several groups must still have one profile row, and joins must not multiply badge counts by membership count.
- `user_id` and `username` must be non-null and unique per result row. Badge counts must be non-negative integers.
- `created_at` and `last_seen_at` may be `NULL`. Return timestamps consistently in UTC; do not replace a missing value with the current time or another timestamp. The report displays missing profile values as `Unknown` and excludes missing creation dates from account-age counts.
- Do not return `second_factor_enabled`, suspension, staged, active, or silencing fields in this query. Query 38 already provides the organiser security/status fields used by the report.
- Do not return email addresses.
- Return the complete result. The reporting client will request a 10,000-row limit and stop report generation if Data Explorer reports that rows were truncated.

**How it's used**

- `tools.reports.audit_attendees.build_report` uses `created_at` to calculate rolling account-age counts for each Query 37 group membership.
- `tools.reports.audit_attendees.build_badges_report` sums attendee and migrated badge award counts over each group's Query 37 members.
- `tools.reports.audit_organisers.build_report` uses `created_at`, `last_seen_at`, and the speaker, organiser, and attendee counts for each organiser account. It continues to get 2FA from Query 38 and renders badge and 2FA indicators with `REPORT_ICON_POSITIVE` and `REPORT_ICON_NEGATIVE`.
- The report runs Query 39 once, joins its rows to Query 37 by `user_id`, and builds lookup maps for the report sections. Do not issue a profile or badge request for each member.

### Query 38 — Organisers to review (`meetup-organizers`)

**Overview (objective)**

Return one row per distinct user who currently belongs to at least one non-automatic `meetup-organisers-[a-z]+` group and has a status that warrants human review. This query powers the **Organiser security and status review** table in the HTML report.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `user_id`, `username` | Identifies and deduplicates the organiser. |
| `organiser_group_names` | Shows all organiser groups for the user, including multi-city membership. |
| `active`, `staged` | Distinguishes accounts that are not activated or are still staged. |
| `suspended_at`, `suspended_till`, `is_currently_suspended` | Shows suspension history and whether suspension is current. |
| `silenced_till`, `is_currently_silenced` | Shows whether silencing is current. |
| `second_factor_enabled` | Shows whether 2FA is enabled; must match the Forum profile's TOTP-or-second-factor-security-key meaning. |
| `review_reasons` | Human-readable list of all applicable review flags. |

**Validation/defaults**

- Return at most one row per `user_id`, aggregating organiser group names in a stable order. Include only users with at least one review flag; never treat this output as an automatic removal instruction.
- Use the same `groups.automatic = false` and exact organiser regex as the membership query. Do not filter out staged, not-activated, suspended, or silenced users before evaluating review flags.
- Derive current suspension and silencing with a non-null `*_till` later than the query time. Coalesce a null comparison to `false` so result flags are booleans, not SQL `NULL`.
- Derive `second_factor_enabled` from enabled TOTP or enabled second-factor security-key state. A backup-code row by itself is not sufficient. Confirm the actual method/factor type values and tables in the Forum schema; do not guess enum IDs.
- If 2FA state cannot be derived, return it as `NULL` and report “2FA unknown” rather than “2FA not enabled.”
- A current membership query cannot list a user whose membership and user records have already been deleted. Deleted-user review requires a retained roster or another historical source; absence from the current result is not proof of deletion.
- Restrict access to Forum admins. Do not include email addresses.

**How it's used**

- Rendered immediately after Organiser accounts as the **Organiser security and status review** table. It shows activation, staged, suspension, silencing, 2FA, organiser groups, and review reasons.
- The main Organiser accounts table uses query 37 for organiser and other-group memberships. It uses the explicit `second_factor_enabled` value from query 38 for flagged organisers; an organiser absent from query 38 is shown as 2FA enabled because query 38 returns every organiser with any review flag, including missing 2FA.
- Query 38 must be complete and checked for truncation before absence from its result is treated as “no review flags.” Review results are prompts for human review, not automatic removal decisions.

### Query — Reusable invite metadata

**Overview (objective)**

Return metadata for reusable, non-email invite links in pending or expired state. This replaces the two paginated invite-list reads used to match query 34 redemptions and validate invite configuration. Return a normalized invite-to-group relationship so one invite granting multiple groups is represented accurately.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `invite_key` | Joins metadata to query 34 redemption rows and is used to construct the canonical invite URL. Do not display it. |
| `group_name` | One group grant per invite relationship; validates city attendee and migration group grants. |
| `description` | Displayed as the invite link label and checked against the expected city description. |
| `created_at`, `expires_at` | Displayed in the invite table and used to determine whether a pending link is still in date. |
| `list_status` | Must identify whether the link is pending or expired, matching the current endpoint lists. |
| `expired` | Used with list status and expiry to derive the report's link status. |
| `max_redemptions_allowed`, `redemption_count` | Used for redemptions/limit, remaining uses, and active-link validation. |
| `grants_admin`, `grants_moderator` | Must both be false for the group/role check to pass. |

**Validation/defaults**

- Return one row per `(invite_key, group_name)` grant. Repeat invite metadata for each granted group. For an invite with no group grant, retain one row with `group_name = NULL` so the invite itself is not lost.
- Exclude email-targeted invites in the query; do not return email addresses. Include reusable links from both pending and expired lists.
- `invite_key`, `list_status`, `created_at`, `max_redemptions_allowed`, and `redemption_count` are needed to validate and report the link. Preserve unavailable timestamps or flags as `NULL`; do not mark them active by default.
- `expires_at` is UTC or `NULL`. A missing expiry is reported as Unknown and does not make a link active.
- `max_redemptions_allowed` must be positive and `redemption_count` must be between zero and the limit for usage to be considered valid. Invalid or missing values must not be defaulted to zero.
- The report can construct `https://forum.ansible.com/invites/{invite_key}`; it should not expose the key as visible text.

**How it's used**

- Replaces `tools.reports.audit_attendees.invite_metadata_by_key` reads from `u/gundalow/invited/pending.json` and `expired.json`.
- Joins to query 34 in `invite_link_redemptions` to build invite rows, unique redemption totals, and the city-link membership comparison.
- Supplies the preferred active invite URL for each matching group in `tools.reports.generate_all.meetup_group_rows`.

### Query — Meetup group configuration snapshot

**Overview (objective)**

Return every group whose name contains “meetup”, including groups with zero members, and the configuration values the provisioner compares. This supplies the initial group inventory and settings snapshot for reconciliation.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `group_id`, `name`, `user_count` | Identifies groups, validates names, and preserves empty groups in the inventory. |
| `full_name`, `bio_raw`, `visibility_level`, `members_visibility_level` | Compared with the desired attendee, organiser, and migrated group settings. |
| `public_admission`, `allow_membership_requests`, `automatic_membership_email_domains` | Compared with desired organiser-group access settings. |
| `tracking_category_ids` | Compared with the organiser group's city category association. |
| `owner_count` | Determines whether organiser-group owners need clearing. The provisioner only needs to know whether owners exist; it does not display their identities. |

**Validation/defaults**

- Return exactly one row per group, including groups with no memberships. `group_id` and `name` must be present and group IDs/names must be unique.
- Include all meetup-named groups, not only the currently registered city groups. The provisioner uses this inventory to find existing resources and validate malformed organiser group names.
- `user_count` and `owner_count` are non-negative integers. `owner_count` is zero when there are no owners. Do not infer a missing count as zero.
- Keep nullable settings as `NULL`; a missing value is not equivalent to an empty string, `false`, or an empty list during reconciliation.
- Return `tracking_category_ids` as a consistently parseable list of IDs. Do not return a delimited string with ambiguous formatting.

**How it's used**

- Replaces `tools.environment.provision_environment.list_discourse_groups` and supplies the pre-change fields read by `reconcile_discourse_group`.
- Supplies group names/counts used by `tools.reports.audit_organisers` to select organiser groups and non-empty groups.
- A later script change may reuse the inventory in `tools.environment.check_setup`, but the setup check should retain direct API checks that prove the configured API identity can access the Forum.

### Query — Category access snapshot

**Overview (objective)**

Return all Forum categories and their access configuration so provisioning can reconcile city category settings and remove managed organiser-group access from categories outside the city plan. Include all categories; filtering to city subcategories would miss the global cleanup case.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `category_id`, `name`, `parent_category_id` | Identifies each category and maps a direct child of the Events parent to a registered city. |
| `color`, `text_color`, `description` | Compared with desired city-category presentation settings. |
| `permission_group_name`, `permission_type` | Represents the category-to-group permission relationship used to preserve unrelated permissions and reconcile organiser access. |
| `moderating_group_ids` | Compared with the current moderator groups and used to remove organiser groups from categories where they should not moderate. |

**Validation/defaults**

- Include every category, including categories with no permission rows. Use one row per `(category_id, permission_group_name)` and retain one row with null permission fields when a category has no explicit permissions; alternatively return a documented structured permission list.
- Category IDs and names must be present. `parent_category_id` may be `NULL` for a root category. `permission_type` is an integer when a permission row exists.
- `moderating_group_ids` must be a consistently parseable list of integer group IDs. An empty list means no moderator groups; a missing/null value means unavailable and must not be treated as empty.
- When permission rows repeat category-level fields, those fields and moderator IDs must be identical for every row for the same category.

**How it's used**

- Replaces the category inventory from `tools.common.ansible_events_lib.discourse_categories` and the per-category detail reads in `tools.environment.provision_environment.reconcile_city_category_access`.
- Used with the group configuration snapshot to map organiser group names to IDs and compare desired city permissions/moderators against current access.
- Keep REST writes and post-write verification in provisioning; the query supplies the initial read snapshot only.

## Generate all reports

The checked-in Meetup Pro group-count snapshot is the denominator for the comparison and changes infrequently. Refresh it when planning a new migration wave or when the Meetup Pro groups are known to have changed; the report records the snapshot timestamp. The exporter requires the Meetup Pro credentials listed in the [group export guide](meetup-pro/exporting-groups.md).

```console
uv run python -m tools.meetup_pro.meetup_list_groups
```

The exporter writes `tools/data/meetup-groups.json`. The combined report reads that snapshot and shows its collection timestamp beneath the Meetup Pro source-groups heading, alongside the raw Meetup Pro member counts.

The report runs Data Explorer queries **37** (`meetup_group_membership`), **38** (`meetup-organizers`), and **39** (`meetup-user-audit`) once each. Query 37 must include the `meetup-worldmap` group as well as attendee and migration tracking groups; Query 39 must include every user in those groups so the report can join memberships to profile data. Query 38 supplies organiser security/status review, and query 39 supplies profile dates and badge awards. All three results are checked for required columns and truncation. The group directory is still read to include attendee groups with zero members. These three queries replace the per-group membership requests and per-user profile and badge requests; the invite and group-directory reads remain separate.

The report also uses Data Explorer query **34** to attribute invite redemptions by `invite_key`. The query must return every `gundalow` redemption for both invite sources and the fields `invitee`, `inviter`, `invite_key`, `redeemed_at`, and `account_created_at`; it must not filter only for migration-group grants. The report looks up `gundalow`'s pending and expired link records at runtime. The configured Forum API key must be allowed to run the query and read those invite records. The invite table reports source, link state, expiry, redemptions, remaining uses, configured groups, role-grant flags, and unique redeemers. Invite descriptions link to the corresponding Forum invite URL; invite keys are not shown as text. Unused matching links appear with zero redemptions. Rows without matching pending/expired metadata are called out; this can happen when a link is exhausted because Discourse omits exhausted links from those lists.

“✅ Active (API)” means the link is listed as pending, has a future expiry, and has redemptions remaining. “❌” marks an expired or otherwise invalid link. Discourse's invite serializer does not expose its invalidation flag, so the report cannot detect a link manually invalidated while it still appears pending. For final go-live validation, open each production link in a private browser window and confirm the invite page loads before distributing it. Opening the page does not redeem the invite; do not submit the signup or acceptance form unless performing an approved test.

“Group / role check” passes only when a Meetup Pro invite grants exactly one registered `meetup-attendee-{city}` group and `meetup-migrated-attendees`, or a World Map invite grants exactly one registered attendee group and `meetup-worldmap`; the description must identify the same city and source, and the invite must not grant admin or moderator access. “✅” marks a valid configuration; a cross mark or unknown value needs investigation before distributing the link.

Generate the report in one HTML file:

```console
uv run python -m tools.reports.generate_all
```

The command writes a private timestamped HTML report under `tools/output/` and updates `tools/output/community-audit.html` with the same report, replacing the previous copy. Use the stable filename for links or bookmarks. Choose another path for the timestamped copy with `--output`:

```console
uv run python -m tools.reports.generate_all --output tools/output/community-audit.html
```

Generated reports under `tools/output/` are ignored by Git and created with owner-only permissions. The HTML page has a table of contents, paperclip anchor links beside headings, sorted bullet lists for group names, and the UTC generation timestamp below the title and at the bottom.

## Proposed engagement and retention reports

The current audit is an operational snapshot. It shows active Pretix RSVP orders, checked-in order positions, linked Forum account cohorts, and some current Forum profile and group data. It does not show return to later events or event-related Forum discussion over time. The first February 2027 event’s check-in data will be available after this extraction is deployed and validated against a fake event. Treat check-in counts as position counts and distinct linked-account counts, not as RSVP totals or proof of unique human attendance. Do not calculate a show rate from current active-order snapshots: order status can change after event time, so it is not a reliable RSVP denominator. Current `last_seen_at` is not historical event engagement; the per-event attendee detail labels it “Date most recent/active” as a current profile snapshot, not event-specific activity.

### Audience groups: new and existing Forum members

Show the same two audience groups in each event and retention view, with an `Unknown` bucket whenever identity or dates cannot be matched safely:

- **New Forum Member:** the linked Forum account was created within 24 hours before or after the person’s first valid active RSVP across the linked Pretix event dataset. The 24-hour allowance handles small timestamp-ordering differences. This label means a recently created Forum account; it does not mean a first-time Meetup attendee or a person new to Ansible.
- **Existing Forum Member:** the linked Forum account was created more than 24 hours before that first valid active RSVP.
- **Unknown:** a linked Forum account has no usable creation or first RSVP timestamp, or its account date is more than 24 hours after the RSVP. Orders without a Forum account mapping are counted separately; do not infer a match from email address.

Use stable Forum `user_id` values for joins and deduplicate a person once per event. If the person has multiple orders for one event, use the earliest valid active (`p` or `n`) order timestamp. Keep the cohort fixed at the earliest valid active RSVP across the linked Pretix event dataset; use the same cohort in every event row for that person, even when they return after their Forum account is more than 24 hours old. A separate optional, self-reported “Is this your first Ansible Meetup?” response is needed to measure Meetup first-timers.

### Report A — Event engagement

Provide one row per event, plus roll-ups by city, month, event format, and audience group. Include:

| Measure | Definition and interpretation |
|---|---|
| Active RSVP orders | Count active Pretix orders, with linked and unlinked orders shown separately. Also show the distinct linked Forum account count. |
| New / Existing / Unknown Forum Member accounts | Classification above, based on Forum account creation and the account’s first valid active RSVP across the linked Pretix event dataset. Show counts and share of linked accounts; display the denominator. |
| Cancellations and refunds | Counts by status, separate from active RSVP totals. Preserve unknown/unrecognized statuses as data-quality warnings. |
| Check-ins | Count checked-in Pretix order positions once each, even when a position has multiple check-in records. Separately count unique linked Forum accounts and checked-in positions without a Forum account mapping. The first February 2027 event’s data will be available after this extraction is deployed and validated against a fake event. |
| Show rate | Not calculated. Current active-order snapshots may not reflect RSVP status at event time, so they are not a valid denominator for check-in counts. |
| Forum topic activity | Topic views and replies as point-in-time aggregates; unique repliers and replies can be attributed to Forum users when author IDs and timestamps are available. Passive views are not proof of attendance. |
| Follow-up response | Survey response count/rate and aggregate answers, only if a survey is implemented and its denominator is known. |

**Current event summary:** shows active RSVP order count; checked-in order-position count; unique linked Forum accounts with at least one checked-in position; unlinked checked-in position count; linked and unlinked active RSVP order counts; unique linked Forum accounts; and New / Existing / Unknown cohorts. A checked-in position is counted once even if it has multiple check-in records. Linked checked-in accounts are deduplicated by Forum user ID, while unlinked check-ins remain position counts. RSVP orders and check-in positions are separate units; no show rate is calculated. New / Existing / Unknown cohorts partition unique linked Forum accounts, not order totals. “Unknown” in the cohort means a linked account whose timestamp is absent or unusable; unlinked orders are counted separately.

**Suggested visuals:** a side-by-side event journey view of topic activity, active RSVP orders, verified check-ins, and survey replies (when collected); an event comparison table; and a monthly stacked bar of New / Existing / Unknown linked Forum accounts alongside check-ins. These measures have different denominators and are not a conversion funnel. Keep RSVP and check-in bars visually distinct. Compare formats in small multiples rather than ranking cities. Add a data note when event capacity, check-in support, or source attribution is missing.

### Report B — Forum activity around events

Measure community interaction on the canonical event topic, not broad individual Forum behavior. For each event topic, show a snapshot date and these aggregates:

- views, replies, likes, and number of distinct repliers where the Forum API returns complete values;
- replies and distinct repliers in the 7 days before the event and the 30 days after it, using post timestamps and author IDs;
- the share of event registrants who posted a reply before or after the event, split into New / Existing / Unknown Forum member cohorts where the account and topic data can be joined;
- counts of unanswered attendee questions and organizer replies, if a clear and maintainable definition is available.

Do not claim that a view belongs to a registered attendee unless the Forum exposes a reliable, permitted user-level read record. Do not treat `last_seen_at` as evidence someone read the event topic. Keep the public-facing or broadly shared view aggregate; individual author rows belong only in the existing restricted operational audit where needed for organizer follow-up.

### Report C — Event return and retention cohorts

Use unique linked Forum user IDs and clearly separate registration retention from attendance retention:

1. **RSVP return:** share of an event’s valid registrants with a valid RSVP to another Meetup within 30, 90, or 180 days.
2. **Attendee return:** share of verified check-ins with a later verified check-in within 30, 90, or 180 days. Do not publish this until check-in data is reliable across the included events.
3. **Forum continuation:** share of attendees who reply on an event topic within 30 days after the event. This measures visible topic participation only, not all Forum engagement.

Group the cohort by month of first RSVP (or first verified check-in for the attendee-return view) and the person’s fixed New / Existing / Unknown Forum member status, determined from their first valid active RSVP across the linked Pretix event dataset. Show only cohorts old enough to complete the selected window; mark newer cohorts `Window still open`. A 90-day heatmap can show first-event month by follow-up month. Include eligible people, returning people, and rate in every cell. Exclude multiple orders and duplicate check-ins for the same person/event.

### Data sources, additions, and limits

- **Already read:** paginated Pretix event, customer, and order records; linked Forum IDs from Pretix customer external identifiers; Forum account `created_at` and `last_seen_at`; each event’s Forum topic JSON; topic category and Luma link. The current event summary uses active order statuses and labels their count as RSVP.
- **Implemented in the current event summary:** checked-in position counts, unique linked Forum accounts with checked-in positions, unlinked checked-in positions, and New / Existing / Unknown linked Forum account RSVP cohorts per event. The account profile cache and customer-to-Forum mapping already exist in `pretix_event_report_data`. Each linked user’s cohort uses their earliest valid active (`p` or `n`) order timestamp across linked Pretix events and stays fixed in later event rows; unlinked Pretix orders remain in the overall order count but are not in the linked-account cohort totals. The totals do not claim a show rate or first-time Meetup status.
- **Available for a first release:** aggregate Forum topic views/reply counts as an explicitly timestamped snapshot, if the topic payload provides complete fields and the report labels them as cumulative snapshot values.
- **Requires verification or new extraction:** full event-topic posts/replies where topic JSON is paginated; stable historical snapshots if old Pretix orders or Forum topics can be edited or removed; optional attendee first-time response; source-coded click counts; a post-event survey and response storage. The new check-in extractor uses the paginated Pretix order-position endpoint filtered with `has_checkin=true` and `ignore_status=true`; validate it against a fake February 2027 event before interpreting the first real event’s values.
- **Not a valid shortcut:** current Forum `last_seen_at`, current meetup-group membership, Luma contact count, or Pretix active-order count cannot stand in for historical attendance or retention.

Check-in positions are fetched from each event’s paginated Pretix `orderpositions` endpoint with `has_checkin=true` and `ignore_status=true`, so an order that was later canceled or changed status can still contribute its check-in record. Every returned position must include a valid ID, order code, and one or more check-in records with valid IDs and timestamps. A malformed response fails report generation rather than becoming a misleading zero. Confirm the extraction against a fake February 2027 event and compare returned position totals with Pretix’s event dashboard. Never infer show rate from the current active-order count because it may differ from the event-time RSVP denominator.

### Privacy and interpretation

Keep detailed reports restricted to the Ansible Community Team at Red Hat and store them in the approved secure location. This report is for internal operations and analysis, not public sharing. Use stable Forum user IDs to join and deduplicate records; visible attendee detail uses Forum usernames and omits email addresses. Include report generation time, data coverage, cohort definitions, and missing-data notes. Treat changes in channel, event topic, check-in practice, and cohort makeup as possible confounders; do not call a higher count “success” without checking useful attendee feedback and organizer sustainability.

## Luma report sections

The first report section is **Dashboard**, with Meetup and Luma metric cards and their progress graphs. The table of contents follows the dashboard. Luma table headings identify Luma explicitly: contact record growth, calendar events, and managed-event guest aggregates. Contact growth uses the same chart palette, cumulative-line styling, and legend placement as the daily migration invite redeemers graph. Event starts are displayed in their event timezones. Guest names, email addresses, registration answers, contact values, and click IDs are excluded; only guest counts and standard UTM aggregate counts are shown. Contact records can include imports and event registrants, so the cumulative current-list cohort is not a follower total or net growth series.

The Luma sections show an unavailable message if `LUMA_API_KEY` is missing, is not scoped to the Ansible Community calendar, or the Luma read request fails. The Forum and Meetup portions of the audit can still be generated.

## Organiser accounts

The organiser report includes every member of a `meetup-organisers-{city}` group, their 2FA status, Meetup badge status, account creation date, last seen timestamp, and other non-system group memberships. The 2FA column shows “✅” when enabled and “❌” when not enabled; unknown states are shown as `Unknown`. The badge column shows speaker, organiser, and attendee badge status in that order using “✅” and “❌”. “Last seen” is the timestamp Discourse exposes and may differ from the precise time of the user's last login. Missing profile values are shown as `Unknown`. Follow up on rows marked “❌” because organisers are required to use 2FA.

The **Organiser security and status review** table appears after the organiser accounts. It lists organisers returned by query 38 and displays activation, staged, suspension, silencing, 2FA, organiser groups, and review reasons. These are review prompts, not automatic removal instructions. If this table is empty, no current organiser met query 38's review conditions at the time the query ran.

## Attendee groups

The Meetup portion of the Dashboard shows a progress snapshot for active city organiser coverage, active city attendee groups with members, the summed membership across `meetup-attendee-*` groups, and current migrated-group membership. A single Meetup Pro redeemers card shows distinct invitees for today, this Monday-based week, and this UTC calendar month. The attendee-group total counts a person once per group, so people in multiple city groups contribute more than once. City coverage uses the active `CITIES` registry as its denominator. The period values count distinct Meetup Pro invitees in each period, not lifetime totals. The daily source chart shows two stacked bars for each day: Meetup Pro on the left and World Map on the right. Each source counts a person once on their first matched redemption from that source. Meetup Pro segments are solid; World Map segments are diagonally hatched. Color families identify account age, and the graph key names both source and account-age category. An account created within 24 hours before or after redemption is classified as new, allowing for transaction timestamp ordering; older accounts are existing. Missing account dates and dates more than 24 hours after redemption are unavailable. A person may appear in both source bars, so they are not a unique combined total. The red right-axis line shows cumulative distinct Meetup Pro migration invite redeemers, not current group membership. Hover or keyboard-focus any day to see counts by source and account category, plus the cumulative Meetup Pro total. Click a legend label to show or hide its account-age category for that source. The chart is based on matched invite redemptions, not every possible manual group addition. Missing or invalid redemption timestamps make period counts and the graph unavailable; unmatched invite records are called out because they cannot be attributed to a group.

The HTML report includes a **How to read this report** guide immediately after the contents list. It clarifies current group membership versus successful invite redemption, source overlap, chart bar order, and per-link redemption counts.

The migrated-members summary appears directly below the graph. It uses the same columns as the city attendee table, including account-age counts, invite-link membership, and badge awards. The attendee groups table combines the former attendee and badge reports, with one row for each `meetup-attendee-{city}` group. Both show member count; cumulative account creation counts for rolling UTC windows of 1, 2, 3, 4, 5, and 10 days; the count and percentage of current members who redeemed a Meetup Pro invite and a World Map invite for that city; and attendee and migrated badge award counts. A separate `meetup-worldmap` summary shows current tracking-group membership and how many current members have a recorded World Map invite redemption. Empty groups show `N/A` for percentages. Missing account creation timestamps are excluded from age counts and reported as a warning.

The Meetup Pro source-groups table links each source group to its Meetup page when the snapshot has a URL name, and links a matching Forum attendee group to its city invite when one is available. If multiple invite links match a city group, it prefers an active link. The table compares raw source member counts with current Forum attendee-group membership and shows current city members who redeemed a Meetup Pro invite and a World Map invite. It resolves city labels against the canonical city registry, including normalized spelling variants and registered group names, and omits registered non-city groups such as Ansible Virtual Meetups. Meetup Pro groups can overlap, so do not sum their counts as unique people. Invite links reused across campaigns show cumulative redemptions; use separate links for campaign attribution. Redemptions count successful invite acceptance, not clicks or abandoned signups, and a person who redeems multiple city links can appear in multiple city rows.
