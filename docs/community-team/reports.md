# Community reports

The combined HTML report provides a point-in-time audit of organiser security and Meetup attendee group growth. Run it from the `meetup-report-hosts` directory with an authorized `DISCOURSE_API_KEY` configured.

## Data Explorer query specifications

This section specifies the result columns and relationships for Forum administrators creating Data Explorer queries used by reporting and provisioning. The column names below are the result contract expected by the tooling; the SQL may use the Forum's actual table and column names. Keep nullable values as `NULL` rather than converting them to empty strings, `false`, or zero, unless a query explicitly defines a count that is zero when no related rows exist. The reports distinguish missing values from negative values.

Query 34 attributes invite redemptions. Reporting now runs query 37 (`meetup_group_membership`) and query 38 (`meetup-organizers`) for membership data and organiser security/status review. The other query specifications below are proposals for future integrations unless stated otherwise. Do not return email addresses or other user profile fields that are not listed here. Query results contain usernames, group memberships, security status, badge status, and invite keys, so restrict execution to authorized Forum administrators and the reporting API identity.

### Query 34 — Meetup invite redemption facts

**Overview (objective)**

Return one row for each invite redemption by the `gundalow` invite account. This is the existing query used to attribute invitees to city or migration links and build the redemption timeline. Preserve each redemption row; do not collapse to one row per invitee because a person may redeem more than one link.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `invitee` | Identifies the person who redeemed the link; used to count unique invitees and compare redemption with current group membership. |
| `invitee_user_id` | Stable identity for joining a redemption to current memberships if available. Keep `invitee` as well because reports display and currently compare usernames. |
| `inviter` | The report attributes only links issued by `gundalow`; the code checks this value. |
| `invite_key` | Joins a redemption to its invite metadata. Never display this key in the HTML report. |
| `redeemed_at` | UTC redemption time for daily graph and today/week/month counts. |
| `account_created_at` | Account creation time at redemption, used to classify each migration redemption as new, existing, or unknown. |

**Validation/defaults**

- Return a row per redemption and invite key; retain multiple redemptions by one invitee where they exist. The report performs its own distinct-person and first-redemption calculations.
- `invitee`, `inviter`, `invite_key`, and `redeemed_at` must be present. Return timestamps in UTC. Do not substitute the redemption timestamp for a missing account creation timestamp.
- `account_created_at` may be `NULL`; this produces an unknown account-age classification. Do not default it to the current time.
- Return `invitee_user_id` when the redemption record can be associated with the Forum user. Keep the username field even when the ID is present.
- The current caller requests at most 10,000 rows and errors if the result reports truncation. Ensure the query remains complete as redemptions grow; query creation alone does not remove this caller-side limit.

**How it's used**

- `tools.reports.audit_attendees.invite_link_redemptions` matches redemption rows to invite metadata, counts unique invitees by invite key and configured group, and builds migration timeline events.
- `tools.reports.generate_all._daily_event_data` and `_period_member_counts` use the timestamps for the graph and progress cards.
- The resulting invitee/group relationship feeds the “Forum invite-link members” columns and “Current members who redeemed city link” column.

### Query 37 — Meetup group memberships (`meetup_group_membership`)

**Overview (objective)**

Return current memberships for all meetup attendee and migration groups, all meetup organiser groups, and the other non-system groups occupied by users in an organiser group. This replaces repeated per-group member-list requests and supplies the relationships needed by both reports. Keep the group inventory separate so empty groups are represented there; this query returns membership rows only.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `group_id` | Stable group identity and a reliable join to the group inventory. |
| `group_name` | Identifies attendee, migration, organiser, and other groups in report output and filtering. |
| `user_id` | Stable Forum identity for joining memberships to user audit fields. |
| `username` | Used in current report output and required by current username-based joins. |
| `active`, `staged` | Retain account activation and staged-user state so organiser memberships can be reviewed. |
| `suspended_at`, `suspended_till`, `silenced_till` | Retain moderation state and timestamps for review. Derived current-state flags may be added as described below. |
| `is_currently_suspended`, `is_currently_silenced` | Boolean current-state flags used to avoid treating an expired suspension or silencing as active. |

**Validation/defaults**

- Return one row per `(group_id, user_id)` pair; do not duplicate pairs if a user has multiple membership roles.
- Include groups whose name starts with `meetup-attendee-`, the exact group `meetup-migrated-attendees`, and groups matching the exact regex `^meetup-organisers-[a-z]+$`. Also include memberships in every non-automatic group for users who belong to an organiser group.
- Exclude automatic groups from **both** the named meetup groups and the organiser “all other groups” expansion by checking the Forum's `groups.automatic` value. Do not rely only on a hardcoded system-group name list.
- Membership rows must have non-null group and user IDs, group name, and username. Do not fabricate a membership row for an empty group.
- The report validates `user_id` and `group_id` and uses `user_id` to deduplicate organiser memberships. Usernames remain the display label and the join key for current invite and badge data.
- Do not filter users by account or moderation status. Suspended, staged, inactive, and silenced organizer members must remain in the result so they can be reviewed.
- Return raw `active`, `staged`, `suspended_at`, `suspended_till`, and `silenced_till` values plus `is_currently_suspended` and `is_currently_silenced`, each derived from its corresponding `*_till` being non-null and later than the query time. A non-null `suspended_at` alone can describe a past suspension.
- `active` is the Forum account activation flag; label it “Activated” or “Not activated” in the review table. It does not, by itself, establish that an account should be removed.
- Do not assume `users.deleted_at` exists. Confirm it in the Forum's Data Explorer schema before referencing it. A deleted user whose user and group-membership records have been removed cannot be discovered from a current `group_users` membership query; tracking deletions requires a retained prior roster or a separate audit/history source.

**How it's used**

- Replaces per-group member-list requests for attendee membership, organiser membership, organiser other-group membership, and invite-redemption membership intersections.
- The report still reads the group directory to retain groups with zero members. Query 37 returns membership rows only, so it cannot represent an empty group.
- Supplies the membership maps built by `tools.reports.audit_organisers.organizer_memberships` and `other_group_memberships`.
- Its user and group IDs are validated and used to build membership maps. Query 38 supplies the organiser review table's status fields; users are deduplicated by `user_id` there.
- Query results must be complete. The current query is a full roster with no parameters; verify that Data Explorer does not truncate its output at the current and expected group/member volume.

### Future query — Meetup user audit and badge awards

**Overview (objective)**

This is a possible follow-up query for reducing remaining profile and badge requests. It is not used by the current reporting code: queries 37 and 38 do not return account creation time, last-seen time, or badge counts.

**Fields we need (and why)**

| Result field | Why it is needed |
|---|---|
| `user_id` | Joins the profile and badge data to group memberships. |
| `username` | Identifies the report row and supports current username-based code. |
| `second_factor_enabled` | Could populate the organiser table's “2FA” column in a future full user-audit query. The current report derives organiser 2FA from query 38. |
| `created_at` | Used for organiser account dates and attendee account-age counts. |
| `last_seen_at` | Used for the organiser table's Last seen column. |
| `badge_id` and award count, or equivalent per-user badge count fields | Supports the organiser speaker/organiser/attendee badge indicators and the attendee/migrated badge award totals. Relevant badge IDs are speaker `123`, organiser `124`, attendee `127`, and migrated `165`. |

**Validation/defaults**

- Prefer one row per user with one count field per relevant badge. Preserve exact award counts; do not reduce awards to a yes/no value because attendee tables count awards. If using normalized badge rows instead, left-join awards so users without badges remain present and return a documented zero-award representation for them.
- The user set must be the distinct union of members of attendee groups, the migration group, and organiser groups. Do not multiply profile rows by group count.
- `user_id` and `username` must be present. `second_factor_enabled` must remain a nullable boolean; do not coalesce `NULL` to `false`.
- `second_factor_enabled` is the output field contract, not an assumption that the Forum database has a column with that exact name. Match the Forum profile/API meaning: enabled TOTP **or** an enabled security key configured as a second factor. Do not treat any enabled `user_second_factors` row as sufficient: backup-code records alone do not mean 2FA is enabled, and security-key state may be stored separately. Verify the query against profile/API results for users with TOTP, security keys, backup codes only, and no enabled factor.
- `created_at` and `last_seen_at` may be `NULL`. The report treats missing values as Unknown or excludes missing creation dates from age counts.
- For a user with no matching badge award, return count `0` for the relevant badge, not `NULL`. Keep badge counts separate by badge ID or named badge field.
- Do not include email addresses.

**How it's used**

- If implemented, this could replace `tools.reports.audit_attendees.account_created_at`, `user_badge_awards`, and the remaining organiser profile and badge reads.
- Until then, account creation time, last-seen time, and badge counts continue to come from profile and badge endpoints. Query 38 supplies organiser 2FA status.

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

The report runs Data Explorer query **37** (`meetup_group_membership`) once for current attendee, migrated, organiser, and organiser-other-group memberships. It runs query **38** (`meetup-organizers`) once for organiser status and security review. Both results are checked for required columns and truncation. The group directory is still read to include attendee groups with zero members. Query 37 and 38 do not include account creation time, last-seen time, or badge awards, so those fields still use the profile and badge endpoints.

The report also uses Data Explorer query **34** to attribute invite redemptions by `invite_key`. The query must return `invitee`, `inviter`, `invite_key`, `redeemed_at`, and `account_created_at`; the report looks up `gundalow`'s pending and expired link records at runtime. The configured Forum API key must be allowed to run the query and read those invite records. The invite table reports link state, expiry, redemptions, remaining uses, configured groups, role-grant flags, and unique redeemers. Invite descriptions link to the corresponding Forum invite URL; the invite key is not shown as text. Unused matching links appear with zero redemptions. Rows without matching pending/expired metadata are called out; this can happen when a link is exhausted because Discourse omits exhausted links from those lists.

“✅ Active (API)” means the link is listed as pending, has a future expiry, and has redemptions remaining. “❌” marks an expired or otherwise invalid link. Discourse's invite serializer does not expose its invalidation flag, so the report cannot detect a link manually invalidated while it still appears pending. For final go-live validation, open each production link in a private browser window and confirm the invite page loads before distributing it. Opening the page does not redeem the invite; do not submit the signup or acceptance form unless performing an approved test.

“Group / role check” passes only when the link grants exactly one registered `meetup-attendee-{city}` group and `meetup-migrated-attendees`, its description matches that city, and it does not grant admin or moderator access. “✅” marks a valid configuration and “❌” marks a configuration that needs investigation before sending the link.

Generate the report in one HTML file:

```console
uv run python -m tools.reports.generate_all
```

The command writes a private timestamped HTML report under `tools/output/` and updates `tools/output/community-audit.html` with the same report, replacing the previous copy. Use the stable filename for links or bookmarks. Choose another path for the timestamped copy with `--output`:

```console
uv run python -m tools.reports.generate_all --output tools/output/community-audit.html
```

Generated reports under `tools/output/` are ignored by Git and created with owner-only permissions. The HTML page has a table of contents, paperclip anchor links beside headings, sorted bullet lists for group names, and the UTC generation timestamp below the title and at the bottom.

## Organiser accounts

The organiser report includes every member of a `meetup-organisers-{city}` group, their 2FA status, Meetup badge status, account creation date, last seen timestamp, and other non-system group memberships. The 2FA column shows “✅” when enabled and “❌” when not enabled; unknown states are shown as `Unknown`. The badge column shows speaker, organiser, and attendee badge status in that order using “✅” and “❌”. “Last seen” is the timestamp Discourse exposes and may differ from the precise time of the user's last login. Missing profile values are shown as `Unknown`. Follow up on rows marked “❌” because organisers are required to use 2FA.

The **Organiser security and status review** table appears after the organiser accounts. It lists organisers returned by query 38 and displays activation, staged, suspension, silencing, 2FA, organiser groups, and review reasons. These are review prompts, not automatic removal instructions. If this table is empty, no current organiser met query 38's review conditions at the time the query ran.

## Attendee groups

The report opens with a progress snapshot for active city organiser coverage, active city attendee groups with members, and current migrated-group membership, plus invite redeemers for today, this Monday-based week, and this UTC calendar month. City coverage uses the active `CITIES` registry as its denominator. These period values count distinct invitees in that period, not lifetime totals. The daily stacked graph assigns each person to their first matched migration invite redemption. An account created within 24 hours before or after redemption is classified as new, allowing for transaction timestamp ordering; older accounts are existing. Missing account dates and dates more than 24 hours after redemption are unavailable. Its red right-axis line shows cumulative distinct invite redeemers, not current group membership. Hover or keyboard-focus any day to see counts for all three account categories and the cumulative total, including days with no joins. Click a legend label to show or hide its series. The graph is based on matched invite-link redemptions, not every possible manual group addition. Missing or invalid redemption timestamps make period counts and the graph unavailable; unmatched invite records are called out because they cannot be attributed to a group.

The migrated-members summary appears directly below the graph. It uses the same columns as the city attendee table, including account-age counts, invite-link membership, and badge awards. The attendee groups table combines the former attendee and badge reports, with one row for each `meetup-attendee-{city}` group. Both show member count; cumulative account creation counts for rolling UTC windows of 1, 2, 3, 4, 5, and 10 days; the count and percentage of members who redeemed a `gundalow` invite whose configured groups include that row's group; and attendee and migrated badge award counts. Empty groups show `N/A` for the percentage. Missing account creation timestamps are excluded from age counts and reported as a warning.

The Meetup Pro source-groups table links each source group name to its Meetup page when the snapshot has a URL name. A matching Forum attendee group links to its city invite when one is available; otherwise, the report says no invite link was found. If more than one invite link exists for a city group, the table prefers an active link. The table compares raw source member counts with the matching Forum attendee group and city-link redemptions where a city group exists. It resolves city labels against the canonical city registry, including normalized spelling variants and registered group names. Source groups classified in that registry as non-city groups, such as Ansible Virtual Meetups, are omitted. Meetup Pro groups can overlap in their membership, so do not sum their counts as unique people. Invite links reused across campaigns provide cumulative redemptions; use separate links if you need campaign-level attribution. The report measures redemptions and current group membership, not link clicks or how far someone got through signup.
