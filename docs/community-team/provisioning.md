# Provision the event environment

Use this procedure when installing or reconciling the shared Forum and Pretix setup. Access to API credentials and production systems must be limited to authorized Community Team maintainers.

## Prerequisites

- Access to the canonical `ansible-community/meetup` repository and its `uv` environment.
- Authorized Pretix and Forum API credentials configured as described in the [tooling specification](../reference/tooling-specification.md).
- A reviewed change for any city registry or environment configuration update.

## Procedure

1. Update the checkout and install locked dependencies with `uv sync`.
2. Confirm the target Pretix URL and Forum API credentials point to the intended environment. Production RSVP is [rsvp.ansible.com](https://rsvp.ansible.com); tooling defaults to localhost for development.
3. Run the read-only setup check from the repository root and resolve any `FAIL` results:

   ```console
   uv run python -m tools.environment.check_setup
   ```

   The checker verifies `organizer.teams:write` through Pretix's permission-gated team-list endpoint. It lists other required Pretix write permissions by name as `MANUAL`, because verifying them would require a write request. Forum write access is also `MANUAL`. Plugin installation/configuration, Pretix bootstrap-user state, worker restart state, and live end-to-end behavior require operator verification. It checks that `gundalow` has a usable primary Forum email, but never displays the address.
4. Run the environment provisioner from the repository root:

   ```console
   uv run python -m tools.environment.provision_environment --pretix --forum
   ```
5. Review output and verify the Forum groups, both city invite links, and categories, plus Pretix teams/template before creating events.
6. Record and resolve any reported API errors; do not announce an event until the environment is reconciled.

Provisioning reconciles named groups, invite links, and permissions. Meetup Pro migration links add users to exactly the matching `meetup-attendee-{slug}` group and `meetup-migrated-attendees`. World Map links add users to exactly the city attendee group and the staff-only `meetup-worldmap` tracking group. Each type has a distinct description and invite URL so reports can attribute redemptions by source. Both tracking groups are staff-only, have staff-only member lists, have no public admission, membership requests, automatic email-domain membership, or group owners, and receive membership through their invite links. Links allow up to 5,000 redemptions and expire on 2035-05-01. Review the specification before changing access behavior.

| Invite source | Invite description/title | Groups added on redemption |
|---|---|---|
| Meetup Pro message | `Join Ansible {city display name}` | `meetup-attendee-{slug}` and `meetup-migrated-attendees` |
| World Map | `World Map invite: {city display name}` | `meetup-attendee-{slug}` and `meetup-worldmap` |

City attendee groups and both source-tracking groups have group visibility and member-list visibility set to staff-only (level 3). The tracking groups also disable public admission, membership requests, automatic email-domain membership, and group owners. The invite links grant group membership only; they do not grant moderator or administrator privileges. The attendee groups do not receive category permissions; city event-category access is granted to that city's organiser group separately.

Invite reconciliation reads every pending-invite page before creating links, and serializes runs from the same checkout. Reuse requires an exact group grant set for either source. If it reports duplicate descriptions or conflicting group settings, stop and resolve those invites in Forum before rerunning; it will not create another link or invalidate existing links automatically. Avoid running provisioning concurrently from separate checkouts.

To update existing Meetup Pro and World Map invite links owned by `gundalow` to the current expiry date, first preview exact registered-city title matches, then apply the update explicitly:

```console
uv run python -m tools.environment.update_meetup_invite_expiry
uv run python -m tools.environment.update_meetup_invite_expiry --apply
```

The preview is the default. The updater includes pending and expired reusable links, validates their exact group grants, and changes only `expires_at`. Extending an expired link can make it redeemable again if it was not separately invalidated. Exhausted links are not returned by Discourse's pending/expired invite lists and cannot be updated by this script.

The provisioner sets `require_2fa=false` on the Pretix staff and city organiser teams. Pretix-managed 2FA is not required; privileged SSO logins are protected by Forum 2FA through DiscourseConnect.

## One-time archived-city cleanup

When retiring archived locations, start with a read-only plan:

```shell
uv run python -m tools.environment.archive_city_resources --dry-run
```

Review all deletion URLs and warnings. To run the cleanup, invoke the command without `--dry-run`; it prints the plan again and waits for `[yN]`. Only entering `y` or `Y` starts deletion. Any other response leaves Forum unchanged. Ambiguous or malformed state blocks cleanup for that city. This one-time utility connects only to Discourse, checks exact group/category/invite matches, reports member and owner counts, and does not connect to Pretix. Do not use it as part of routine provisioning.
