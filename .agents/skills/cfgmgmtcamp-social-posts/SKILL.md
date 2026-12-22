---
name: cfgmgmtcamp-social-posts
description: Create a Markdown report of promotional posts for every talk on the CfgMgmtCamp 2027 Ansible track.
---

# CfgMgmtCamp Ansible social posts

Use this skill to prepare promotional copy for each talk assigned to the Ansible track at CfgMgmtCamp Ghent 2027.

## Retrieve the talks

From the repository root, run:

```console
uv run python tools/cfgmgmtcamp/fetch_ansible_talks/fetch_ansible_talks.py
```

The script defaults to `https://cfp.cfgmgmtcamp.org/ghent2027/schedule.json` and prints JSON containing the source URL and all exact, case-insensitive Ansible track matches. It also accepts `--schedule-url URL` to use another year's schedule. Use every returned talk. If the command fails, report the failure and do not invent or substitute talks.

## Write the report

Create `tools/cfgmgmtcamp/fetch_ansible_talks/cfgmgmtcamp2027_ansible_social_posts.md` with a top-level heading for each talk. Use this structure:

```markdown
# Talk title

**Speakers:** Names from the schedule
**When:** Date and start time, when provided
**Room:** Room from the schedule, when provided
**Schedule:** Talk URL, when provided

## Ansible Community Matrix NewsBot

@newsbot Post text, with no hashtags

## Fosstodon

Post text

## LinkedIn

Post text
```

Use the talk title and speaker names as listed. Base each post on the schedule abstract and details. Keep the writing factual, welcoming, and specific to that talk; do not add claims, session details, or promises that are absent from the schedule. When an abstract is missing, write a title and speaker focused invitation without guessing what the talk covers.

Tailor the copy to each audience:

- **Ansible Community Matrix NewsBot:** concise community announcement starting with `@newsbot`, with event timing and room when known, plus a welcoming invitation to attend. Do not include hashtags in this post so it can be copied directly into the Ansible Matrix social channel.
- **Fosstodon:** conversational, compact post with a clear reason to attend. Keep it comfortably within common post length limits.
- **LinkedIn:** polished professional announcement that explains the talk's relevance using only the supplied abstract.

For Fosstodon and LinkedIn, include `#CfgMgmtCamp` and `#Ansible`; add other tags only when they fit the talk (for example, `#Automation`, `#Linux`, `#DevOps`, or `#OpenSource`). Do not include hashtags in the Matrix NewsBot post. Avoid duplicate hashtags and do not put hashtags in the report headings.

Whenever a post names a room, phrase it as `in [room]` (for example, `in B.1.011`) so the location is clear. Start every Matrix NewsBot post with `@newsbot` so it is ready to copy into the Ansible Matrix social channel.

Keep one report section per returned talk, in schedule order. If the schedule returns no Ansible talks, create a short report explaining that no matching talks were listed and include the schedule URL.
