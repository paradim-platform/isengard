# Concepts and access model

!!! abstract "In short"
    Nobody sees an album unless they were given access to it. Each project has **stewards** who decide, album by album, who
    is a member and what each member may do: download the images, upload new ones, export a list, invite colleagues…
    Rights can be given to a person or to a whole **group**. Programs get their own **tokens**, which open a single album,
    expire, can be revoked at any time, and never allow more than the person who created them.

    Removing images from an album only removes the reference: **Isengard never deletes the images themselves**.

## Projects, albums and the hierarchy

```mermaid
flowchart TD
    P[Project<br/>stewards, members, ethics number] --> A1[Album: Acquisition<br/>CT images]
    A1 --> A2[Sub-album: Algorithm<br/>segmentations]
    A2 --> A3[Sub-album: Human<br/>review reports]
    A1 --> F[Folder<br/>reader worklists]
    F --> W1[Sub-album: worklist of reader A]
    F --> W2[Sub-album: worklist of reader B]
    P --> S[Snapshot<br/>frozen copy, read-only]
```

- A **project** contains albums. Any signed-in user can create a project and choose its stewards.
- An **album** holds references to DICOM series. The same series can be in many albums and projects; Orthanc stores it once.
- A **sub-album** extends its parent:
    - **reads** (web pages, viewer, REST API, DICOMweb) return the sub-album's own series **plus those of its ancestors**;
    - **writes** (upload, removal, copy destination) only affect the sub-album itself;
    - only the ancestors that the user can see lend their series;
    - siblings never see each other's series.
- The parent of an album is chosen at creation and never changes. An album has at most 23 levels of ancestors.
- A sub-album can be public only if its parent is public.
- Root albums have unique names within their project; a sub-album's name is unique among its siblings.

```text
Acquisition (CT)          shows: CT
├── Algorithm (SEG)       shows: CT + SEG
│   └── Review (SR)       shows: CT + SEG + SR
└── Manual (SEG)          shows: CT + its own SEG, never the Algorithm's
```

### Album categories

| Category | Meaning | Holds series? |
|---|---|---|
| Acquisition | Images received from modalities or clinical archives | Yes |
| Human | Annotations and other objects produced by people | Yes |
| Algorithm | Objects produced by software | Yes |
| Folder | Groups sub-albums only (one worklist per reader, for instance); chosen at creation, never changes | **No**: nobody can add or remove series |
| Snapshot | The result of freezing an album; only the freeze gives this category | Fixed forever |

### Album details

Besides its name and category, an album has a description, keywords, a licence or data-use agreement, a reference (a DOI,
an article or a protocol), a contact address and a **curation level**: *Bronze* (data as received), *Silver* (cleaned and
checked), *Gold* (curated and validated, ready to use) or not set.

## Roles

| Role | What it allows |
|---|---|
| Platform administrator | Everything, except adding or removing series in a folder or a snapshot |
| Project steward | Administers the project (details, stewards, members) and **every album in it**, sub-albums included; creates root albums; duplicates albums |
| Album steward | Administers one album: details, members and their permissions, tokens; can freeze it and delete it. A steward of a parent album has **no** right on its sub-albums |
| Member (user or group) | Sees the album: browses studies and series, inspects DICOM tags, opens the viewer, plus the permissions below |
| Any signed-in user | Sees the albums declared **public**, like a member without permissions. Public never means anonymous: a sign-in is always required |

Album stewards and project stewards are the **administrators** of the album: they hold every permission below without
needing a membership.

## Permissions

A member holds any combination of ten permissions, granted per album to a user or a group.

| Permission | API field | What it allows |
|---|---|---|
| Upload | `can_upload` | Add DICOM files by web upload, by STOW-RS (with a token), or as the destination of a copy |
| Download | `can_download` | Download the original DICOM files of series as a ZIP archive; create **read** DICOMweb tokens. Implies *Metadata access* |
| Metadata access | `can_access_metadata` | Read the DICOM metadata of the studies without pixel data; create **metadata-only** DICOMweb tokens |
| Export CSV / Excel | `can_export` | Export the list of series (patient ID and name, UIDs, dates, descriptions, modality) without access to files |
| Remove series | `can_remove` | Remove series from the album. The files stay in Orthanc and in the other albums that hold them |
| Manage settings | `can_manage_settings` | Change the album's details (name, description, keywords, category, licence, reference, contact, curation level) |
| Manage members | `can_manage_members` | Add, change and remove members. A member who is not an administrator can only grant permissions they hold themselves |
| Create API token | `can_create_token` | List, create and revoke the DICOMweb tokens of the album |
| Create sub-album | `can_create_subalbum` | Create sub-albums of the album |
| Copy data to another album | `can_copy_data` | Copy series into another album **of the same project** where the user can upload. Data never leaves its project by copy |

Rules that apply on top of the table:

- **Inherited series follow the rules of the album that holds them.** Downloading, exporting or copying a series that a
  sub-album inherits also requires the corresponding permission on the parent album that holds it. Series you may not
  download or copy are left out of the archive or the copy, and you are told how many.
- **Upload and removal are refused to everyone on folders and snapshots**, administrators included.
- Deleting, freezing and duplicating an album stay with its administrators.
- A **group** grant and a **personal** grant are independent: removing a group does not remove the personal access of one of
  its members, and vice versa.

### Membership inclusion rule

```text
sub-album member ⊆ parent album member ⊆ project member
```

- To be added to a root album, a person must be a member of the project.
- To be added to a sub-album, they must be a member of the parent album. A **project steward** can add any project member to a
  sub-album: the person then becomes a member of every parent album, **without any permission**, the minimum needed to see
  the inherited series.
- Removing someone from an album also removes them from all its sub-albums. Removing someone from a project removes them
  from every album of the project.

!!! note "What seeing an album gives"
    Seeing an album is enough to browse its studies and to open the viewer on it. *Download* governs the export of the
    original files (ZIP) and the creation of read tokens for programs.

## Tokens and credentials

Programs never use a browser session. Isengard issues four kinds of credentials:

| Credential | Used by | Scope | Lifetime | Stored as |
|---|---|---|---|---|
| **Album token** | DICOMweb clients: scripts, notebooks, 3D Slicer, compute jobs | One album, or one study of it; read, metadata-read and/or write | 1 month by default, at most 1 year; revocable | SHA-256 digest |
| **Personal token** | Your scripts on the REST API, `pysengard` | Every REST operation you may perform | 1 month by default, at most 1 year; revocable | SHA-256 digest |
| **Application access token** | Applications you signed in to through Isengard (OpenID Connect) | The REST API as you, limited to the scopes the application requested | 8 hours | SHA-256 digest |
| **Viewer token** | The external DICOM viewer | One album, or the studies it opens; read, plus write when launched on an album where you may upload | 1 hour | Not stored (signed JWT) |

### Album tokens (DICOMweb)

Created on the **DICOMweb tokens** page of an album (requires *Create API token*) or through the REST API.

| Access | Allows | The creator must hold |
|---|---|---|
| Read access | Every DICOMweb read: QIDO-RS, WADO-RS (whole studies, metadata, frames, rendered images) | *Download* on the album |
| Metadata read access | QIDO-RS and the three WADO-RS `…/metadata` resources only, never pixel data | *Metadata access* (or *Download*) on the album |
| Write access | STOW-RS into the album | *Upload* on the album |

- **Scope of a sub-album's read token**: *This album only* (the sub-album's own studies) or *This album and its parent albums*
  (also the studies it shows from its parents; the creator then needs the same permission on those parents). A token
  limited to the sub-album never reads the parents' series and requires nothing on them. Write tokens always store into the
  sub-album itself.
- The token value is **shown once**, at creation; only its SHA-256 digest is stored.
- A token **never grants more than its creator currently holds**. Rights are checked again at every request: if the creator
  loses access (removed from the album, the project or a group, or deactivated), the token stops working immediately.
- Each token has a state (*Active*, *Expired*, *Revoked*), a creator and a last use; a token created through the REST API also
  records the application or personal token that created it. Tokens expiring within 7 days are flagged.
- A token can revoke itself (`DELETE /api/v1/album-tokens/self/`), which an application does once it no longer needs it.
- Write tokens are refused on snapshots and folders.
- The **DICOMweb tokens** button of the header lists every token you created, on every album, and lets you revoke them.

### Personal tokens (REST API)

Created from **Personal API tokens** in the header. They authenticate scripts on the REST API (`/api/v1/`) with your own
rights; [pysengard](https://github.com/paradim-platform/pysengard) uses them.

### Signing in to other applications (OpenID Connect)

Isengard is an **OpenID Connect provider** (authorization code flow with PKCE, under `/o/`). An application registered in
Isengard redirects its users to Isengard to sign in, then receives an access token valid 8 hours and limited to the scopes
it requested:

| Scope | Allows |
|---|---|
| `albums:read` | See the projects, albums and studies you see (required for every call) |
| `albums:write` | Create, change and duplicate albums and sub-albums, copy series between your albums |
| `album-tokens:write` | List, create and revoke the DICOMweb tokens of your albums |
| `album-members:write` | Add, change and remove the members of your albums |

No credential can impersonate another person: an application only acts as the users who signed in to it, for as long as
their token lasts, and every call is logged with both the user and the application.

## Snapshots (frozen albums)

An album administrator can **freeze** an album. Isengard creates a new album in the same project, without parent, of
category *Snapshot*, that references exactly the series the album showed at that instant (its own series, plus the inherited
ones from parent albums on which the creator may copy data; never those of its sub-albums).

- From then on, nobody can add or remove series, administrators included, by any path (upload, copy, removal, STOW-RS).
- New instances are refused for any series a snapshot holds, whatever album they are sent to: frozen series never change.
- The creator becomes the snapshot's steward. Only they, the project stewards, the platform administrators and the people
  chosen when freezing see it. People added at freeze time get no permission until the steward grants some.
- The album's details (description, keywords, licence, reference, contact, curation level) are copied, which makes a
  snapshot a citable cohort.
- Sub-albums of a snapshot are live albums that show the snapshot's series next to their own.

## Duplicated albums

Project stewards and platform administrators can **duplicate** an album into a new album of the same project:

| Mode | Creates |
|---|---|
| With its parent albums (default for a sub-album) | The same tree: a copy of each parent album, then the copy of the sub-album under them |
| Everything in one album | One root album holding the sub-album's series and those it inherits |
| Only the data of this sub-album (the only mode for a root album) | One root album holding the album's own series |

Copied: the series (as references), description, keywords, licence, reference, contact, curation level and category.
**Never copied**: members, stewards, tokens, public visibility, sub-albums and the frozen state. The copy is private and its
creator becomes its steward.

## Data safety and audit

- **No deletion of images.** Removing series from an album, deleting an album or a project only removes references in
  Isengard. Nothing in the web interface or the APIs deletes a stored DICOM object. The only exception: an instance that an
  upload has just stored and that must be rolled back because the upload was refused.
- **404 before 403.** An album you cannot see answers *Not found*, so its existence is not revealed.
- **Every identifier is scoped.** A study or series UID sent by a client is only looked up inside the album of the request;
  an identifier from elsewhere answers *Not found*, whatever your other rights.
- **Audit.** User actions (uploads, removals, exports, freezes, membership and permission changes, viewer launches, REST calls
  made by applications on behalf of a user…) are written to the application logs with the user's identity. Token values are
  redacted, and the logs contain no patient data. Tokens record their creator, their originating application and their last
  use.
