# Create an event

The Community Team creates the Pretix registration by default. Add `--forum` to also create a Forum topic and link the two services. Event details do not synchronize between services.

## Gather details

Ask the organiser for the city, title, date, start/end time and time zone, format, venue or access details, capacity, description, and initial agenda. If creating a Forum topic, also collect the Forum organiser account. Confirm that the event is free and approved for publication.

## Create and review

1. Confirm that the city has been [provisioned](adding-a-city.md) and the organiser has access.
2. Configure `PRETIX_URL=https://rsvp.ansible.com` for production, then run the event creation module from the repository root. Replace the example values with the approved event details:

   ```console
   uv run python -m tools.events.create_event --city london --date 2026-10-31T18:00:00 --capacity 100 --forum --organiser FORUM_USERNAME
   ```

   Without `--forum`, the command creates only the Pretix event and does not require Forum credentials or `--organiser`. See the [tooling specification](../reference/tooling-specification.md) for all options and validation rules.
3. Review the Pretix registration page and, when `--forum` was used, the Forum topic and backlinks.
4. When a Forum topic was created, check that its RSVP link opens the matching Pretix event and that the Pretix event links back to the topic.
5. Before creating the first production event with this release, run the full [Forum SSO integration test plan](#forum-sso-integration-test-plan) in staging. For each production event, verify the cloned setting by API and perform only an approved shop/widget sign-in smoke test, stopping before order placement, before sharing the RSVP link externally.
6. Give the organiser the relevant event URL and appropriate dashboard access; ask them to verify public-facing details before promotion.

The provisioned template enables the Forum SSO requirement at event level, so it applies to all tickets and products, including products added later. New events cloned from the template inherit the requirement. Existing events are not changed by template reconciliation. Do not rely on changes in one service appearing in the other. Update the Forum topic and Pretix settings separately when required.

## Forum SSO integration test plan

This is an operator-run acceptance plan for proving the ticket-registration workflow against a newly cloned event in development or staging. It covers the public Pretix shop, embedded widget, Forum authentication, cart preservation, enforcement, and purchaser-to-Forum-ID linkage. See the [authentication specification](../reference/pretix-discourse-auth-specification.md) for protocol details and rejection behavior. This plan does not test or change organizer-issued orders, control-panel authorization, existing-event settings, or post-event report generation.

### Safety and scope

- Use an isolated development or staging Pretix instance with a dedicated test organizer, test event, and test attendees. The event-creation command publishes its event on the configured Pretix instance; never point this full test plan at production. Production checks are limited to the approved, non-ordering smoke test described above.
- The Forum SSO plugin can redirect to the Forum configured in Pretix. Use dedicated test accounts. Never suspend, silence, or otherwise change a real community member's account to test a rejection.
- Run provisioning only against the intended non-production Pretix environment. The Pretix provisioner reconciles teams, bootstrap users, and template state; it is not a read-only test command.
- Do not use `--forum` when creating a test event unless you also intend to create a Forum topic. Without `--forum`, the event can still use the Forum SSO plugin configured in Pretix.
- Keep API tokens, SSO callback URLs, callback query strings, email addresses, and attendee names out of screenshots, tickets, and shared test notes. Record only the test account label or a protected internal reference.
- The requirement applies to public shop and widget checkout for newly cloned events. Pretix admin/API order creation remains an organizer action. Template reconciliation does not retrofit existing events.

### Prepare the environment

1. Confirm you are on the intended Pretix development/staging URL and have a dedicated Pretix API token. Do not print or paste the token into the test record.
2. Confirm the auth plugin is installed and enabled for the event, all Pretix web/API workers have restarted after deployment or `pretix.cfg` changes, and the `[discourse_auth]` values point to the intended Forum, Admin API, and Pretix organizer. The plugin loads this configuration when its process starts.
3. From the Meetup repository root, install the locked tooling environment and run the read-only setup check:

   ```console
   uv sync
   uv run python -m tools.environment.check_setup
   ```

   Resolve `FAIL` results first. Treat `MANUAL` results as items requiring direct Pretix/Forum inspection; a successful setup check does not prove live SSO behavior.
4. If the test environment's template needs reconciliation, run the Pretix provisioner only after confirming the target environment:

   ```console
   uv run python -m tools.environment.provision_environment --pretix
   ```

5. Read the template through the Pretix API and confirm:
   - `plugins` contains `pretix_discourse_auth` on `ansible-meetup-template-v6`.
   - `GET /api/v1/organizers/{organizer}/events/ansible-meetup-template-v6/settings/` returns `pretix_discourse_auth_require_checkout_sso: true`.
   - A pre-existing event remains unchanged. Record its current value, but do not patch it as part of this test.
6. Select a dedicated active Forum test account and record its numeric Forum user ID in the restricted test record. Do not obtain it from callback URLs or logs.

### Create and inspect a test clone

1. Create one clearly identifiable test event with a small capacity and a future date. Replace the placeholders with an approved city, a future local date/time, and the development/staging URL:

   ```console
   PRETIX_URL=http://localhost:8000 uv run python -m tools.events.create_event \
     --city london --date "YYYY-MM-DDTHH:MM:SS" --capacity 5
   ```

   The command uses the template's `clone_from` query parameter and publishes the resulting event on that Pretix instance. Do not proceed if the output shows an unexpected host or event slug.
2. Read the created event and its settings through the Pretix API. Confirm the plugin is enabled and `pretix_discourse_auth_require_checkout_sso` is `true`. This read-back proves the clone received the enforced setting; do not infer it from the template alone.
3. Open the public shop and add the default RSVP ticket. Then add a second active test product to the cloned event through Pretix, attach it to an available quota, and verify it also requires Forum SSO. The event-level setting should cover products added after cloning.
4. Open the event's embedded widget on a test page and confirm the widget uses this same event and its namespaced cart. Keep that page private to the test team.

### Run attendee checkout scenarios

Use a fresh browser profile for each independent identity test. Keep the same profile from the start of checkout through the Forum callback unless a case explicitly tests a missing or rotated session.

| ID | Scenario and steps | Expected result |
|---|---|---|
| A0 | In staging, choose a pre-existing event with the SSO setting false or unset. Read its setting, open its public shop, and advance to the point before placing an order. Re-read the setting. | Provisioning has not changed the event, and no new Forum SSO step is injected by this feature. Do not place an order or edit this event during the check. |
| A1 | In a signed-out browser, select the default ticket in the public shop and continue. Try to reach the final confirmation step directly as well as by following checkout navigation. | The Forum sign-in step appears before order confirmation. Direct navigation cannot bypass it; no order is placed. |
| A2 | Start checkout, choose **Continue to Forum sign-in**, authenticate as an active ordinary test attendee, and complete any Forum challenge presented. | The browser returns to the same event and selected cart. Checkout can continue and the order is attached to the attendee's Forum-linked Pretix customer. |
| A3 | Repeat A1–A2 through the embedded widget. | Sign-in opens as a top-level navigation; on return, the same widget cart and selected product are present. Checkout remains within the intended event/widget context. |
| A4 | After a successful Forum sign-in, start a second order in the same browser session. | The existing Forum-authenticated customer session is reused; the new cart is bound to that customer and checkout does not require another Forum login. |
| A5 | In a test browser already signed in to a different Pretix customer, select a ticket and complete Forum SSO as the test attendee. | The customer identity switches to the Forum-linked customer, the previous customer session ends, and the validated active cart is restored. Checkout can continue without losing the selected ticket. |
| A6 | Where native Pretix customer passwords are enabled, sign in to a separate password-only test customer and begin checkout. Also try the guest path. | Neither a Pretix password session nor guest checkout satisfies the requirement. Both must reach the Forum SSO step before confirmation. Use a different email from the Forum test identity so an email-conflict case does not mask this result. |
| A7 | Sign in through Forum SSO, log out of the Pretix customer account, then sign in again using only the password-only test account if available. | The old Forum marker is invalid after customer logout/session rotation. The password-only session must complete Forum SSO before ordering. |
| A8 | Cancel at the Forum sign-in page and return to Pretix. | Checkout remains blocked, no customer/order is created for the attempt, and the attendee can restart from the event shop. |
| A9 | Use a dedicated silenced test Forum account. For a suspended test account, verify Discourse blocks sign-in before callback where possible. | Silenced accounts are rejected by the Admin API status check. Suspended accounts cannot complete SSO (with the callback status check as defense-in-depth). Neither can place an order. Do not change a real user's moderation status. |
| A10 | Start a sign-in and wait more than 10 minutes before completing it. Then, separately, replay a completed callback by using browser history/reload before placing an order. | Expired and replayed callbacks are rejected; a rejected attempt creates no additional order. Restarting from the shop is the recovery path. Do not copy callback URLs into notes or logs. |
| A11 | With a dedicated Pretix customer using the Forum email but a different identity, attempt Forum checkout. | The plugin refuses email-only linking and does not attach the order to the unrelated customer. Resolve the test fixture before continuing. |

Do not intentionally break the shared production Admin API key or cache to test failure behavior. If you need to verify fail-closed handling for API/cache outages or tampered signatures, do so in an isolated staging instance with an approved method, then restore configuration before continuing. Expected result: checkout remains blocked and no Forum-linked customer/order is created from the failed callback.

### Verify the order-to-Forum-ID link

After A2 or A3 succeeds, use an authorized Pretix API token with permission to read the event's orders and the organizer's customers:

1. Read the test event's orders from `/api/v1/organizers/{organizer}/events/{event}/orders/`, following pagination if needed, and note the order's `customer` identifier.
2. Read `/api/v1/organizers/{organizer}/customers/`, following pagination, and find the customer with that `identifier`.
3. Confirm its `external_identifier` is `forum:{id}`, where `{id}` matches the dedicated Forum test account's numeric user ID. Confirm the order has a non-null customer.

This verifies purchaser-level data availability only. It does not establish that separately named ticket holders each authenticated to the Forum, and it does not generate a post-event report. Keep the ID-to-person mapping in an appropriately restricted test record.

### Record results and stop conditions

Record the Pretix environment, test event slug, template/plugin setting read-back, browser type, scenario IDs, pass/fail, sanitized error text, and any relevant Pretix log timestamp. Do not record SSO query strings, secrets, or unnecessary attendee data.

Stop the test and do not promote the event if guest or password-only checkout reaches confirmation, the cart is lost during valid SSO, a silenced account is accepted, the order has no Forum-linked customer, or a test event was created on an unintended host. Capture sanitized evidence and use the [troubleshooting guide](troubleshooting.md) before retrying.

After testing, unpublish the staging test event or remove it only if it has no orders and the authorized Pretix operator confirms deletion is safe. Remove or deactivate dedicated test accounts only through the normal account lifecycle. Never change settings on an existing public Meetup event as part of this test.
