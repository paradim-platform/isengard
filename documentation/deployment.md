# Deployment and configuration

!!! abstract "In short"
    Isengard ships as one Docker image, `ghcr.io/paradim-platform/isengard`, that serves HTTP on port 8080. It needs a
    PostgreSQL database and an Orthanc server with its DICOMweb plugin, both reachable from the container only. Put a TLS
    reverse proxy in front of it, run the migrations once per release, and configure it with environment variables.

## The image

```bash
docker pull ghcr.io/paradim-platform/isengard:<version>
```

Every release tag of the repository publishes `ghcr.io/paradim-platform/isengard:<version>` and `latest` (also on Docker Hub
as `docker.io/paradim/isengard`). To build it from the sources:

```bash
docker build -f docker/Dockerfile -t isengard .
```

- **One container, two processes**: nginx (port 8080) in front of Gunicorn with Uvicorn workers (`GUNICORN_WORKERS`, four by
  default), both run by supervisord, as an unprivileged user.
- **Stateless**: sessions, upload progress, viewer launches and shared caches are in the database, so several containers can
  serve the same Isengard behind a load balancer, without sticky sessions.
- **Migrations are not run at start**: run `python manage.py migrate --noinput` once per release, before the new containers
  start (a one-off container of the same image, as the `migrate` service of `docker-compose.yaml`).
- **Limits**: request bodies up to 5 GB on the upload and DICOMweb routes, 1-hour proxy timeouts, REST API limited to 30
  requests per second per client address.
- The licence and the third-party notices are in the image, under `/usr/share/doc/isengard/`.

## What Isengard needs

```mermaid
flowchart LR
    B([Browsers, scripts, viewer]) -->|HTTPS| RP[TLS reverse proxy]
    RP -->|HTTP 8080,<br/>X-Forwarded-Proto: https| I[Isengard container]
    I --> DB[(PostgreSQL)]
    I -->|REST API + DICOMweb plugin,<br/>private network| O[(Orthanc)]
```

- **PostgreSQL** (`docker-compose.yaml` uses version 16). On PostgreSQL, the `pg_trgm` extension speeds up substring searches; without the right to
  create it, the migration goes on without the trigram indexes and says how to add them later.
- **Orthanc** with its **DICOMweb plugin** enabled. Never expose Orthanc's ports: Isengard alone should reach it, and DICOM
  data should come in through Isengard (web upload, STOW-RS), which records what it stores. If Orthanc's `LimitFindResults`
  option is set, give it at least 100: below, study searches still work but read Orthanc one study at a time, with a warning
  in the logs.
- **A TLS reverse proxy** in front of port 8080 that sets `X-Forwarded-Proto: https`. Isengard's cookies are `Secure`:
  browsers keep them on `http://localhost`, elsewhere only over HTTPS.

## Configuration

Isengard reads its configuration from environment variables. [`dev.env`](https://github.com/paradim-platform/isengard/blob/main/dev.env)
lists every variable it reads, with its default value or an example; the settings modules (`config/settings/`) document them.
The main ones:

| Variable | Purpose |
|---|---|
| `DJANGO_SETTINGS_MODULE` | The sign-in method: `config.settings.prod` (local accounts with `LOCAL_LOGIN=true`, or Microsoft Entra ID through `OAUTH_*`), `config.settings.prod_oidc` (an OpenID Connect provider) or `config.settings.prod_ldap` (an LDAP directory) |
| `DJANGO_SECRET_KEY` | Django's secret key (also signs the thumbnail URLs and, by default, the viewer JWTs). Required |
| `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | Host names Isengard answers to, and the origins allowed to POST besides the site itself (scheme included, no wildcard) |
| `ISENGARD_PUBLIC_URL` | Public URL of Isengard (JWT issuer, DICOMweb roots given to the viewer) |
| `DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USERNAME`, `DATABASE_PASSWORD` | PostgreSQL connection; `DATABASE_POOL_MAX_SIZE` connections per worker |
| `ORTHANC_URL`, `ORTHANC_USERNAME`, `ORTHANC_PASSWORD` | Orthanc REST API |
| `ORTHANC_VERIFY_SSL`, `ORTHANC_CA_BUNDLE_PATH` | TLS verification towards Orthanc (on by default) |
| `ORTHANC_NGINX_FRAMES` | Let nginx fetch the DICOMweb frames directly from Orthanc's DICOMweb plugin, once Django has authorized the series |
| `THUMBNAILS_VIA_NGINX` | Let nginx serve the cached thumbnails through signed URLs |
| `INGEST_CONCURRENCY`, `UPLOAD_BATCHING` | Ingestion tuning: instances in flight per request, batched web uploads |
| `OIDC_RSA_PRIVATE_KEY` | ID-token signing key of Isengard's OpenID Connect provider (`/o/`) |
| `EXTERNAL_VIEWER_URL`, `EXTERNAL_VIEWER_JWT_SECRET` | Address of the external viewer (empty: no viewer) and the key of its JWTs |
| `SECURE_HSTS_SECONDS` | Seconds of `Strict-Transport-Security`, sent with the answers to HTTPS requests: an hour by default, `31536000` (a year) once the site has run without incident, `0` for no header |
| `SECURITY_CONTACT` | Where to report a vulnerability found on this deployment, published at `/.well-known/security.txt`: one or several `mailto:` or `https://` URIs, comma-separated. Empty: no file |
| `CSP_REPORT_ONLY` | `true` puts the Content-Security-Policy of the pages in report-only mode (enforced by default): the way back, should a page break |
| `GUNICORN_WORKERS` | Workers per container |
| `LOG_LEVEL` | `DEBUG`, `INFO` (default), `WARNING`, `ERROR` or `CRITICAL` |
| `DJANGO_SUPERUSER_USERNAME`, `DJANGO_SUPERUSER_EMAIL`, `DJANGO_SUPERUSER_PASSWORD` | The first administrator, created by `python manage.py createsuperuser --noinput` |

### Sign-in

=== "Local accounts"

    `DJANGO_SETTINGS_MODULE=config.settings.prod` and `LOCAL_LOGIN=true`. Administrators create the accounts in the admin
    (`/admin/`).

=== "OpenID Connect"

    `DJANGO_SETTINGS_MODULE=config.settings.prod_oidc`, with `OAUTH_SERVER_URL`, `OAUTH_CLIENT_ID` and `OAUTH_CLIENT_SECRET`
    (and, if needed, `OAUTH_PROVIDER_NAME`, `OAUTH_SCOPES`, `OAUTH_UID_CLAIM`, `OAUTH_FETCH_USERINFO`). Register Isengard at the
    provider as a confidential client with the redirect URI `https://<host>/accounts/oidc/sso/login/callback/`; the provider
    must put the user's `email`, `given_name` and `family_name` in the ID token. Every user it lets in gets an account at
    their first sign-in.

=== "LDAP"

    `DJANGO_SETTINGS_MODULE=config.settings.prod_ldap`, with `LDAP_SERVER_URI`, `LDAP_BIND_DN`, `LDAP_BIND_PASSWORD`,
    `LDAP_USER_SEARCH_BASE` and `LDAP_REQUIRE_GROUP` (and, if needed, `LDAP_USER_FILTER`, `LDAP_USERNAME_ATTRIBUTE`,
    `LDAP_START_TLS`, `LDAP_CA_BUNDLE`). Isengard talks to the directory over TLS only (`ldaps://`, or `ldap://` with
    StartTLS), and creates an account at the first sign-in for the members of `LDAP_REQUIRE_GROUP`, nested groups included.

=== "Microsoft Entra ID"

    `DJANGO_SETTINGS_MODULE=config.settings.prod`, with `OAUTH_CLIENT_ID`, `OAUTH_CLIENT_SECRET` and `OAUTH_TENANT_ID`.

## Try it with Docker Compose

`docker-compose.yaml` pulls the latest published image (`ghcr.io/paradim-platform/isengard:latest`, pulled again at each
`up`) and starts Isengard (port 8080), its migration, Orthanc, PostgreSQL and the OxideViewer DICOM viewer (port 8081), with
local accounts and local defaults meant for a trial, not for production:

```bash
docker compose up -d
docker compose exec isengard python manage.py createsuperuser
```

Then open <http://localhost:8080/>; the eye icon of a study, or *Open in external viewer* on an album, opens it in OxideViewer
(`EXTERNAL_VIEWER_URL` and `ISENGARD_PUBLIC_URL` on Isengard's side, `OXIDEVIEWER_TRUSTED_ISSUERS` on the viewer's). Orthanc's
ports are published on `127.0.0.1` only, for development; remove them for
anything else than a trial. To run your own build instead, build the image (`docker build -f docker/Dockerfile -t
ghcr.io/paradim-platform/isengard:latest .`) and set `pull_policy: never` on the `isengard` and `migrate` services.

## Operations

- **Health**: `/health/live/` for the liveness, readiness and startup probes (it checks nothing external); `/health/` checks
  the database and Orthanc, for monitoring (HTTP 500 if a check fails). See
  [health checks](architecture.md#health-checks-and-observability).
- **Consistency with Orthanc**: `python manage.py check_orthanc_sync` lists, without patient data, the studies and series known
  to Isengard that Orthanc no longer holds; `--reconcile` also refreshes the cached instance counts and sizes of the series.
- **Upgrades**: pull the new image, run the migrations with it, then replace the containers.
- **Backups**: back up PostgreSQL (projects, albums, access rules, tokens) and Orthanc's storage (the images) together.
