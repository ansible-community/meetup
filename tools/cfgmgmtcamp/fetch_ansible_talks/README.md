# CfgMgmtCamp Ansible Talks

Fetch the CfgMgmtCamp schedule and list all talks assigned to the Ansible track. The output can be used as JSON for social post drafting or as a Markdown table for a Forum event post.

## Quick Start

From the repository root:

```console
# Retrieve talk details as JSON
uv run python tools/cfgmgmtcamp/fetch_ansible_talks/fetch_ansible_talks.py

# Create a copyable table for a Forum event post
uv run python tools/cfgmgmtcamp/fetch_ansible_talks/fetch_ansible_talks.py --format markdown

# Omit the time and room columns while those details are still changing
uv run python tools/cfgmgmtcamp/fetch_ansible_talks/fetch_ansible_talks.py \
  --format markdown --omit-time-and-room
```

The script defaults to the CfgMgmtCamp Ghent 2027 schedule. Use `--schedule-url` to fetch another schedule:

```console
uv run python tools/cfgmgmtcamp/fetch_ansible_talks/fetch_ansible_talks.py \
  --schedule-url https://cfp.cfgmgmtcamp.org/ghent2028/schedule.json \
  --format markdown
```

## Markdown Table Output

The `--format markdown` option prints one row per Ansible track talk, with the talk title linked to its CFP page when a URL is available:

```markdown
| Date       | Time  | Room    | Talk                                                                                                                                   | Speaker(s)      |
| ---------- | ----- | ------- | -------------------------------------------------------------------------------------------------------------------------------------- | --------------- |
| 2027-02-01 | 14:00 | B.1.011 | [Unified Collection Testing Strategy for Red Hat Maintained Certified Collections](https://cfp.cfgmgmtcamp.org/ghent2027/talk/KEN9ZY/) | Daniel Brennand |
```

Add `--omit-time-and-room` to leave out the time and room columns:

```markdown
| Date | Talk | Speaker(s) |
| --- | --- | --- |
| 2027-02-01 | [Unified Collection Testing Strategy for Red Hat Maintained Certified Collections](https://cfp.cfgmgmtcamp.org/ghent2027/talk/KEN9ZY/) | Daniel Brennand |
```

## Command Line Reference

| Option               | Default                                               | Description                             |
| -------------------- | ----------------------------------------------------- | --------------------------------------- |
| `--schedule-url URL` | `https://cfp.cfgmgmtcamp.org/ghent2027/schedule.json` | Schedule JSON URL to retrieve.          |
| `--format FORMAT`    | `json`                                                | Output as `json` or a `markdown` table. |
| `--omit-time-and-room` | Off                                                  | With Markdown output, omit the time and room columns. |

By default, the table includes the date, start time, room, linked talk title, and speakers. JSON output also includes the abstract and other available talk metadata.

## Social Media Posts

The [CfgMgmtCamp social posts skill](../../../.agents/skills/cfgmgmtcamp-social-posts/SKILL.md) uses the JSON output to create platform-specific posts. It writes the generated report to `tools/cfgmgmtcamp/fetch_ansible_talks/cfgmgmtcamp2027_ansible_social_posts.md`.

## Requirements

The script uses the repository's `requests` dependency and should be run with `uv run` from the repository root.
