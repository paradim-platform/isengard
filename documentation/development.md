# Development

## Prerequisites

- Python 3.12 or newer and [uv](https://docs.astral.sh/uv/)
- Docker, for a local Orthanc

## Local setup

```bash
git clone https://github.com/paradim-platform/isengard.git
cd isengard
uv sync                                                  # dependencies
docker compose up -d orthanc                             # a local Orthanc on port 8042
uv run python manage.py migrate                          # SQLite in development
uv run python manage.py createsuperuser --noinput        # from the DJANGO_SUPERUSER_* variables of dev.env
uv run python manage.py tailwind install                 # Tailwind CSS
uv run python manage.py tailwind dev                     # Django and the Tailwind watcher (Linux, macOS)
```

On Windows, run `uv run python manage.py runserver` and `uv run python manage.py tailwind start` in two terminals. Then open
<http://localhost:8000/>.

`config/settings/dev.py` loads `dev.env` at start (the tests too) without overriding a variable already set in the shell.

## Quality checks and tests

```bash
uv run ruff check                    # lint
uv run ruff format                   # format (line length 180)
uv run python manage.py test         # the whole suite
```

Some tests store and read real instances: they need the local Orthanc on port 8042 (`test_upload`, part of
`test_ingestion_scope`, `test_orthanc`). Every other test stubs the functions of `apps.core.services.orthanc`.

## Conventions

- **Thin views, fat models and services**: business rules live in service modules or model methods, not in views or
  templates.
- **Authorization through `apps/albums/services/access.py` only**, in the HTML views, the REST API and DICOMweb alike. Never
  check visibility or permissions by hand. A new endpoint goes into `apps/albums/tests/test_authorization_matrix.py`.
- **Orthanc through `apps/core/services/orthanc.py` only**: views and services never build their own HTTP client. Use
  `orthanc_id` for every Orthanc call. Let the typed errors (`OrthancUnavailable`, `OrthancNotFound`, `OrthancRejected`)
  propagate; catch them only to degrade on purpose.
- **Orthanc is the source of truth**: removing or orphaning series in Isengard never deletes anything in Orthanc. The only
  Orthanc deletion is the rollback of an instance that a refused upload has just stored itself.
- **Models changes come with their migrations**, written for existing production data.
- Every write to an album's series also calls `apps.albums.services.activity.touch_album` (dates, cached statistics).

## Translations

The interface is in English (the source language), French and German. Strings are marked with `{% translate %}` /
`{% blocktranslate %}` in templates and `gettext` / `gettext_lazy` in Python; the catalogues live in
`locale/<code>/LC_MESSAGES/` (the `.po` sources and the compiled `.mo`, both committed). After adding or changing a string
(needs GNU gettext):

```bash
uv run python manage.py makemessages -a --no-wrap --ignore='.venv/*' --ignore='*/tests/*'
# translate the new empty or fuzzy entries of locale/fr and locale/de, then:
uv run python manage.py compilemessages --ignore='.venv/*'
```

## Signing an application in with a local Isengard

The OpenID Connect provider (`/o/`) is on in development, with a new signing key at each start (or the key of
`OIDC_RSA_PRIVATE_KEY`). To sign a local application in with it, add it in the admin
(<http://localhost:8000/admin/>, *Django OAuth Toolkit › Applications › Add*): client type `Confidential`, grant type
`Authorization code`, algorithm `RSA with SHA-2 256`, its redirect URI. Run the application on `127.0.0.1` rather than
`localhost`: browsers share cookies between the ports of a host, and the two sessions would replace each other.

## This documentation

The documentation is built with [MkDocs](https://www.mkdocs.org/) and Material for MkDocs from `documentation/` and
`mkdocs.yml`, and published on GitHub Pages by `.github/workflows/docs.yml` at every push to `main`. To preview it:

```bash
uv run --with-requirements documentation/requirements.txt mkdocs serve
```
