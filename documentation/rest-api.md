# REST API and pysengard

!!! abstract "In short"
    Besides DICOMweb, Isengard has a REST API to do from code what its web pages do: list projects, albums, studies and
    series, create albums and sub-albums, change their details, manage their members, create and revoke album tokens, copy
    series and duplicate albums. It acts with the rights of the person (or the application) behind the token, never more.

## Base URL and authentication

| Item | Value |
|---|---|
| Base URL | `https://isengard.example.org/api/v1` |
| Reference | `/api/v1/docs/` (OpenAPI: `/api/v1/openapi.json`) |
| Authentication | `Authorization: Bearer <personal token>` (header menu **Personal API tokens**), or the access token of an application signed in through Isengard's [OpenID Connect provider](concepts.md#signing-in-to-other-applications-openid-connect) |
| Paging | `limit` and `offset`: 100 items per page by default, 1,000 at most |
| Rate limit | 30 requests per second per client address, bursts of 60 (HTTP 429 above) |

The API answers what the web pages would: an album you cannot see answers **404**, an action your permissions do not allow
answers **403**, a name already taken answers **409**, a request the rules refuse answers **422**.

## Routes

| Method | Path | Does |
|---|---|---|
| GET | `/me/` | The signed-in user |
| GET | `/projects/` | Projects you see |
| GET | `/projects/{project_id}/` | One project |
| POST | `/projects/{project_id}/albums/` | Create a root album |
| GET | `/albums/` | Albums you see, filtered by project, permission, keyword… |
| GET, PATCH | `/albums/{album_id}/` | Read or change an album's details |
| GET | `/albums/{album_id}/studies/` | Studies of an album, with the filters of its page |
| GET | `/albums/{album_id}/series/` | Series of an album |
| GET | `/albums/{album_id}/studies/{study_uid}/series/` | Series of one study of an album |
| POST | `/albums/{album_id}/sub-albums/` | Create a sub-album |
| POST | `/albums/{album_id}/copy/` | Copy series into another album of the project |
| POST | `/albums/{album_id}/duplicate/` | Duplicate an album |
| GET, POST | `/albums/{album_id}/tokens/` | List or create the album's DICOMweb tokens |
| DELETE | `/albums/{album_id}/tokens/{token_id}/` | Revoke an album token |
| DELETE | `/album-tokens/self/` | An album token revokes itself (authenticated by the album token) |
| GET, POST | `/albums/{album_id}/members/` | List or add members |
| PATCH, DELETE | `/albums/{album_id}/members/{user_id}/` | Change a member's permissions, or remove them |
| GET | `/studies/` | Search studies across every album you see |

The reference at `/api/v1/docs/` documents each route: parameters, permissions required, error cases.

```bash
curl -s -H "Authorization: Bearer $ISENGARD_PERSONAL_TOKEN" \
     "https://isengard.example.org/api/v1/albums/?limit=10"
```

## pysengard

[pysengard](https://github.com/paradim-platform/pysengard) is the Python client of the REST API. It does not cover
DICOMweb: create an album token with pysengard, then use it with any DICOMweb client (see [DICOMweb API](dicomweb-api.md)).

```bash
pip install pysengard
```

```python
import datetime as dt

from pysengard import AlbumCategory, Isengard

# Reads ISENGARD_URL and ISENGARD_TOKEN (a personal token) from the environment.
with Isengard() as isengard:
    for album in isengard.albums.iter():
        print(album.album_id, album.name, album.series_count)

    # A sub-album for an algorithm's results, and a DICOMweb write token to upload into it (STOW-RS).
    results = isengard.albums.create_sub_album('6DgJD3F7', 'Segmentations v2', AlbumCategory.ALGORITHM)
    token = isengard.album_tokens.create(results.album_id, 'pipeline', dt.timedelta(days=7), can_write=True)
    print(token.token)  # the raw value is only returned once
```

An application that writes the results of a job into an album typically:

1. signs its user in through Isengard (OpenID Connect) and reads the albums **as that user**;
2. creates a **write-only album token** on an *Algorithm* sub-album;
3. stores its results with STOW-RS;
4. revokes the token once done (`DELETE /api/v1/album-tokens/self/`).
