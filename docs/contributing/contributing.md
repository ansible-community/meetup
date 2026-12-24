# Contribute to Meetup documentation

The Ansible Community Meetup documentation is maintained in the open in [ansible-community/meetup](https://github.com/ansible-community/meetup). Small corrections and larger improvements are welcome.

This guide is for improving the Meetup toolkit and its documentation. If you want to take part in a community event, see [ways to help as an attendee, speaker, or organiser](../organisers/role.md#start-with-one-small-contribution); event-specific questions and talk ideas belong in the Forum event topic or with its organiser.

## Make a documentation change

1. [Report documentation feedback](https://github.com/ansible-community/meetup/issues/new/choose)
   if a guide is unclear, outdated, or missing. Open a discussion when the
   change needs coordination, especially when it changes Meetup policy or
   shared service behavior.
2. Edit the relevant Markdown page. Prefer improving the existing guide over adding a second page that covers the same task.
3. Preview locally from the repository root:

   ```console
   uvx nox -s serve
   ```

   Nox creates an isolated environment and installs the documentation
   dependencies from `docs-requirements.txt`. The preview server supports
   live reload. To run the same strict documentation build used by CI, run:

   ```console
   uvx nox -s build
   ```

4. Check the page navigation and links, then submit a pull request explaining the reader task the change improves.

A documentation-only contribution does not require changes to the Python tooling. Follow the project's CI results before merging.

## Keep specifications aligned

Changes to operational tooling should update [the tooling specification](../reference/tooling-specification.md) and any affected Community Team task guide. Changes to Pretix authentication behavior should update [the authentication specification](../reference/pretix-discourse-auth-specification.md) and be coordinated with the standalone plugin repository. These specifications live here so contributors can review the documented contract alongside the guides.

All contributors follow the [Ansible Community Code of Conduct](https://docs.ansible.com/projects/ansible/devel/community/code_of_conduct.html).
