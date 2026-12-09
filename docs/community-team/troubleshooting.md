# Troubleshoot event tooling and access

Start by identifying which part is failing: Forum content or permissions, Pretix registration or dashboard access, or the provisioning tooling.

## Forum or organiser access

- Confirm the account can sign in to the Forum and has completed any required security challenge.
- Check the person is in the correct city organiser group and the city category permissions are reconciled.
- Compare the intended group and category names with the [tooling specification](../reference/tooling-specification.md).

## Pretix login or RSVP

- Verify the Pretix event is public, free, and has available capacity.
- Check the Forum-to-Pretix RSVP link and the Pretix-to-Forum backlink independently.
- For current-template events, confirm the event has `pretix_discourse_auth` enabled and `pretix_discourse_auth_require_checkout_sso` set to `true`. Rerun provisioning to correct the template for future events; this does not update existing events.
- If an attendee cannot return from Forum sign-in, check the Pretix and Forum SSO secret/configuration, Forum availability, and the attendee's Forum account status. Cancelled, expired, replayed, or invalid sign-ins must remain blocked. The attendee can restart from the Pretix checkout with their tickets selected again.
- Confirm the auth plugin configuration and authentication requirements in its [specification](../reference/pretix-discourse-auth-specification.md).
- For `Could not verify organiser access with Pretix`, first check Pretix logs. If they report `Pretix organizer configuration is missing or invalid`, set `organizer = ansible-meetups` in the `[discourse_auth]` section of Pretix's `pretix.cfg` (or the actual slug of the Meetup organizer if it differs), then restart Pretix. This value must match the organizer used by tooling. The plugin loads settings at process startup.
- After the organizer configuration is valid, verify the `meetup-organisers-{city}` claim resolves to exactly one city team under that organizer. A missing or ambiguous team rejects the SSO login before a session is established. The provisioning endpoint may already have created an allowlisted bootstrap account; running the Pretix provisioner also reconciles the city teams. Adding a city does not require an auth plugin edit or release.
- A successful Discourse Admin API request does not confirm organizer configuration: the API lookup checks Forum account status, while the organizer setting and team lookup are separate checks. Pretix's `unexpected origin` warning from its control-panel password-login form is a separate issue from the SSO callback failure.

## Provisioning failure

- Check the target environment URL and required API credentials without exposing secrets in logs or issues.
- Review the first reported API error and whether a previous run partially created resources.
- Resolve partial state before retrying; do not create duplicate events.
- Capture the command, sanitized error, and affected city/event when escalating to maintainers.
