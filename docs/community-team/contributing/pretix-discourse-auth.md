# Develop and test the Pretix auth plugin

Use this guide to run the Forum SSO plugin in a local Pretix checkout and
verify the plugin and Meetup provisioning integration. First follow [Run
Pretix from source](pretix-source.md), including database migration. Keep
Forum secrets and Pretix tokens private, and use the token below only against
local/test Pretix.

## Install the plugin into Pretix

Install the plugin checkout into the Python environment used by Pretix. Do not
install it only into a separate plugin environment:

```console
uv pip install --python /path/to/pretix/venv/bin/python --editable /path/to/pretix-force-sso
```

## Configure local Forum authentication

Pretix development reads `~/.pretix.cfg`. Add the backend to any existing
`auth_backends` value and configure the plugin:

- Get the shared DiscourseConnect provider secret from [Forum Admin →
  DiscourseConnect provider secrets](https://forum.ansible.com/admin/config/login-and-authentication/discourseconnect?filter=discourse_connect_provider_secrets). Put that value in `sso_secret`.
- Create or retrieve the Forum API key named `pretix-discourse-ro` on the
  [Forum API keys page](https://forum.ansible.com/admin/api/keys/), with **All
  Users** access and **Global read** scope. Put the generated key value (the
  secret, not the key's display name) in `api_key`.
- Set `api_username` to the Forum username that owns the API key. The plugin
  sends this username in the `Api-Username` request header.

```ini
[pretix]
# Keep any other required backends in this comma-separated value.
auth_backends=pretix.base.auth.NativeAuthBackend,pretix_discourse_auth.backend.DiscourseAuthBackend

[discourse_auth]
url=https://forum.ansible.com
sso_secret=PASTE_THE_DISCOURSECONNECT_PROVIDER_SECRET
api_key=PASTE_THE_GENERATED_PRETIX_DISCOURSE_RO_KEY
api_username=THE_FORUM_USERNAME_THAT_OWNS_THE_KEY
organizer=ansible-meetups
api_timeout=10
```

The current plugin reads `url`, `sso_secret`, `api_key`, `api_username`,
`organizer`, and optional `api_timeout`. Older example keys such as
`host_prefix`, `team_template`, and `enforce_2fa_privileged` are not consumed
by the plugin. Restart Pretix after changing this file; settings load at
process startup. Keep Forum API keys and the shared SSO secret out of source
control and logs.

## Run the plugin checks

From the plugin repository root, create the locked development environment and
run the same coverage and lint checks used by CI:

```console
uv sync --locked --group dev
uv run pytest --cov=pretix_discourse_auth.backend --cov=pretix_discourse_auth.views --cov-report=term-missing --cov-fail-under=60 tests
uv run ruff check pretix_discourse_auth tests
uv run ruff format --check pretix_discourse_auth tests
uv run isort --check-only pretix_discourse_auth tests
uv run flake8 pretix_discourse_auth tests
uv run black --check pretix_discourse_auth tests
```

To test a change in the running Pretix checkout, install this checkout
editable into the Pretix environment using the command above, then restart the
Pretix development server.

## Build and check a distribution

The plugin CI packaging job checks the source manifest, builds an sdist, and
validates it with Twine. Run the equivalent checks from the plugin repository
root:

```console
uv sync --locked --group dev
uv run --with check-manifest check-manifest .
uv run --with pretix-plugin-build --with setuptools python setup.py sdist
uv run --with twine twine check dist/*
```

The editable install is intended for local development. Use the project's
release and deployment process for published installations.

## Create the local Pretix provisioning token

The Meetup `--pretix` phase needs organizer and event permissions to reconcile
the organizer, teams, settings, products, and event template. Create a
dedicated local team token in Pretix:

1. Sign in to the local Pretix instance with a site administrator account and
   enter **Admin Mode**.
2. Open **Organizers** and create an organizer with:
   - **Name:** `Ansible Meetups`
   - **Short form:** `ansible-meetups`
3. Open **Teams** and create a team with:
   - **Team Name:** `Meetup Provisioner`
   - **All organizer permissions:** checked
   - **All events (including newly created ones):** checked
   - **All event permissions:** checked
4. Open **API tokens**, enter `meetup-provisioning` as the token name, and
   select **Add**.
5. Copy the token shown at the top of the screen. Pretix will not display the
   secret again. Treat it as a password and export it in the shell where the
   provisioner will run:

   ```console
   export PRETIX_API_TOKEN='paste-the-local-token-here'
   ```

This token has broad access by design for local reconciliation. Never use it
against production or commit it to a file or shell script. Pretix explains
[team API tokens](https://docs.pretix.eu/dev/api/tokenauth.html) and [team
permissions](https://docs.pretix.eu/guides/teams/).

## Run Meetup Pretix provisioning locally

Ensure local Pretix is running at `http://localhost:8000`, its database has
been migrated, and the auth plugin is installed and configured. From the root
of the `ansible-community/meetup` checkout, run:

```console
uv sync
export PRETIX_URL=http://localhost:8000
uv run python -m tools.environment.provision_environment --pretix
```

The command reads `PRETIX_API_TOKEN` from the environment. It does not require
`DISCOURSE_API_KEY` and does not run the Forum provisioning phase. It does
modify the local organizer, teams, and template; it is not a dry run. It does
not create Pretix control-panel users. A test user creates a linked Pretix
account on their first successful Forum SSO login; use an existing local
Pretix administrator to grant `is_staff` if required. HTTP 403 responses
usually mean the token/team permissions or all-events access are incomplete.
See the [tooling
specification](../../reference/tooling-specification.md) for the scopes used
by the full provisioning phase.

For end-to-end checks of public checkout and the Forum SSO flow, follow the
[Pretix auth integration test plan](../creating-an-event.md#forum-sso-integration-test-plan).
