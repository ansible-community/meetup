# Provision the event environment

Use this procedure when installing or reconciling the shared Forum and Pretix setup. Access to API credentials and production systems must be limited to authorized Community Team maintainers.

## Prerequisites

- Access to the canonical `ansible-community/meetup` repository and its `uv` environment.
- Authorized Pretix and Forum API credentials configured as described in the [tooling specification](../reference/tooling-specification.md).
- A reviewed change for any city registry or environment configuration update.

## Procedure

1. Update the checkout and install locked dependencies with `uv sync`.
2. Confirm the target Pretix URL and Forum API credentials point to the intended environment. Production RSVP is [rsvp.ansible.com](https://rsvp.ansible.com), and tooling defaults to that production host. Set `PRETIX_URL=http://localhost:8000` explicitly when using a local Pretix instance. The event provisioning plan prints its Pretix target before asking for confirmation.
3. Run the read-only setup check from the repository root and resolve any `FAIL` results:

   ```console
   uv run python -m tools.environment.check_setup
   ```

   The checker verifies `organizer.teams:write` through Pretix's permission-gated team-list endpoint. It lists other required Pretix write permissions by name as `MANUAL`, because verifying them would require a write request. Forum write access is also `MANUAL`. Plugin installation/configuration, SSO staff-account access, worker restart state, and live end-to-end behavior require operator verification.
4. Run the environment provisioner from the repository root:

   ```console
   uv run python -m tools.environment.provision_environment --pretix --forum
   ```
5. Review output and verify the Forum groups, both city invite links, and categories, plus Pretix teams/template before creating events. The template enables the `pretix_discourse_auth` plugin and requires Forum SSO for public checkout; this event-level setting is inherited by future clones and covers all products. Manually enable **PDF ticket output** for the template under **Settings → Plugins**, then enable its provider under **Settings → Tickets → Download formats**. Check that the default layout contains a ticket-secret QR/barcode for Pretix Device check-in. Provisioning does not manage PDF plugin/provider activation. Apply those steps separately to existing events; template changes affect future clones only.
6. Record and resolve any reported API errors; do not announce an event until the environment is reconciled.

Provisioning reconciles named Forum groups, invite links, categories, Pretix teams, organizer settings, and the event template. It corrects template SSO setting drift on each run. It does not create Pretix control-panel users or change existing Meetup events. The `PRETIX_API_TOKEN` is used to reconcile Pretix resources; staff create their own linked accounts by signing in through Forum SSO. City invite links add new Forum users to the matching `meetup-attendee-{slug}` group, allow up to 5,000 redemptions, and expire on 2030-01-01. Review the [authentication specification](../reference/pretix-discourse-auth-specification.md) before changing access behavior.

For Meetup Pro migration and World Map invites, provisioning reconciles distinct invite links and tracking groups. Meetup Pro links add users to the matching `meetup-attendee-{slug}` group and `meetup-migrated-attendees`; World Map links add users to `meetup-attendee-{slug}` and the staff-only `meetup-worldmap` group. Both tracking groups are staff-only, have no public admission, membership requests, automatic email-domain membership, or group owners. They receive membership through their source-specific invite links, which allow up to 5,000 redemptions and expire on 2035-05-01.

| Invite source | Invite description/title | Groups added on redemption |
|---|---|---|
| Meetup Pro message | `Join Ansible {city display name}` | `meetup-attendee-{slug}` and `meetup-migrated-attendees` |
| World Map | `World Map invite: {city display name}` | `meetup-attendee-{slug}` and `meetup-worldmap` |

City attendee groups and both source-tracking groups have group visibility and member-list visibility set to staff-only (level 3). The invite links grant group membership only; they do not grant moderator or administrator privileges. The attendee groups do not receive category permissions; city event-category access is granted to that city's organiser group separately.

Every `meetup-organisers-{city}` group allows messages from **Everyone** (`messageable_level=99`). This lets a newcomer contact local organisers without joining a private group first. Provisioning reconciles this setting on existing city groups as well as newly created ones; the message link preselects `meetup-admins` and tells the sender to add the city group too.

When provisioning creates a new city category, its About topic is seeded with a short welcome, a Meetup guide link, public prompts for questions, talk ideas, and offers to help, plus a private organiser contact link. The instruction to add `@meetup-organisers-{city}` as a recipient is in the About post, not the prefilled message body. Existing category descriptions/About posts are treated as manual content and left unchanged.

Invite reconciliation reads every pending-invite page before creating links, and serializes runs from the same checkout. Reuse requires an exact group grant set for either source. If it reports duplicate descriptions or conflicting group settings, stop and resolve those invites in Forum before rerunning; it will not create another link or invalidate existing links automatically. Avoid running provisioning concurrently from separate checkouts.

To update existing Meetup Pro and World Map invite links owned by `gundalow` to the current expiry date, first preview exact registered-city title matches, then apply the update explicitly:

```console
uv run python -m tools.environment.update_meetup_invite_expiry
uv run python -m tools.environment.update_meetup_invite_expiry --apply
```

The preview is the default. The updater includes pending and expired reusable links, validates their exact group grants, and changes only `expires_at`. Extending an expired link can make it redeemable again if it was not separately invalidated. Exhausted links are not returned by Discourse's pending/expired invite lists and cannot be updated by this script.

To generate the current JavaScript invite-code-to-city map for the Forum invite theme, set `DISCOURSE_API_KEY` and run:

```console
uv run python -m tools.environment.generate_invite_city_map
```

The read-only command validates the complete pending invite list and both registered invite sources for every active city before printing the map. Paste the output into the [Forum theme common JavaScript editor](https://forum.ansible.com/admin/customize/themes/20/common/js/edit).

## Pretix SSO staff accounts

The Pretix provisioner does not create control-panel users. Each staff member creates their own Pretix account by signing in through Forum SSO. The plugin links that account to the stable Forum user ID. This is separate from the Pretix customer account used for ticket checkout.

1. Have `admin@localhost` create a Pretix API token for `PRETIX_API_TOKEN` and store it in the authorized credential store. The token is for provisioning organizer settings, teams, metadata, and the event template; it does not create staff accounts. Use a token with only the permissions required by the [tooling specification](../reference/tooling-specification.md).
2. Run `uv run python -m tools.environment.provision_environment --pretix` from the Meetup repository root. The Forum SSO plugin, its Forum API configuration, and `organizer = ansible-meetups` in Pretix's `[discourse_auth]` settings must already be configured. The organizer and city teams must exist before organizer accounts sign in. Restart Pretix after changing `pretix.cfg`.
3. Have each staff member sign in to Pretix through Forum SSO. The first successful login creates the linked control-panel account.
4. Using `admin@localhost`, grant **Is site admin** (`is_staff`) to people who need site-wide Pretix administration. For staff who only need access to Meetup events, add them to **Ansible Meetup Staff** instead. Pretix admins manage these permissions; Forum groups do not grant site-wide access. Privileged SSO logins must satisfy the Forum 2FA challenge.

Keep `admin@localhost` as the local break-glass Pretix administrator and store its credentials securely. It is the recovery path if Forum SSO or the Forum API is unavailable.

If the SSO callback reports an email conflict, an existing Pretix account already uses the Forum email under another authentication backend. The plugin deliberately refuses to link that account by email alone. Do not create a duplicate Pretix user or try to change the backend manually; use an authorized Pretix site administrator to resolve the conflict before retrying SSO.

### Grant Meetup-wide event access

The provisioner creates the Pretix team **Ansible Meetup Staff** with permissions for all events in the Meetup organizer. It does not add team members, and this team has no organizer-level permissions. A Pretix site administrator can add an already-created SSO account to this team in the Pretix organizer's team settings. Team members must complete Forum 2FA when signing in. Use `is_staff` only when the person needs site-wide Pretix administration, not just access to Meetup event data.

City organizer access is separate: the provisioner creates each city's scoped Pretix team, and the auth plugin adds or removes membership from the matching team when a user with the corresponding `meetup-organisers-{city}` Forum group signs in. The provisioner does not create Pretix users or populate Forum groups. See [adding a city](adding-a-city.md) and [managing organisers](managing-organisers.md) for city-specific setup.

The provisioner sets `require_2fa=false` on the Pretix staff and city organiser teams. Pretix-managed 2FA is not required; privileged SSO logins are protected by Forum 2FA through DiscourseConnect.

## One-time archived-city cleanup

When retiring archived locations, start with a read-only plan:

```shell
uv run python -m tools.environment.archive_city_resources --dry-run
```

Review all deletion URLs and warnings. To run the cleanup, invoke the command without `--dry-run`; it prints the plan again and waits for `[yN]`. Only entering `y` or `Y` starts deletion. Any other response leaves Forum unchanged. Ambiguous or malformed state blocks cleanup for that city. This one-time utility connects only to Discourse, checks exact group/category/invite matches, reports member and owner counts, and does not connect to Pretix. Do not use it as part of routine provisioning.
