# Community reports

The combined HTML report provides a point-in-time audit of organiser security and Meetup attendee group growth. Run it from the `meetup-report-hosts` directory with an authorized `DISCOURSE_API_KEY` configured.

## Generate all reports

The checked-in Meetup Pro group-count snapshot is the denominator for the comparison and changes infrequently. Refresh it when planning a new migration wave or when the Meetup Pro groups are known to have changed; the report records the snapshot timestamp. The exporter requires the Meetup Pro credentials listed in the [group export guide](meetup-pro/exporting-groups.md).

```console
uv run python -m tools.meetup_pro.meetup_list_groups
```

The exporter writes `tools/data/meetup-groups.json`. The combined report reads that snapshot and shows its collection timestamp beneath the Meetup Pro source-groups heading, alongside the raw Meetup Pro member counts.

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

## Attendee groups

The report opens with a progress snapshot for active city organiser coverage, active city attendee groups with members, and current migrated-group membership, plus invite redeemers for today, this Monday-based week, and this UTC calendar month. City coverage uses the active `CITIES` registry as its denominator. These period values count distinct invitees in that period, not lifetime totals. The daily stacked graph assigns each person to their first matched migration invite redemption. An account created within 24 hours before or after redemption is classified as new, allowing for transaction timestamp ordering; older accounts are existing. Missing account dates and dates more than 24 hours after redemption are unavailable. Its red right-axis line shows cumulative distinct invite redeemers, not current group membership. Hover or keyboard-focus any day to see counts for all three account categories and the cumulative total, including days with no joins. Click a legend label to show or hide its series. The graph is based on matched invite-link redemptions, not every possible manual group addition. Missing or invalid redemption timestamps make period counts and the graph unavailable; unmatched invite records are called out because they cannot be attributed to a group.

The migrated-members summary appears directly below the graph. It uses the same columns as the city attendee table, including account-age counts, invite-link membership, and badge awards. The attendee groups table combines the former attendee and badge reports, with one row for each `meetup-attendee-{city}` group. Both show member count; cumulative account creation counts for rolling UTC windows of 1, 2, 3, 4, 5, and 10 days; the count and percentage of members who redeemed a `gundalow` invite whose configured groups include that row's group; and attendee and migrated badge award counts. Empty groups show `N/A` for the percentage. Missing account creation timestamps are excluded from age counts and reported as a warning.

The Meetup Pro source-groups table links each source group name to its Meetup page when the snapshot has a URL name. A matching Forum attendee group links to its city invite when one is available; otherwise, the report says no invite link was found. If more than one invite link exists for a city group, the table prefers an active link. The table compares raw source member counts with the matching Forum attendee group and city-link redemptions where a city group exists. It resolves city labels against the canonical city registry, including normalized spelling variants and registered group names. Source groups classified in that registry as non-city groups, such as Ansible Virtual Meetups, are omitted. Meetup Pro groups can overlap in their membership, so do not sum their counts as unique people. Invite links reused across campaigns provide cumulative redemptions; use separate links if you need campaign-level attribution. The report measures redemptions and current group membership, not link clicks or how far someone got through signup.
