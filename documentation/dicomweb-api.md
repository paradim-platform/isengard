# DICOMweb API

!!! abstract "In short"
    DICOMweb is the standard way for software to search, download and send medical images over the web. Isengard offers it
    for each album: a program (a Python notebook, 3D Slicer, a processing pipeline) presents an **album token** and sees
    **only that album's images**. Nothing else is reachable with that token, and it stops working as soon as it expires, is
    revoked, or its creator loses access to the album.

In the examples, `https://isengard.example.org` stands for the address of your Isengard.

## Base URL and authentication

| Item | Value |
|---|---|
| Base URL (all albums) | `https://isengard.example.org/api/dicomweb` |
| Authentication | `Authorization: Bearer <album token>` on every request |
| Album selection | Implicit: the token belongs to one album; there is no album identifier in the URL |
| Interactive reference | `/api/dicomweb/docs/` (OpenAPI: `/api/dicomweb/openapi.json`) |
| Capabilities | `GET /api/dicomweb/` (no authentication) |

Create a token on the album's **DICOMweb tokens** page, or through the [REST API](rest-api.md); the page also shows the base
URL. Token types and rules are described in the [access model](concepts.md#album-tokens-dicomweb).

!!! warning "Keep your token secret"
    Anyone who holds the token gets its access to the album until it expires or is revoked. Do not commit it to a repository
    or paste it into a notebook you share: read it from an environment variable.

### Scope of a token

- A token sees the series **its album shows its creator**: the album's own series and, for a sub-album whose token reads its
  parent albums, the series of the parents the creator can see. A token created for one study sees that study only.
- Every UID in a request is checked against that scope. A study, series or instance outside it answers **404**, even if it
  exists elsewhere in Orthanc.
- STOW-RS stores into the token's album only. A new instance of a series inherited from a parent album is refused: send it
  with a token of the parent album.

## Supported services

### QIDO-RS (search)

Requires *Read access* or *Metadata read access*. `Accept: application/dicom+json` (or `application/json`, `*/*`).

| Method | Path | Returns |
|---|---|---|
| GET | `/studies` | Studies of the album, most recent first |
| GET | `/series` | Series of every study of the album (each with its `StudyInstanceUID`) |
| GET | `/studies/{study}/series` | Series of one study, within the album |
| GET | `/studies/{study}/series/{series}/instances` | Instances of one series |

Query parameters:

- any DICOM attribute, by keyword (`PatientID=…`) or 8-digit hexadecimal tag (`00100020=…`);
- matching: exact value (case included), wildcards `*` and `?` (case ignored), date ranges `YYYYMMDD-YYYYMMDD` on `…Date`
  attributes (either bound may be left out);
- `limit` (default **100**) and `offset` for paging;
- `includefield` and `fuzzymatching` are accepted but **ignored**: results always carry the main attributes of the level
  queried, and no fuzzy matching is applied;
- any other parameter answers **400**.

`ModalitiesInStudy` and `NumberOfStudyRelatedSeries` are computed **within the album**, not over everything Orthanc holds.
`ModalitiesInStudy` matches a study when one of the album's series of that study has one of the modalities asked for,
separated by backslashes: `ModalitiesInStudy=CT`, `ModalitiesInStudy=CT\MR`, `ModalitiesInStudy=M*`. A search with no
result answers **204 No Content**.

!!! tip "Fast searches on large albums"
    Searches filtered on `StudyInstanceUID`, `StudyDate`, `StudyDescription`, `AccessionNumber`, `PatientID`, `PatientName`,
    `ModalitiesInStudy` or `NumberOfStudyRelatedSeries` (studies), or on `StudyInstanceUID`, `SeriesInstanceUID`,
    `SeriesDate`, `SeriesDescription` or `Modality` (series), are filtered, sorted and paged by Isengard's database: a page
    costs the same whatever the size of the album, and only the studies of the page are read from Orthanc. Any other filter
    (`StudyTime`, `ReferringPhysicianName`…) reads every study of the album from Orthanc, 100 studies per call.

### WADO-RS (retrieve)

| Resource | Path (under `/studies/{study}`) | Accept | Token access |
|---|---|---|---|
| Study, series, instance | `` (empty), `/series/{series}`, `/series/{series}/instances/{instance}` | `multipart/related; type="application/dicom"` | Read |
| Metadata | `/metadata`, `/series/{series}/metadata`, `/series/{series}/instances/{instance}/metadata` | `application/dicom+json` | Read or metadata read |
| Frames | `/series/{series}/instances/{instance}/frames/{1,2,…}` | `multipart/related; type="application/octet-stream"; transfer-syntax=*` | Read |
| Rendered | `/rendered`, `/series/{series}/rendered`, `/series/{series}/instances/{instance}/rendered` | `image/jpeg`, `image/png`… | Read |

- Instances are streamed in chunks as they are read from Orthanc.
- Study metadata only includes the series of the study that are in the token's scope.
- **Frames** are returned in the stored transfer syntax when the client accepts it (`transfer-syntax=*`, what viewers send),
  and decoded to Explicit VR Little Endian otherwise (slower: the whole instance is transcoded).
- Rendered resources accept the `window`, `viewport`, `quality` and `annotation` parameters.
- DICOM JSON responses are gzip-compressed when the client sends `Accept-Encoding: gzip`.

### STOW-RS (store)

Requires *Write access*; the token's creator must still hold *Upload* on the album.

| Method | Path | Content-Type |
|---|---|---|
| POST | `/studies` | `multipart/related; type="application/dicom"`, or `application/dicom` |
| POST | `/studies/{study}` | Same; every instance must belong to `{study}` |

| Status | Meaning |
|---|---|
| 200 | Every instance stored and linked to the album |
| 202 | Some instances stored, others failed: the response body lists each failure with its reason |
| 409 | No instance stored |
| 503 | Orthanc is unavailable or its storage is full: retry later (`Retry-After` header) |

Writes are refused on snapshots and folders.

## Errors

Errors have a DICOM JSON body with a `reason`.

| Status | When |
|---|---|
| 400 | Invalid `Accept` or `Content-Type`, unknown query parameter, invalid `limit` or `offset` |
| 401 | Missing, malformed, unknown, expired or revoked token; the token's creator no longer has the required access |
| 403 | Valid token without the required access (a metadata-only token on a pixel-data resource, a read-only token on STOW-RS…) |
| 404 | Study, series or instance not in the token's scope |
| 405 | Method not supported for this path |
| 502 | Orthanc rejected the request |
| 503 | Orthanc is unreachable or too slow (`Retry-After: 30`) |

## Differences from the standard

- **One root for all albums**: the album is selected by the token, not by the URL.
- **`application/dicom` STOW-RS**: a single DICOM file can be sent as the raw request body, without a multipart envelope.
  PS3.18 only defines `multipart/related` for STOW-RS.
- **`/series` at the root** searches series across all the studies of the album, for instance to find every segmentation of a
  collection in one request.
- Fuzzy matching is not implemented (the standard allows it).
- No DELETE: images cannot be deleted through DICOMweb.

## Examples

=== "curl"

    ```bash
    export ISENGARD_TOKEN='…'   # album token, read from your secret store
    BASE=https://isengard.example.org/api/dicomweb

    # Studies of the album (first 10)
    curl -s -H "Authorization: Bearer $ISENGARD_TOKEN" \
         -H "Accept: application/dicom+json" \
         "$BASE/studies?limit=10"

    # Every CT series of the album
    curl -s -H "Authorization: Bearer $ISENGARD_TOKEN" "$BASE/series?Modality=CT"

    # Send one DICOM file (token with write access)
    curl -s -X POST -H "Authorization: Bearer $ISENGARD_TOKEN" \
         -H "Content-Type: application/dicom" \
         --data-binary @instance.dcm "$BASE/studies"
    ```

=== "Python (dicomweb-client)"

    ```python
    import os

    from dicomweb_client.api import DICOMwebClient

    client = DICOMwebClient(
        url='https://isengard.example.org/api/dicomweb',
        headers={'Authorization': f'Bearer {os.environ["ISENGARD_TOKEN"]}'},
    )
    studies = client.search_for_studies(search_filters={'ModalitiesInStudy': 'CT'})
    for study in studies:
        print(study['0020000D']['Value'][0])
    ```

