# Architecture and internals

!!! abstract "In short"
    Isengard is a single web application that sits **in front of** the Orthanc DICOM server. It keeps, in its own database,
    the projects and albums, who may access them, and a short summary of each study and series. The images stay in Orthanc:
    Isengard fetches them when someone asks, and only after checking their rights. If Isengard stops, no image is lost; if
    Orthanc stops, Isengard answers an explicit "service unavailable".

## Technology

| Layer | Choice |
|---|---|
| Language and framework | Python, Django 5.2; every view is an `async def` function |
| Application server | Gunicorn supervising Uvicorn workers (ASGI), behind nginx **in the same container image** (supervisord runs both) |
| Web interface | Server-rendered pages enhanced with HTMX, styles generated with Tailwind CSS; JavaScript libraries served by Isengard itself |
| Database | PostgreSQL (SQLite in development): metadata, access rules, sessions, token digests, shared caches |
| DICOM server | Orthanc with its DICOMweb plugin, reached over HTTP through a single gateway module |
| REST API | django-ninja, OpenAPI description |
| Sign-in | django-allauth: local accounts, Microsoft Entra ID, a generic OpenID Connect provider; an LDAP directory through `ldap3` (`apps/core/ldap_auth.py`) |
| Identity provider for other applications | django-oauth-toolkit (OpenID Connect, authorization code with PKCE) |
| DICOM parsing | pydicom (headers only at ingestion; pixel data is never read) |

## Django apps

| App | Responsibility |
|---|---|
| `apps/core` | Studies and series mirrored from Orthanc (`Study`, `Series`), the Orthanc gateway (`services/orthanc.py`), the ingestion service shared by web upload and STOW-RS, DICOM header parsing, health checks, announcements, sign-in back ends, the `check_orthanc_sync` command |
| `apps/albums` | The business layer: `Project`, `Album`, memberships, tokens, upload jobs, favorites, keywords; the single authorization module (`services/access.py`); every HTML view (projects, albums, upload, copy, removal, export, download, freeze, duplication, tags, search, tokens) |
| `apps/dicomweb` | QIDO-RS, WADO-RS and STOW-RS under `/api/dicomweb/`, the album-token authentication decorator, the nginx configuration for direct frame delivery |
| `apps/api` | REST API v1 under `/api/v1/`, authenticated by personal tokens or OpenID Connect access tokens |
| `apps/external_viewer` | Launch protocol of the external viewer: discovery document, single-use launch code, signed JWT, album-scoped DICOMweb routes `/dicomweb/<album_id>/` |
| `theme` | Tailwind theme and base templates |

Authorization is decided in **one module**, `apps/albums/services/access.py`, used alike by the HTML views, the REST API and
DICOMweb: `get_album_for` and `get_project_for` for the object of the URL, `scoped_series` and `scoped_study` for every
identifier sent by the client, `series_scope` for what an album shows. An automated authorization matrix
(`apps/albums/tests/test_authorization_matrix.py`) exercises every endpoint against every role; a new endpoint must be added
to it. Every view requires a signed-in user unless it is explicitly declared public (Django `LoginRequiredMiddleware`).

## Data model

```mermaid
erDiagram
    PROJECT ||--o{ ALBUM : contains
    PROJECT ||--o{ PROJECT_MEMBERSHIP : has
    PROJECT }o--o{ USER : "stewards"
    ALBUM ||--o{ ALBUM : "parent of (sub-albums)"
    ALBUM }o--o{ SERIES : "references"
    ALBUM }o--o{ USER : "stewards"
    ALBUM ||--o{ ALBUM_MEMBERSHIP : has
    ALBUM }o--o{ KEYWORD : tagged
    ALBUM ||--o{ TOKEN : "DICOMweb tokens"
    ALBUM ||--o{ UPLOAD_JOB : "web uploads"
    STUDY ||--o{ SERIES : contains
    USER ||--o{ USER_TOKEN : "personal tokens"
    USER ||--o{ TOKEN : creates
    PROJECT_MEMBERSHIP }o--o| USER : "user or"
    PROJECT_MEMBERSHIP }o--o| GROUP : "group"
    ALBUM_MEMBERSHIP }o--o| USER : "user or"
    ALBUM_MEMBERSHIP }o--o| GROUP : "group"

    PROJECT {
        string name UK
        string description
        bool public
        string ethics_number
    }
    ALBUM {
        string album_id UK "8 characters, used in URLs"
        string name "unique among its siblings"
        string category "acquisition, human, algorithm, folder, snapshot"
        string curation_state "bronze, silver, gold or empty"
        string path "materialized path of the ancestors"
        bool public
        datetime frozen_at "set for snapshots only"
        string license
        string reference
        string contact_email
    }
    ALBUM_MEMBERSHIP {
        bool can_upload
        bool can_download
        bool can_access_metadata
        bool can_export
        bool can_remove
        bool can_manage_settings
        bool can_manage_members
        bool can_create_token
        bool can_create_subalbum
        bool can_copy_data
    }
    STUDY {
        string uid UK "StudyInstanceUID"
        string orthanc_id UK
        string patient_id
        string patient_name
        date date
        time time
        string accession_number
        string description
    }
    SERIES {
        string uid UK "SeriesInstanceUID"
        string orthanc_id UK
        string modality
        string description
        int instance_count "cached from Orthanc"
        bigint size_bytes "cached from Orthanc"
    }
    TOKEN {
        string hash_token UK "SHA-256 digest"
        bool can_read
        bool can_read_metadata
        bool can_write
        bool reads_parent_albums
        string status "ACTIVE or REVOKED"
        datetime expiration_date
        datetime last_used
    }
    USER_TOKEN {
        string hash_token UK "SHA-256 digest"
        string name
        datetime expiration_date
    }
```

Key points:

- **Albums reference series** through a many-to-many relation: a series is stored once in Orthanc, whatever the number of
  albums that show it. Removing series from an album removes the link only; a series no album holds any more is removed
  from Isengard's database, never from Orthanc.
- **Hierarchy as a materialized path.** The parent is fixed at creation, so each album stores the ids of its ancestors
  (`path`, ten digits per level, up to 23 levels). Ancestors are read without any query, descendants with one indexed prefix
  query. What an album shows is defined once, in `access.series_scope()`: its own series plus those of the ancestors the
  user sees.
- **Memberships** target either a user or a group (a database constraint enforces exactly one). Stewards are separate
  many-to-many relations on `Project` and `Album`, and hold every permission. *Download* implies *Metadata access*.
- **Tokens** share an abstract base: only the SHA-256 digest is stored; the stored status is `ACTIVE` or `REVOKED`, and
  *expired* is computed from `expiration_date`, never stored. An album token may be narrowed to one study (`study`) and,
  on a sub-album, may read its parent albums (`reads_parent_albums`). Album tokens record their creator and, when created
  through the REST API, the OpenID Connect application or personal token that created them.
- **Studies and series** keep only the attributes needed to list, filter and search (with trigram indexes on PostgreSQL for
  substring searches). Every other attribute is read from Orthanc on demand. `orthanc_id` is the key of every Orthanc call.
- `UploadJob` tracks a batched web upload (counts, first errors, series added) so that it can be resumed, kept or cancelled.
- `Announcement` holds the banners written by administrators (English, French, German).

## Orthanc gateway

Every call to Orthanc goes through the asynchronous functions of `apps/core/services/orthanc.py`: one `httpx.AsyncClient`
per worker, closed at ASGI lifespan shutdown, with the URL, credentials, TLS verification and per-call timeouts read from
`settings.ORTHANC` only. Failures are raised as three typed errors, answered consistently by the pages and the APIs:

| Error | Raised when | Answered |
|---|---|---|
| `OrthancUnavailable` | Orthanc is unreachable, times out, answers 502/503/504, or its storage or database fails | **503** with `Retry-After` |
| `OrthancNotFound` | Orthanc does not know the resource | **404** |
| `OrthancRejected` | Any other Orthanc error (a malformed instance, a server error…) | **502** |

Calls made for one request are bounded to 8 at a time. The tags of many studies are read with one `POST /tools/find` on the
list of their `StudyInstanceUID`s (100 per call) rather than one call per study; a study the find leaves out (no longer in
Orthanc, or a find cut short by Orthanc's `LimitFindResults` option) is then read alone.

## Ingestion

Web upload (`/albums/<id>/upload-dicom/`) and STOW-RS (`POST /api/dicomweb/studies[/<study>]`) share one ingestion service:

1. Every rule is decided **before** sending: the album accepts writes (not a folder or a snapshot, the actor may upload); an
   instance sent to a study-level endpoint belongs to that study; a series already held by another album is linked only if
   the actor may copy data from an album holding it; identifiers do not collide with a different study; no new instance is
   added to a series held by a snapshot.
2. The DICOM header is parsed without pixel data; the file is streamed to Orthanc (`POST /instances`) in chunks.
3. `Study` and `Series` rows are created or reused and linked to the album in one database transaction. Parallel instances of
   a new series join the same row instead of failing.
4. If a rule refuses an instance that the same request has just stored, Isengard deletes **that** instance from Orthanc (only
   when Orthanc reported it as newly stored, never an instance it already held). This is the only deletion Isengard ever
   performs in Orthanc.

Up to four instances per request are in flight (`INGEST_CONCURRENCY`). The STOW-RS response lists each instance as stored or
failed with a reason (HTTP 200 all stored, 202 partial, 409 none). An Orthanc failure, including a full storage, interrupts
the request with **503**, so that clients retry instead of concluding their data are invalid. Synchronization is one-way, at
ingestion time; Orthanc sends nothing back to Isengard.

## Request flow of a DICOMweb call

```mermaid
sequenceDiagram
    autonumber
    participant C as DICOMweb client
    participant N as nginx (in the container)
    participant D as Django (Uvicorn worker)
    participant P as PostgreSQL
    participant O as Orthanc

    C->>N: GET /api/dicomweb/studies/{study}/series/{series}/metadata<br/>Authorization: Bearer <album token>
    N->>D: proxy
    D->>P: token by SHA-256(value), with its album and creator
    Note over D: active and not expired?<br/>can_read or can_read_metadata?<br/>creator still holds Download / Metadata access?
    D->>P: series in the token's scope?<br/>(album, parents if read, study if narrowed)
    alt not in scope
        D-->>C: 404 (DICOM JSON)
    else in scope
        D->>O: instance tags (8 calls at a time)
        O-->>D: tags
        D-->>N: application/dicom+json
        N-->>C: gzip-compressed if accepted
    end
```

- Authentication failures answer **401** (missing, unknown, expired or revoked token, or a creator who lost access); a token
  without the required access answers **403**; anything outside the album answers **404**.
- Instances are streamed to the client in 1 MB chunks, so a worker's memory does not depend on the size of an object.
- **QIDO-RS study searches** are filtered, sorted and paged by the database whenever the filters are attributes Isengard
  keeps (`apps/dicomweb/scope_studies.py`): a page costs two queries whatever the size of the album, then one Orthanc call
  for the studies of the page.
- **Frames through nginx** (`ORTHANC_NGINX_FRAMES`): nginx first asks Django whether the token may read the series
  (`auth_request`), caches a positive answer for 5 minutes for that token and series, then fetches the frames directly from
  Orthanc's DICOMweb plugin, by UID, once Django has checked that Orthanc holds a single series with that UID. Django only
  sees the first frame of a series, then one every 5 minutes. A revoked token keeps reaching the frames of an already
  authorized series for at most 5 minutes; every other request is refused immediately.

## External viewer launch

Isengard does not embed a viewer. It launches an external web viewer through a protocol modelled on SMART App Launch, with
no credential in any URL:

1. The user opens an album, a study, or the studies of a patient in the viewer. Isengard checks they see the album, mints a
   JWT (HS256, 1 hour) scoped to the album or to those studies, with `dicomweb.read`, plus `dicomweb.write` when launched on
   an album where the user may upload, and stores it for 60 seconds behind a single-use `launchToken`.
2. The browser is redirected to the viewer with `iss=<Isengard URL>` and the `launchToken`.
3. The viewer reads `/.well-known/dicomweb-launch`, then exchanges the `launchToken` once at `/api/viewer-config` for its
   DICOMweb roots (`/dicomweb/<album_id>/qido` and `/wado`) and the JWT.
4. Every DICOMweb request checks the JWT, and that the user is still active and still sees the album; a push (STOW-RS) also
   checks *Upload* again.

Only the viewer's origin is allowed by CORS. Launch codes are kept in a database cache shared by every worker and container.

## Caching and background work

- **Caches**: a per-worker in-memory cache for local values; two PostgreSQL-backed caches shared by every worker and
  container (external viewer launch codes, project statistics and activity). No Redis.
- **Thumbnails**: rendered once by Orthanc at 256 px, kept on the container's disk, served by nginx through signed URLs bound
  to the browser session (`THUMBNAILS_VIA_NGINX`). Series without pixels to render (SR, SEG, KO, PR, RT objects, ECG, PDF…)
  show a static image of their own, without any call to Orthanc.
- **Counters**: the instance count and size of each series are cached in the database and reconciled with Orthanc by
  `manage.py check_orthanc_sync --reconcile`. The same command lists, without patient data, the studies and series known to
  Isengard that Orthanc no longer holds (deleted directly in Orthanc, for instance).
- Isengard has **no task queue**: all work happens in requests (asynchronous I/O), apart from short background tasks such as
  rendering the thumbnails of newly ingested series.
- Lists are sorted and paginated by the database.

## Health checks and observability

| Endpoint | Checks | Use |
|---|---|---|
| `/health/live/` | Nothing external (the worker answers) | Liveness, readiness and startup probes |
| `/health/` | Database and Orthanc | Monitoring and alerts; HTTP 500 if any check fails |

Both are public, reveal no URL, credential or version, and render as HTML, JSON (`?format=json`), OpenMetrics
(`?format=openmetrics`) or RSS/Atom. `/health/` is deliberately not the readiness probe: an Orthanc outage would otherwise
take every container out of service, including the pages that explain the outage.

The application and nginx access logs (with request durations) go to the container's output; when `/var/log/isengard` is
mounted, also to three rotating files of 20 MB there, for a log shipper next to the container. Token values are redacted, and the logs contain no patient data. User actions (uploads, removals, exports, freezes,
membership changes, viewer launches, REST calls made by applications on behalf of a user) are logged with the user's
identity.
