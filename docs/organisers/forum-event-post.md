# Write and maintain the Forum event post

The Forum event topic is the lasting home for event details, questions, slides, and follow-up discussion. Pretix handles RSVP, while the Forum keeps the conversation together before and after the event.

Use the Markdown printed by `uv run python -m tools.events.create_event --draft` as the starting point. It includes the required headings and HTML comments with examples. Comments are not shown in the rendered Forum post. Replace them with confirmed information, or remove them before the event is announced. Do not leave instructions or unconfirmed promises in public copy.

## What the post should help someone do

An attendee should be able to answer these questions without hunting across multiple pages:

- What will I learn or be able to try?
- Is the session for me, and what do I need to know or bring?
- When and where is it? How do I arrive or join online?
- How do I reserve a place, and what does Forum sign-in mean?
- Where can I ask a question or request access support?
- After the event, where are the slides and how can I continue the discussion?

One clear RSVP link is the primary action before the event. Replies are the action that helps shape the agenda and keeps useful discussion visible afterward.

Pretix's direct-checkout, success-page, ticket, calendar-attachment, and manual email-template settings are documented in [Create an event](../community-team/creating-an-event.md). Its code-managed success page links back to the Forum topic and invites a reply; give people a specific, event-relevant question in the topic so that handoff can start a useful conversation. This guide focuses on the Forum post and its discussion lifecycle so those service settings do not need to be copied here.

## Section guide: what, why, and how

| Section | What to put there | Why it helps | How to keep it useful |
|---|---|---|---|
| Event title and opening | Practical topic, audience promise, and a short welcome. | Helps a new visitor decide whether the event is relevant and welcoming. | Say what people will learn or see. Avoid a title that is only a meetup number. Do not promise beginner level unless the session supports it. |
| Event details | Date/time and timezone are in the Forum event widget; give a clear venue or online joining summary in the post. | Prevents uncertainty about timing and format. | Use the confirmed local timezone, venue address, entrance, and online join instructions. Say when an unconfirmed detail will be updated. |
| `### Agenda` | A timed run of show, then a separate block for each confirmed session. | Lets people see the shape and level of the event before RSVPing. | Include welcome, session lengths, breaks, Q&A and networking. Use the session example below. |
| `### Call for proposals` | A low-pressure invitation to share a practical story, demo, workshop, or question. | Gives potential speakers a small first step, helps fill this programme, and starts relationships for future meetups. | Keep this section open throughout the event lifecycle. Before the programme is set, invite ideas for this event. After it is set, say that ideas for future meetups are welcome and explain how to start a conversation with the organisers. |
| `### RSVP` | The verified Pretix link and a friendly note explaining why sign-in returns people to the Forum. | Makes the next action clear and connects registration to the place where attendees can follow event updates and join discussion. | Say that Forum sign-in saves their place, Pretix brings them back to finish the RSVP, and the Forum topic is where the conversation continues. Let the Community Team add or reconcile the link. |
| `### Accessibility and getting there` | Entrance, public transport or parking, accessibility notes, and a contact route. | Makes it easier for people to decide whether they can attend and ask for help. | Publish confirmed facts. Avoid asking people to put private access details in a public reply; offer a direct organiser contact. |
| `### Questions and discussion` | A friendly invitation to ask, share a story, or contact organisers privately. | Gives newcomers and potential speakers a small action and starts useful public discussion. | Invite a rough story idea for this or a future meetup. Reply promptly. Link to a private organiser message for personal details; don’t ask for them in public. |
| `### Slides and resources` | After the event, speaker-approved slides, demos, notes, or recordings. | Gives attendees a durable reference and a reason to return to the topic. | Add links to the opening post after confirming what the speaker is comfortable sharing. If no resource is available, say so plainly. |
| `### Code of Conduct` | Link to the Ansible Community Code of Conduct. | Sets a clear expectation for a welcoming event. | Keep the link in place. Remind attendees about it during the event too. |

## Stage 1: publish an early draft

### What

Create the topic early enough for the community to find it and for potential speakers to respond. The post can say the agenda is in progress, but it must still have a useful event promise, a date and time, a place or format, and a low-pressure next step.

### Why

An early topic gives interested people a place to ask questions and share ideas. It also gives organisers one URL to keep current and use in social posts, calendars, and Bullhorn.

### How

1. Run the draft command and post its Markdown in the appropriate Forum category.
2. Write a practical opening such as: “Join Ansible Bristol to see how to keep network changes repeatable, ask questions, and meet local automation practitioners.”
3. Fill in confirmed details. For anything still being arranged, name an owner and a date for the next update.
4. Keep `### Call for proposals` while you are looking for sessions. Invite a rough idea rather than a polished abstract.
5. Keep the hidden Pretix pending marker until the Community Team provisions and verifies the registration link. The topic can remain a draft while the RSVP path is prepared.
6. Remove instructional example comments once you have filled in confirmed details. Keep the generated metadata and pending RSVP/contact markers intact until provisioning replaces them. Before release, confirm no pending markers remain and review the topic on desktop and mobile.

Example early agenda:

```markdown
### Agenda

- 18:00 Doors and welcome
- 18:15 Practical Ansible stories (speakers being confirmed)
- 19:00 Break and questions
- 19:15 Open discussion and networking
```

Avoid publishing speaker placeholders as if people have confirmed. Keep the call for proposals clear while the programme is open.

## Stage 2: add confirmed talks and speakers

### What

Give each talk or workshop its own heading and enough context to decide whether to attend.

### Why

Public event examples from CNCF groups commonly name the speaker, explain the technical problem, and describe what attendees will learn. Repeating that structure makes a multi-session agenda easier to scan and gives each speaker fair context.

### How

Copy this block once per confirmed speaker:

```markdown
### Keep network changes reviewable — Priya Shah

**Speaker bio:** Priya maintains automation for a regional network team and contributes to the `network_cli` collection.

**Forum account:** @priya-shah (if the speaker wants to share it)

Priya will show how the team tests a change before rollout and what they learned from a failed deployment.

**You’ll learn:** how to structure a small playbook check, where to review the diff, and one recovery step.
**Who it’s for:** network operators and anyone curious about Ansible automation.
**Prerequisites:** none; no Ansible experience is required for this demo.
**Format and duration:** 15-minute demo followed by 10 minutes of questions.
```

The example is illustrative. Ask the speaker to approve their name, short bio, role or organisation, public links, and any pronunciation detail they want to share. Keep employer and profile links optional. Agree the session promise, audience level, prerequisites, duration, A/V needs, and recording or photo preference with the speaker. Offer an outline review, a tech check, and a named organiser contact.

Keep the agenda in time order and make the total session time fit the event block. Keep the call for proposals open after the current programme is set. Make clear that new ideas are for future meetups, so nobody assumes a slot remains in this event. Encourage a rough idea and a reply to the topic; organisers can follow up and help shape it.

## Stage 3: add resources and invite post-event discussion

### What

Update the opening post with the recap and speaker-approved slides, demos, notes, and recording links. Then make a new reply with context and a question. Share that same Forum topic through Bullhorn.

### Why

The opening post is easy to find later and remains the canonical event record. A substantive reply keeps the update in the conversation and can notify people who follow or watch the topic. Bullhorn brings more readers back to that thread, where they can ask questions and learn from one another.

### How

1. Confirm each resource with the speaker. Do not imply that an RSVP grants recording or publication permission.
2. Replace the commented-out `### Slides and resources` example with the actual section and approved links. If there is no recording or public material, say so instead of leaving an empty heading.
3. Add a reply such as:

   > The slides and demo are now linked in the opening post. Which step would you try first, or where would a little more detail help? We’ll follow up here.

4. Share the Forum topic in Bullhorn with a short takeaway and the same invitation to reply. Link to the topic rather than copying the full resource list into the newsletter.
5. Answer follow-up questions in the topic. Add the next date or a small, specific invitation to help where appropriate.

## Ready-to-publish checklist

- The title, date/time, timezone, venue or online details, and capacity are correct.
- Each confirmed session has an approved title, speaker name, useful summary, audience/prerequisites, and duration.
- The call for proposals matches the programme status.
- The RSVP link is the one provisioned for this topic; the Forum sign-in requirement is clear.
- The access/contact details are accurate, and private information is requested through an appropriate channel.
- No placeholder comments or unconfirmed claims remain in public content.
- The opening post and the event link have been checked on desktop and mobile.

For provisioning and release steps, see [Create an event](../community-team/creating-an-event.md). For promotion, use the [pre-event post templates](social_media_post_templates/pre_event_post_templates.md). After the event, follow [After the Meetup](after-the-meetup.md).
