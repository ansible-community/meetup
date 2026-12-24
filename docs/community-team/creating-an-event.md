# Create an event

The Forum post is the source of truth for community events. The CLI prints raw Markdown for an organizer to post manually in the Forum category they choose. The Community Team reviews the post, creates the Pretix registration and an unlisted Luma event, and checks the links. Luma registration remains closed so attendees RSVP through Pretix.

## 1. Organizer drafts a Forum post

Run from the repository root to print the raw Forum Markdown:

```console
uv run python -m tools.events.create_event --draft
```

The prompts collect the Forum username, city slug, event title, local start/end date-times, timezone, capacity, venue, agenda, and CFP instructions. You can pass `--organiser`, `--city`, `--date`, `--capacity`, and `--venue` to skip those prompts. City input is case-insensitive and is normalized to lowercase before registry lookup and storage. The script prints the complete Markdown and exits without calling the Forum API. Copy the output into a new Forum post in your chosen category. Membership in `meetup-all-organizers` and the city's `meetup-organisers-{city}` group is checked later during provisioning. Provisioning also lets everyone start a private message to the city organiser group.

Keep `meetup-all-organizers` synchronized with active organizers; that automation is managed outside this repository. The Forum post contains editable hidden metadata for city, capacity, organizer, Pretix URL, and Luma URL.

## 2. Review the Forum post

Review the complete post before provisioning, whether it is still in the chosen draft category (including a public test category such as Sandbox) or has been moved to its public Events subcategory:

- Event block and topic title agree; confirm the Event block displays the intended date, time, and timezone.
- The event can be announced while the agenda is still in progress. Keep that status clear, then add confirmed speakers, session levels, prerequisites, and timings as they are agreed.
- The post links to the Forum Events category for other meetups, includes a Forum account placeholder in each speaker block, and points to the previous event slides topic.
- Keep the call for proposals open throughout the event lifecycle. When the current programme is set, invite practical ideas for future meetups and follow up with potential speakers.
- The venue or online location is confirmed before the post is made public. Arrival and access information is accurate, and personal access questions have a private organiser contact link.
- City, capacity, and organizer metadata are correct.

The script catches schedule mismatches and obvious CFP placeholders. It does not validate the agenda or speaker details, so organisers should update the topic as details become confirmed.

## 3. Community Team creates Pretix and Luma

Start with a no-write plan:

```console
uv run python -m tools.events.create_event --forum-topic https://forum.ansible.com/t/london-meetup/12345
```

After checking the plan and source post, run:

```console
uv run python -m tools.events.create_event --forum-topic https://forum.ansible.com/t/london-meetup/12345 --apply
```

The command asks for confirmation before writes. It validates the Forum topic, Pretix template/team, and Luma calendar access, then creates or reconciles the Pretix event and private Luma listing. The plan reports all independent Forum checks together; resolve failures and rerun the dry run. Pretix events clone `ansible-meetup-template-v6`; checkout requires Forum SSO, goes directly to checkout, skips invoice details, and requires attendee names. The command also sets the success page and ticket/email attachment settings. The success page links back to the Forum topic, asks attendees to reply with a question or talk idea, invites them to share the event, and gives new and experienced attendees a welcoming next step. It includes a private organiser message link for access questions. The command reconciles matching existing events, but does not manage the PDF plugin/provider or email subjects and bodies.

Configure the template's **Free order**, **Placed order**, and **Order requires approval** email subjects as `{event}`. Include the community links from the [tooling specification](../reference/tooling-specification.md), the live calendar URL `https://rsvp.ansible.com/ansible-meetups/{event_slug}/ical/`, and the current Forum post URL in the email body. Pretix's public settings API cannot update email content or read the `forum_topic_url` metadata, so edit the template and each existing event manually. The attached `.ics` is a snapshot; `/ical/` is the live calendar feed.

Use the email body to bring attendees back to the Forum conversation. For example:

> Thanks for reserving a place at **{event}**. We’re looking forward to seeing you.
>
> **Read the agenda, ask a question, or suggest a talk for this or a future meetup:** {forum_topic_url}
>
> New to Ansible or a long-time user? You’re welcome. Check the event post for each session’s level and prerequisites. Since January 2026, most Ansible Community events have moved from Meetup Pro to the Forum for updates and discussion. Visit the topic to follow updates or ask a question; Pretix handles your RSVP. Share the Forum post with a colleague who might enjoy learning or comparing practical experience.
>
> For a personal access question, use the private organiser contact link in the Forum post. Please keep personal details out of public replies.

The Forum topic is the primary event link in the email; keep the direct Pretix URL available for channels that need it. Update the template and existing events manually, since the API does not manage email subject or body content.

PDF output needs a separate manual setup. On the template, enable **PDF ticket output** in **Settings → Plugins**, then enable its provider in **Settings → Tickets → Download formats**. Check that the default layout has a QR/barcode containing the ticket secret for Pretix Device check-in. Repeat the plugin and provider steps on existing events; template changes apply to future clones. The RSVP product must generate tickets for Pretix to attach the PDF. Luma registration stays closed; RSVP remains in Pretix.

Keep the topic outside Events while creating and checking the Pretix RSVP link. It may be in a public testing category such as Sandbox. Moving the topic into a public Events category is a separate human release step: thousands of Forum users may be notified, so verify the Pretix link before moving it. The general `sync_luma` command remains scoped to Events and its subcategories.

If any write fails, inspect Pretix and Luma using the Forum backlink before retrying. The script uses those links to recover a partially completed run and avoid duplicates.

## 4. Community Team releases the event

Before release, open the Pretix RSVP page, confirm its capacity and event details, follow the RSVP link from the Forum post, and open the unlisted Luma event through its direct link. The top and bottom of the Luma description each link to Pretix for RSVP and the Forum for event updates and discussion. Test links signed out. The private Luma event is hidden from listings while the Forum draft is outside Events; `registration_open=false` keeps Luma registration closed.

A Community Team member publishes the Forum post using the appropriate Forum category action only after the Pretix RSVP link has been added and tested. This move is the public release gate and may notify thousands of Forum users. After the post is public, run the Luma sync to make the event public and listed:

```console
uv run python -m tools.events.sync_luma --apply --select 12345
```

Review the plan and confirm. The general sync checks public readability with an unauthenticated request to the Forum topic and is scoped to Events and its subcategories. It does not infer public access from a category ID. If the Forum post is not anonymously readable and has no linked Luma event, the general sync skips it; a linked Luma event is made private if the Forum post becomes unreadable. If public-read status cannot be checked, the sync fails before writes. It checks again before each apply and aborts if public-read status changed after the plan, so rebuild the plan and review it again. After the topic is moved into Events, a rerun changes Luma visibility to public while keeping `registration_open=false`. If this step fails, retry after reviewing the Luma plan; Pretix remains the RSVP route.

## Promotion

The Forum post carries the event details and Pretix RSVP link. The Luma page gives attendees direct links to RSVP in Pretix and find updates and discussion on the Forum. The tooling does not generate social-share links.

See the [tooling specification](../reference/tooling-specification.md) for CLI options, validation rules, and API details.

## First-use verification

Before the first public event, exercise the workflow with a test topic outside Events and a private Luma event:

- Verify `--draft` only prints Markdown, then manually create a Forum post in any category and check that the provisioning dry run reports its category and phase without rejecting it.
- Verify Pretix capacity, RSVP, and city-team permissions; verify the Luma event is unlisted while the Forum topic is outside Events (including a public Sandbox topic), its direct link opens signed out, and registration remains closed. After moving the Forum topic into Events, rerun the sync and verify Luma becomes public without opening registration.
- Confirm the city organiser group allows messages from Everyone and that provisioning reconciles this setting on existing city groups.
- Confirm the cloned event has the `pretix_discourse_auth` plugin enabled, `pretix_discourse_auth_require_checkout_sso=true`, and `redirect_to_checkout_directly=true`. Direct checkout skips the cart review page after adding the free RSVP; Forum sign-in and required attendee names remain. Confirm the success page has the event's Forum post link, future-speaker invitation, share action, newcomer welcome, and private organiser contact link. The [Forum SSO specification](../reference/pretix-discourse-auth-specification.md) describes the checkout behavior.
- Confirm PDF output is enabled on the template and cloned event. Preview the ticket and scan its QR code with Pretix Device.

## Forum SSO integration test plan

Run this acceptance test in an isolated Pretix development or staging environment with dedicated test accounts. Do not place test orders against production or change a real Forum account's moderation status.

1. Set `PRETIX_URL` to the intended test host and run `uv run python -m tools.environment.check_setup`. Confirm the Pretix template has the `pretix_discourse_auth` plugin, `pretix_discourse_auth_require_checkout_sso=true`, and `redirect_to_checkout_directly=true`. If any check fails, reconcile the test environment with `uv run python -m tools.environment.provision_environment --pretix` and check again.
2. Create a reviewed Forum test topic, then run the `create_event --forum-topic` dry run and `--apply` against that topic. Confirm the event is created on the test Pretix host, cloned from the configured template, and its RSVP URL is written into the Forum post.
3. In a signed-out test browser, select the RSVP ticket. Confirm checkout requires Forum sign-in before order confirmation, then returns to the same event with the cart intact. Use an active test Forum account and verify its Pretix customer has the matching `forum:{user_id}` external identifier.
4. Confirm a Pretix password session or guest session alone cannot pass the Forum SSO step. Exercise expired or cancelled SSO only with dedicated test accounts; expected behavior and failure cases are documented in the [plugin integration guide](contributing/pretix-discourse-auth.md).
5. Stop if checkout reaches order confirmation without Forum authentication, the event is created on the wrong host, or the cart/Forum identity is not preserved. Do not promote the Forum topic until RSVP and Luma links are reviewed.
