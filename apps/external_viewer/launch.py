"""The launch of the external viewer: no credential travels in the redirect URL.

1. ``create_launch`` mints the JWT (apps.external_viewer.tokens) and parks the viewer's configuration in the 'viewer_launch'
   cache for settings.EXTERNAL_VIEWER['LAUNCH_TTL'], under a random launchToken (UUID 4).
2. The browser is redirected to ``external_viewer_url(launch_token)``: ``?iss=<this Isengard>&launchToken=<uuid>``, plus
   ``&StudyInstanceUIDs=<uid>,<uid>,…`` when the launch opens studies: one study, or those of one patient (they are no
   secret: the JWT is what grants them). As in
   SMART App Launch, ``iss`` tells a viewer serving several portals where the launch comes from: it checks it against its
   own list of trusted issuers, then reads ``{iss}/.well-known/dicomweb-launch`` (``discovery_document``).
3. The external viewer fetches its configuration with the launchToken from the document's ``launch_endpoint``
   (views.viewer_config): ``consume_launch`` hands it over once.
"""

import uuid
from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser
from django.core.cache import caches
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership
from apps.albums.services.access import has_album_permission
from apps.external_viewer.tokens import SCOPE_READ, SCOPE_WRITE, issuer, mint_viewer_jwt

LAUNCH_CACHE = 'viewer_launch'


def enabled() -> bool:
    return bool(settings.EXTERNAL_VIEWER['URL'] and settings.EXTERNAL_VIEWER['PUBLIC_URL'])


async def granted_scopes(user: AbstractBaseUser, album: Album) -> list[str]:
    """Reading, and pushing (STOW-RS) when ``user`` may upload to ``album``: the rule of the album's DICOMweb tokens."""
    if await has_album_permission(user, album, AlbumMembership.Permissions.CAN_UPLOAD):
        return [SCOPE_READ, SCOPE_WRITE]
    return [SCOPE_READ]


def viewer_config(user: AbstractBaseUser, album: Album, scopes: list[str], study_uids: Sequence[str] = ()) -> dict:
    """The configuration the external viewer reads (a fixed format): the DICOMweb roots of the album and a fresh JWT,
    which reads the studies ``study_uids`` only when given.

    STOW-RS answers on both roots (``POST {root}/studies``): DICOMweb has a single base URL, and no stowRoot.
    """
    root = f'{issuer()}/dicomweb/{album.album_id}'
    return {
        'dicomweb': {'qidoRoot': f'{root}/qido', 'wadoRoot': f'{root}/wado'},
        'authorization': {'token': mint_viewer_jwt(user, album, scopes, study_uids), 'type': 'Bearer'},
    }


async def create_launch(user: AbstractBaseUser, album: Album, study_uids: Sequence[str] = ()) -> str:
    """A new launchToken, behind which ``user``'s configuration for ``album`` waits for settings.EXTERNAL_VIEWER['LAUNCH_TTL'].

    With ``study_uids``, the JWT reads those studies only, and never pushes: STOW-RS on ``POST {root}/studies`` could not
    be held to them.
    """
    launch_token = str(uuid.uuid4())
    timeout = int(settings.EXTERNAL_VIEWER['LAUNCH_TTL'].total_seconds())
    scopes = [SCOPE_READ] if study_uids else await granted_scopes(user, album)
    config = viewer_config(user, album, scopes, study_uids)
    await caches[LAUNCH_CACHE].aset(_cache_key(launch_token), config, timeout=timeout)
    return launch_token


async def consume_launch(launch_token: str) -> dict | None:
    """The configuration behind ``launch_token``, removed from the cache: None if unknown, expired or already used."""
    try:
        key = _cache_key(str(uuid.UUID(launch_token)))
    except (TypeError, ValueError, AttributeError):
        return None
    cache = caches[LAUNCH_CACHE]
    config = await cache.aget(key)
    if config is None:
        return None
    # Served only by the call that deleted the entry: two concurrent fetches of one launchToken can't both get the JWT.
    if not await cache.adelete(key):
        return None
    return config


def discovery_document() -> dict:
    """What a viewer launched with ``iss`` reads at ``{iss}/.well-known/dicomweb-launch``: no secret, the same for everyone."""
    return {'issuer': issuer(), 'launch_endpoint': f'{issuer()}{reverse("external-viewer-config")}', 'scopes_supported': [SCOPE_READ, SCOPE_WRITE]}


def external_viewer_url(launch_token: str, *, study_uids: Sequence[str] = ()) -> str:
    """settings.EXTERNAL_VIEWER['URL'], with ``iss`` (this Isengard, not a secret), ``launchToken`` and, to open studies,
    ``StudyInstanceUIDs`` added to its query string: the OHIF parameter, comma-separated, the first one the current study
    of a viewer that compares several.
    """
    parts = urlsplit(settings.EXTERNAL_VIEWER['URL'])
    params = [*parse_qsl(parts.query), ('iss', issuer()), ('launchToken', launch_token)]
    if study_uids:
        params.append(('StudyInstanceUIDs', ','.join(study_uids)))
    query = urlencode(params)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or '/', query, parts.fragment))


def _cache_key(launch_token: str) -> str:
    return f'external-viewer-launch:{launch_token}'
