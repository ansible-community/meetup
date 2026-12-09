# Run Pretix from source

This procedure runs Pretix from a Git checkout for local integration work with
the Meetup auth plugin. Replace the example path with your Pretix checkout.

## Install Pretix and its development assets

From the Pretix repository root:

```console
cd /path/to/pretix
uv venv venv
source venv/bin/activate
uv pip install --python venv/bin/python --upgrade pip setuptools
uv pip install --python venv/bin/python --editable '.[dev]'
cd src
make npminstall
python manage.py collectstatic --noinput
```

Pretix reads development configuration from `~/.pretix.cfg` by default. Check
the Pretix development documentation if your checkout uses another
configuration path or database.

## Initialize the database and start Pretix

Apply migrations before opening the control panel. Creating the initial
administrator is a one-time step for a new local database:

```console
cd /path/to/pretix/src
source ../venv/bin/activate
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8000
```

If the server reports unapplied migrations, stop it, run `python manage.py
migrate` from `pretix/src`, then start it again. A successful Django system
check or a ready Vite process does not mean the database schema is initialized.
Missing-table errors on `/control/login` commonly mean this step was skipped.

## Reset a disposable local database

Only reset a database when its contents can be discarded. Stop Pretix first.
With Pretix's default SQLite configuration, the database is
`src/data/db.sqlite3` relative to the Pretix checkout:

```console
cd /path/to/pretix
rm src/data/db.sqlite3
cd src
source ../venv/bin/activate
python manage.py migrate
python manage.py createsuperuser
```

If `~/.pretix.cfg` sets a custom `datadir` or database name, confirm the actual
database path before deleting anything.
