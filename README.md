# Isengard 🛡️

[![Documentation](https://img.shields.io/badge/docs-paradim--platform.github.io%2Fisengard-526CFE?logo=materialformkdocs&logoColor=white)](https://paradim-platform.github.io/isengard/)
[![Docker image](https://github.com/paradim-platform/isengard/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/paradim-platform/isengard/actions/workflows/docker-publish.yml)
[![Release](https://img.shields.io/github/v/tag/paradim-platform/isengard?sort=semver&label=release)](https://github.com/paradim-platform/isengard/tags)
[![Image](https://img.shields.io/badge/image-ghcr.io%2Fparadim--platform%2Fisengard-2496ED?logo=docker&logoColor=white)](https://github.com/paradim-platform/isengard/pkgs/container/isengard)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fparadim-platform%2Fisengard%2Fmain%2Fpyproject.toml&logo=python&logoColor=white)](pyproject.toml)
[![Django 5.2](https://img.shields.io/badge/Django-5.2-092E20?logo=django&logoColor=white)](https://www.djangoproject.com/)
[![DICOM: Orthanc](https://img.shields.io/badge/DICOM-Orthanc-0072CE)](https://www.orthanc-server.com/)
[![DOI](https://img.shields.io/badge/DOI-10.1007%2Fs10278--025--01554--y-blue)](https://doi.org/10.1007/s10278-025-01554-y)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

**Isengard organizes, shares and protects medical imaging (DICOM) collections for research.**
It arranges the studies and series of an [Orthanc](https://www.orthanc-server.com/) server into **projects** and
**albums**, decides who may view, download, export or change each of them, and opens those same albums to the tools of
the platform (viewer, algorithms, scripts) through standard APIs, never giving them more than the rights of the user who
authorized them.

> This README presents Isengard from its users' point of view, then explains how to
> [run the Docker image](#-docker-image) in production (local accounts, Microsoft SSO, OpenID Connect or LDAP).
> The technical documentation (access model, DICOMweb and REST APIs, architecture, deployment) is at
> **<https://paradim-platform.github.io/isengard/>**.

---

## 🎯 Why Isengard?

Orthanc is an excellent DICOM server: it stores the images, indexes them and serves them. But it cannot answer the
questions of a research team:

- *Which series belong to which clinical study, which cohort, which version of a dataset?*
- *Who, in the lab or at a partner site, may view them? download them? export their metadata?*
- *How do I give an algorithm access to one cohort, and to that cohort only, then take that access back?*
- *How do I freeze the dataset behind a publication while data collection goes on?*

Isengard is that organization and access-control layer, on top of Orthanc:

| Need | What Isengard brings |
|---|---|
| Organize the data | **Projects** (a study, a protocol, an ethics approval) holding **albums** and sub-albums, instead of a flat list of patients. |
| Share without duplicating | One series can belong to several albums without being copied: the files are stored once, in Orthanc. |
| Fine-grained access control | Per-album permissions (view, upload, download, export, remove, manage…) granted to people or to groups. |
| Reproducibility | **Freezing** an album creates a snapshot whose content no one can change any more. |
| Plug tools in | A standard **DICOMweb** API (QIDO-RS, WADO-RS, STOW-RS) and a documented **REST API**, limited to one album and to the rights of their creator. |
| Stay consistent | **Orthanc remains the source of truth** for the DICOM files: Isengard never deletes anything in it, and removing a series from an album only unlinks it. |

---

## 🧭 Concepts

```
Project  (e.g. "Stroke cohort 2026", ethics number, stewards)
 ├── Album "Stroke cohort 2026 - source"   ← created with the project
 ├── Album "Follow-up CT scans"
 │    ├── Sub-album "Included patients"    ← also sees its parent's series
 │    └── Sub-album "Segmentations"
 ├── Folder "2026 analyses"                ← groups sub-albums, holds no series itself
 │    └── Sub-album "Model v2"
 └── Snapshot "MICCAI paper"               ← frozen album: its content never changes
```

- **Project** — the unit of work: a research protocol, with its ethics number, its stewards and its members. Any
  signed-in user can create a project; an album "*<project>* - source" is created with it.
- **Album** — a logical collection of DICOM series. It carries a description, keywords, a category (*Acquisition*,
  *Human*, *Algorithm*, *Snapshot*, *Folder*), a licence, a reference, a contact and a **curation level** (bronze: data as
  received, silver: cleaned and checked, gold: curated and validated, ready to use).
- **Sub-album** — an album placed under another one, in the same project. It **inherits** its parents' series for
  reading (it shows its own series and those of its parents), but writes only ever touch its own series. Handy to isolate
  a subset, or to add results (segmentations, reports) next to the original images.
- **Folder** — an album that never holds series itself, only sub-albums.
- **Snapshot (freeze)** — freezing an album creates a new album, a copy of what it showed at that instant, to which no one
  can add series nor remove them.
- **Study / series** — Isengard's mirror of Orthanc's DICOM hierarchy. The files themselves stay in Orthanc.

---

## 👥 What each user can do

### Researcher, research associate

- **Upload data** to an album: DICOM files, ZIP archives or whole directories, by drag and drop or with the *Upload*
  button.
- **Browse** the studies of an album, filter them by patient, date, description or modality, or switch to the **patient
  view** (one row per patient, with their studies and modalities). Every series has its thumbnail.
- **Search for a study** across every album one can see (*Search studies*).
- **View** a study, or every study of a patient, in the external viewer, with one click on the eye icon.
- **Download** the original DICOM files as a ZIP, or **export** the series metadata as CSV or Excel (patient ID and name,
  UIDs, dates, descriptions, modality).
- **Copy** series to another album of the same project, **remove** series from an album, star an album as a
  **favorite**.

### Project or album steward

- **Manage the members** of an album, people or groups, and grant them exactly the permissions they need:

  | Permission | Allows |
  |---|---|
  | *(view)* | Browse the album and its thumbnails, open the viewer. |
  | Upload | Add DICOM files to the album. |
  | Download | Get the original DICOM files (ZIP). Includes metadata access. |
  | Metadata access | Read the DICOM metadata, without the pixel data. |
  | Export CSV / Excel | Export the metadata as CSV / Excel. |
  | Remove series / study | Unlink series from the album (never a deletion in Orthanc). |
  | Manage settings | Edit the description, keywords, licence, curation level… |
  | Manage members | Add, change and remove members. |
  | Create API token | Give a tool DICOMweb access to the album. |
  | Copy data to another album | Copy series to another album of the same project. |
  | Create sub-album | Create a sub-album under this one. |

- **Create sub-albums and folders**, **freeze** an album for a publication, **duplicate** an album (alone, with its
  parent albums, or everything merged into a single album). A copy never takes the rights along: it is private.
- Follow the project **statistics** (patients, studies, series, modalities).

A few simple rules frame it all: a sub-album only opens to members of its parent album; an album one cannot see answers
"not found" rather than "forbidden", so as not to reveal that it exists; a copy never takes data out of its project. A
*public* album is visible to every signed-in user of the institution, never to the Internet.

### Integrator, tool developer

- **Album DICOMweb tokens**: a DICOMweb tool (3D Slicer, a script, an AI pipeline…) gets a token limited to one album,
  or even to one study, for reading, for reading metadata only and/or for writing, with an expiration date. It can never
  do more than its creator: if they lose their rights, the token stops working. Endpoints: `/api/dicomweb/` (QIDO-RS,
  WADO-RS, STOW-RS), reference at `/api/dicomweb/docs/`.
- **REST API** (`/api/v1/`, OpenAPI reference at `/api/v1/docs/`) with a **personal API token**: albums, sub-albums,
  members, album tokens, copies, duplications, study search. It acts with the user's rights, no more, no less.
- **Python client**: [pysengard](https://github.com/paradim-platform/pysengard) is the Python client of the REST API
  (`pip install pysengard`), to manage albums, members and tokens from code.
- **Isengard as an OpenID Connect provider** (`/o/`): an application of the platform (for instance PARADIM's
  *job-manager*, which uploads the results of its jobs into the album they were launched from) signs its users in with
  Isengard and calls the REST API on their behalf, within its *scopes*.
- **External viewer**: Isengard opens an album in a DICOM viewer served from its own origin, without
  putting any secret in a URL, with a short-lived token limited to the studies it opens.

### Operator

- **Sign-in** with local accounts, Microsoft SSO, the institution's OpenID Connect provider or its LDAP directory.
- **Docker image** `ghcr.io/paradim-platform/isengard` (also `docker.io/paradim/isengard`), non-root (see [Docker image](#-docker-image)).
- **Orthanc is never exposed**: data comes in through Isengard (web upload, STOW-RS), which checks every access and logs
  every upload (UIDs, album, author, no patient data).
- **Health check** (`/health/`) of the database and of Orthanc, for the orchestrator or the monitoring.
- Interface in **English, French and German**, **dark or light** theme.

---

## 🚀 Try it with Docker

[`docker-compose.yaml`](docker-compose.yaml) runs the latest published image with Orthanc, PostgreSQL and the OxideViewer
DICOM viewer on one machine, with local accounts:
```bash
curl -O https://raw.githubusercontent.com/paradim-platform/isengard/main/docker-compose.yaml   # or clone the repository
docker compose up -d
docker compose exec isengard python manage.py createsuperuser
```
Open <http://localhost:8080/>, sign in, create a project and an album, upload DICOM files from the album's page, then open
a study in the viewer with its eye icon. These
are local defaults for a trial, not a production setup: see
[Deployment and configuration](https://paradim-platform.github.io/isengard/deployment/).

## 🌐 Translations

The web interface is in English (the source language), French and German. The language comes from the picker in the header
(a cookie), else from the browser's `Accept-Language`. Strings are marked with `{% translate %}` / `{% blocktranslate %}` in templates
and `gettext` / `gettext_lazy` in Python; the catalogues live in `locale/<code>/LC_MESSAGES/` (the `.po` sources and the compiled
`.mo`, both committed).

After adding or changing a user-facing string (needs GNU gettext: `brew install gettext`, `apt install gettext`):
```bash
uv run python manage.py makemessages -a --no-wrap --ignore='.venv/*' --ignore='*/tests/*'
# translate the new empty or `fuzzy` entries of locale/fr and locale/de, then:
uv run python manage.py compilemessages --ignore='.venv/*'
```
To add a language, add it to `LANGUAGES` in `config/settings/base.py` and run `makemessages --no-wrap -l <code>`.

## 🐳 Docker image

Every release tag publishes the image `ghcr.io/paradim-platform/isengard:<tag>` (and `latest`), also on Docker Hub as
`docker.io/paradim/isengard:<tag>`, built once from `docker/Dockerfile` by `.github/workflows/docker-publish.yml`; a push to `main`
or a pull request builds and checks it without publishing it. To pull a release, or to build it from the sources:
```bash
docker pull ghcr.io/paradim-platform/isengard:<tag>
```
```bash
docker build -f docker/Dockerfile -t isengard .
```
The container serves HTTP on port 8080 and runs as a non-root user. It doesn't migrate at start: run
`python manage.py migrate --noinput` once per release, before the new containers start (the `migrate` service of
`docker-compose.yaml` does it). It reads its configuration from environment variables:

- `DJANGO_SETTINGS_MODULE`: the sign-in method. `config.settings.prod` (Microsoft SSO through `OAUTH_*`, or local accounts
  with `LOCAL_LOGIN=true`), `config.settings.prod_oidc` (the institution's OpenID Connect provider: `OAUTH_SERVER_URL`,
  `OAUTH_CLIENT_ID`, `OAUTH_CLIENT_SECRET`) or `config.settings.prod_ldap` (the institution's LDAP directory: `LDAP_SERVER_URI`,
  `LDAP_BIND_DN`, `LDAP_BIND_PASSWORD`, `LDAP_USER_SEARCH_BASE`, `LDAP_REQUIRE_GROUP`…).
- `DJANGO_SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `ISENGARD_PUBLIC_URL`.
- `DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USERNAME`, `DATABASE_PASSWORD` (PostgreSQL).
- `ORTHANC_URL`, `ORTHANC_USERNAME`, `ORTHANC_PASSWORD` (Orthanc with its DICOMweb plugin on).

The settings modules (`config/settings/`) document every variable. The cookies are `Secure`: browsers keep them on
`http://localhost`, elsewhere only over HTTPS, so put a TLS reverse proxy in front of port 8080 that sets
`X-Forwarded-Proto: https`. Never expose Orthanc's port: Isengard alone should reach it, and DICOM data should come in through
Isengard (web upload, STOW-RS).

With the OpenID Connect provider, register Isengard as a confidential client with the redirect URI
`https://<host>/accounts/oidc/sso/login/callback/`; the provider must put the user's `email`, `given_name` and `family_name`
in the ID token, and every user it lets in gets an account at their first sign-in. With the LDAP directory, Isengard talks to
it over TLS only (`ldaps://`, or `ldap://` with StartTLS) and makes an account at the first sign-in for the members of
`LDAP_REQUIRE_GROUP` (nested groups included).

## 🏗️ Project Structure

- `apps/`: Main Django application modules (`albums`, `core`, `api`, `dicomweb`, `external_viewer`).
- `config/`: Project settings and configuration.
- `theme/`: Tailwind CSS theme application.
- `docker/`: the Docker image (`Dockerfile`, nginx, supervisord, entrypoint).
- `docker-compose.yaml`: a trial of the published image with Orthanc and PostgreSQL (see [Try it with Docker](#-try-it-with-docker)).
- `documentation/`, `mkdocs.yml`: the technical documentation, published on GitHub Pages.

## 📚 Citation

If you use Isengard in your work, please cite:

> Lemaréchal, Y., Couture, G., Pelletier, F. et al. PARADIM: A Platform to Support Research at the Interface of Data Science
> and Medical Imaging. *J Digit Imaging. Inform. med.* 39, 1783–1795 (2025). https://doi.org/10.1007/s10278-025-01554-y

```bibtex
@article{lemarechal2025paradim,
  author  = {Lemaréchal, Y. and Couture, G. and Pelletier, F. et al.},
  title   = {{PARADIM}: A Platform to Support Research at the Interface of Data Science and Medical Imaging},
  journal = {Journal of Imaging Informatics in Medicine},
  volume  = {39},
  pages   = {1783--1795},
  year    = {2025},
  doi     = {10.1007/s10278-025-01554-y},
}
```

## 🤝 Contributing

Issues and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Never attach files that contain patient data.
Security vulnerabilities must not be reported in public issues: see [SECURITY.md](SECURITY.md).

## 📜 License

Copyright (C) 2026 The Isengard authors (see [AUTHORS](AUTHORS)).

Isengard is free software: you can redistribute it and/or modify it under the terms of the
[GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only), as published by the Free Software Foundation.
It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more details.

If you modify Isengard and let users interact with it over a network, section 13 of the license requires you to offer
those users the complete corresponding source code of your version, under the same license.

Isengard is a medical image management tool, not a medical device: it is not intended for diagnosis or treatment.

The third-party software Isengard includes or depends on remains under its own license: see
[THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt), also in the Docker image (`/usr/share/doc/isengard/`).
