# Isengard

!!! abstract "In short"
    Isengard is a web application that **organizes, shares and protects** medical imaging (DICOM) collections for research.
    It sits in front of an [Orthanc](https://www.orthanc-server.com/) DICOM server and arranges its studies and series into
    **projects** and **albums**. The stewards of a project decide, album by album, who may see the data and what they may do
    with it. People browse their albums in a web browser; programs (notebooks, pipelines, viewers) reach the same images
    through standard DICOMweb and a REST API, with credentials that never allow more than the person who created them.

    Images are stored once, whatever the number of albums that show them, and **removing images from an album never deletes
    them** from Orthanc.

This documentation is technical: it describes the model, the APIs, the internals and the deployment of Isengard. The
[README](https://github.com/paradim-platform/isengard#readme) presents it from its users' point of view.

## Main concepts

Project
:   A research project, usually approved by a research ethics board. It has a description, an optional ethics approval
    number, one or more **stewards** and members. It contains albums.

Album
:   A named set of **references** to DICOM series. A series can belong to any number of albums while its files are stored
    once in Orthanc. An album has a category, a description, keywords, a licence or data-use agreement, a reference (a DOI,
    for instance), a contact address and a curation level.

Sub-album
:   An album created under another one. A sub-album **shows its own series plus those of its parent albums**, but only
    receives new data itself. Typical use: CT images in the parent, the segmentations produced by an algorithm in a sub-album.

Category
:   The provenance of an album's content: *Acquisition*, *Human* (annotations), *Algorithm*, *Folder* (only groups
    sub-albums, never holds series) or *Snapshot* (frozen copy).

Snapshot (frozen album)
:   An immutable copy of what an album showed at a given moment. Nobody, administrators included, can add or remove series
    afterwards: a cohort to cite in a publication, or fixed data to evaluate a model on.

Roles, permissions and tokens
:   Platform administrators, project stewards, album stewards, and members (users or groups) holding any combination of ten
    permissions on an album. Programs use **album tokens** (DICOMweb) and **personal tokens** (REST API). See
    [Concepts and access model](concepts.md).

Studies and series
:   Isengard keeps only a few attributes of each study and series (identifiers, dates, descriptions, modality, patient ID
    and name) to list, search and page them. Everything else is read from Orthanc on demand.

## Where Isengard sits

```mermaid
flowchart LR
    U([Users / browsers]) -->|HTTPS, sign-in| I
    C([Scripts, notebooks, 3D Slicer]) -->|DICOMweb + album token| I
    S([pysengard, scripts]) -->|REST API + personal token| I
    V[External DICOM viewer] -->|DICOMweb + short-lived JWT| I
    A[Other applications] -->|OpenID Connect sign-in,<br/>REST API as the user| I
    I[Isengard<br/>albums, access, DICOMweb, REST, OIDC] -->|Orthanc REST API,<br/>private network| O[(Orthanc<br/>DICOM server)]
    I --> DB[(PostgreSQL)]
```

- **Orthanc is the source of truth** for DICOM objects. Isengard stores references and access rules, never image files.
- People and programs reach DICOM data **only through Isengard**, which checks every access. Orthanc's port should never be
  exposed.
- Isengard is also an **OpenID Connect provider**: other applications sign their users in through it and call its REST API on
  their behalf, within the scopes they requested.

## Technology at a glance

| Layer | Choice |
|---|---|
| Application | Python, Django 5.2, asynchronous views (ASGI: Gunicorn with Uvicorn workers) |
| Web interface | Server-rendered pages with HTMX and Tailwind CSS; English, French and German; dark and light themes |
| Database | PostgreSQL (SQLite in development) |
| DICOM server | Orthanc with its DICOMweb plugin, reached over HTTP by a single gateway module |
| APIs | DICOMweb (QIDO-RS, WADO-RS, STOW-RS), REST API with an OpenAPI description, OpenID Connect provider |
| Sign-in | Local accounts, Microsoft Entra ID, an institution's OpenID Connect provider or LDAP directory |
| Delivery | One Docker image (nginx and the application), `ghcr.io/paradim-platform/isengard` |

## Where to go next

| You are… | Read |
|---|---|
| A data steward deciding who accesses what | [Concepts and access model](concepts.md) |
| A data scientist reading or sending images from code | [DICOMweb API](dicomweb-api.md) |
| A developer automating albums, members and tokens | [REST API and pysengard](rest-api.md) |
| An operator installing Isengard | [Deployment and configuration](deployment.md) and [Architecture and internals](architecture.md) |
| A contributor | [Development](development.md) |

## Citation

If you use Isengard in your work, please cite:

> Lemaréchal, Y., Couture, G., Pelletier, F. et al. PARADIM: A Platform to Support Research at the Interface of Data Science
> and Medical Imaging. *J Digit Imaging. Inform. med.* 39, 1783–1795 (2026). <https://doi.org/10.1007/s10278-025-01554-y>
