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

   The checker verifies `organizer.teams:write` through Pretix's permission-gated team-list endpoint. It lists other required Pretix write permissions by name as `MANUAL`, because verifying them would require a write request. Forum write access is also `MANUAL`. Plugin installation/configuration, Pretix bootstrap-user state, worker restart state, and live end-to-end behavior require operator verification. It checks that `gundalow` has a usable primary Forum email, but never displays the address.
4. Run the environment provisioner from the repository root:

   ```console
   uv run python -m tools.environment.provision_environment --pretix --forum
   ```
5. Review output and verify the Forum groups, both city invite links, and categories, plus Pretix teams/template before creating events. The template enables the `pretix_discourse_auth` plugin and requires Forum SSO for public checkout; this event-level setting is inherited by future clones and covers all products.
6. Record and resolve any reported API errors; do not announce an event until the environment is reconciled.

Provisioning reconciles named Forum groups, invite links, categories, Pretix teams, organizer settings, and the event template. It corrects template SSO setting drift on each run. It does not change existing Meetup events. City invite links add new Forum users to the matching `meetup-attendee-{slug}` group, allow up to 5,000 redemptions, and expire on 2030-01-01. Review the [authentication specification](../reference/pretix-discourse-auth-specification.md) before changing access behavior.

For Meetup Pro migration and World Map invites, provisioning reconciles distinct invite links and tracking groups. Meetup Pro links add users to the matching `meetup-attendee-{slug}` group and `meetup-migrated-attendees`; World Map links add users to `meetup-attendee-{slug}` and the staff-only `meetup-worldmap` group. Both tracking groups are staff-only, have no public admission, membership requests, automatic email-domain membership, or group owners. They receive membership through their source-specific invite links, which allow up to 5,000 redemptions and expire on 2035-05-01.

| Invite source | Invite description/title | Groups added on redemption |
|---|---|---|
| Meetup Pro message | `Join Ansible {city display name}` | `meetup-attendee-{slug}` and `meetup-migrated-attendees` |
| World Map | `World Map invite: {city display name}` | `meetup-attendee-{slug}` and `meetup-worldmap` |

City attendee groups and both source-tracking groups have group visibility and member-list visibility set to staff-only (level 3). The invite links grant group membership only; they do not grant moderator or administrator privileges. The attendee groups do not receive category permissions; city event-category access is granted to that city's organiser group separately.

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

## Bootstrap Pretix control-panel access

The provisioner creates or retrieves Pretix control-panel accounts for the Forum usernames in the auth plugin's `BOOTSTRAP_ADMIN_USERNAMES` constant. It uses a plugin API endpoint because Pretix's standard API does not expose user creation. The provisioned accounts are linked to stable Forum user IDs and can sign in with Forum SSO. This is separate from the Pretix customer account created for ticket checkout.

### Local development and bootstrap accounts

Local Pretix source setup, installing and configuring the auth plugin, creating a local provisioning API token, and running `uv run python -m tools.environment.provision_environment --pretix` are documented in the [Pretix and auth-plugin development guide](contributing/pretix-discourse-auth.md). The local token has broad permissions for organizer and event reconciliation; use it only against a disposable local/test Pretix instance. Production provisioning uses separately authorized credentials.

### Grant site-admin access to a Forum SSO user

Pretix `is_staff` is a site-wide administrator permission. The provisioner creates or retrieves accounts in `BOOTSTRAP_ADMIN_USERNAMES` and reports each account's current site-admin state. It does **not** set `is_staff`; an existing Pretix site administrator must edit each account and enable **Is site admin**. Forum groups and the bootstrap allowlist do not grant this permission. After an account is made a site administrator, it must complete Forum 2FA when signing in.

Install the auth plugin and configure its Forum API connection in Pretix's `pretix.cfg` before running the provisioner. Before users sign in with SSO, also set `organizer = ansible-meetups` in `[discourse_auth]`, matching the Pretix organizer slug used by the tooling. The plugin uses this organizer to resolve `meetup-organisers-{city}` Forum groups to Pretix city teams during SSO login. The organizer and matching city teams must already be provisioned. Plugin settings are loaded at process startup, so restart Pretix after changing `pretix.cfg`. See the [auth configuration reference](../reference/pretix-discourse-auth-specification.md#44-configuration).

1. Confirm the Forum username is in `BOOTSTRAP_ADMIN_USERNAMES` in the installed plugin. The list is code-managed; changing it requires deploying the plugin change and restarting Pretix.
2. Run `uv run python -m tools.environment.provision_environment --pretix` from the Meetup repository root using the authorized production team API token with the permissions required for the complete Pretix phase in the [tooling specification](../reference/tooling-specification.md). The bootstrap-users endpoint alone accepts the `Ansible Meetup Staff` team token or a token with `organizer.teams:write` or template `event.settings.general:write`; those narrower team tokens may fail earlier in the complete reconciliation. The plugin endpoint creates or retrieves each allowlisted Pretix control-panel account and reports its Pretix user ID and current `is_staff` value.
3. Using your existing Pretix site-admin account, open **Users** (normally `/control/users/`), find the account, and enable **Is site admin** (`is_staff`). Run the Pretix phase again to confirm the reported value is enabled.
4. Have the new administrator sign in with Forum SSO. DiscourseConnect must confirm that the current Forum login completed 2FA. The plugin's `organizer` setting and matching city team must be configured before this login can succeed for a user with an organiser group claim.

If the Pretix installation does not yet have any working local site-admin account, first create a break-glass account in the Pretix server checkout and its configured Python environment with `python manage.py createsuperuser`. Keep its credentials in the authorized operator credential store. Use a different email from the Forum identity that will use SSO.

If the SSO callback reports an email conflict, an existing Pretix account already uses the Forum email under another authentication backend. The plugin deliberately refuses to link that account by email alone. Do not create a duplicate Pretix user or try to change the backend manually; use an authorized Pretix site administrator to resolve the conflict before retrying SSO.

### Grant Meetup-wide event access

The provisioner creates the Pretix team **Ansible Meetup Staff** with permissions for all events in the Meetup organizer. It does not add team members, and this team has no organizer-level permissions. A Pretix site administrator can add an already-created SSO account to this team in the Pretix organizer's team settings. Team members must complete Forum 2FA when signing in. Use `is_staff` only when the person needs site-wide Pretix administration, not just access to Meetup event data.

City organizer access is separate: the provisioner creates each city's scoped Pretix team, and the auth plugin adds or removes membership from the matching team when a user with the corresponding `meetup-organisers-{city}` Forum group signs in. Apart from the initial accounts in `BOOTSTRAP_ADMIN_USERNAMES`, the provisioner does not create Pretix users or populate Forum groups. See [adding a city](adding-a-city.md) and [managing organisers](managing-organisers.md) for city-specific setup.

The provisioner sets `require_2fa=false` on the Pretix staff and city organiser teams. Pretix-managed 2FA is not required; privileged SSO logins are protected by Forum 2FA through DiscourseConnect.

## One-time archived-city cleanup

When retiring archived locations, start with a read-only plan:

```shell
uv run python -m tools.environment.archive_city_resources --dry-run
```

Review all deletion URLs and warnings. To run the cleanup, invoke the command without `--dry-run`; it prints the plan again and waits for `[yN]`. Only entering `y` or `Y` starts deletion. Any other response leaves Forum unchanged. Ambiguous or malformed state blocks cleanup for that city. This one-time utility connects only to Discourse, checks exact group/category/invite matches, reports member and owner counts, and does not connect to Pretix. Do not use it as part of routine provisioning.
