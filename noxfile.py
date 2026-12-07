import nox


@nox.session
def build(session: nox.Session) -> None:
    """Build the Ansible Community Meetup documentation."""
    session.install("-r", "docs-requirements.txt")
    session.run("zensical", "build", "--strict", *session.posargs)


@nox.session
def serve(session: nox.Session) -> None:
    """Serve the documentation locally with live reload."""
    session.install("-r", "docs-requirements.txt")
    session.run("zensical", "serve", *session.posargs)
