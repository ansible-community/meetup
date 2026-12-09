# Community Team contributing guides

These guides cover local development and verification of the Pretix components
used by Meetup provisioning and Forum SSO.

- [Run Pretix from source](pretix-source.md): prepare a Pretix checkout, migrate
  its development database, and start the local server.
- [Develop and test the Pretix auth plugin](pretix-discourse-auth.md): install
  the plugin into Pretix, configure Forum authentication, run plugin CI checks,
  create a local provisioning token, and exercise Meetup provisioning.

Use local/test Pretix instances and credentials for these procedures. Do not
use local development tokens against production.
