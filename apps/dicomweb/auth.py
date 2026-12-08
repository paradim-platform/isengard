"""
DICOMweb Bearer token authentication.

Tokens are album-scoped, optionally narrowed to one study (Token.study), and stored in the apps.albums Token model.
The scope (the series the album shows the token's creator, inherited ones included, narrowed to its study) is enforced by
the validators of apps.dicomweb.utils, through Token.scoped_series().
The raw token value is never stored — only its SHA-256 hex digest (hash_token).

Usage:
    @dicomweb_auth
    async def my_view(request, ...):
        album = request.dicomweb_album
        token = request.dicomweb_token
        ...

    @dicomweb_auth(metadata=True)   # a metadata read: QIDO-RS, the WADO-RS .../metadata resources
    async def my_metadata_view(request, ...):
        ...

After successful authentication the following attributes are set on the request:
    request.dicomweb_token  — the authenticated Token instance
    request.dicomweb_album  — the Album the token is scoped to
    request.dicomweb_actor  — who ingests the instances of a STOW-RS request (ingest_instance's actor): the token here,
                              the user of an external viewer's JWT (apps.external_viewer.auth)

Permission enforcement:
    GET  requests require token.can_read == True; on a metadata view, token.can_read or token.can_read_metadata
    POST requests require token.can_write == True
    All other methods receive 405 before reaching auth.
"""

import functools
import hashlib
import logging
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from apps.albums.models import AlbumMembership, Token
from apps.albums.services.access import can_view_album, has_album_permission, holds_on_visible_lineage
from apps.core.services.orthanc import OrthancError
from apps.core.services.token_usage import touch_last_used
from apps.dicomweb.exceptions import dicomweb_401, dicomweb_403, dicomweb_orthanc_error

logger = logging.getLogger(__name__)

# HTTP methods that require can_write permission. Every other method (GET, HEAD, OPTIONS, but also TRACE or any unknown
# one, which a view may still run) is checked as a read: no method skips the permission check.
_WRITE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def _creator_still_has_access(token: Token, write: bool, metadata: bool) -> bool:
    """A token never grants more than its creator can still do: they must be active, see the album and, to write, upload to it.

    A read retrieves whole studies, an export of the album's data: its creator must hold can_download on the album and, for
    a token of a sub-album that also reads the series of the ancestors its creator sees (``reads_parent_albums``), on each
    of them. A metadata read (``metadata``) only requires can_access_metadata there, which can_download implies.
    """
    creator = token.created_by
    if not creator.is_active:
        return False
    if write:
        return await has_album_permission(creator, token.album, AlbumMembership.Permissions.CAN_UPLOAD)
    if not await can_view_album(creator, token.album):
        return False
    permission = AlbumMembership.Permissions.CAN_ACCESS_METADATA if metadata else AlbumMembership.Permissions.CAN_DOWNLOAD
    if token.reads_parent_albums:
        return await holds_on_visible_lineage(creator, token.album, permission)
    # Limited to the album's own series: the parent albums lend it nothing, so they require nothing.
    return await has_album_permission(creator, token.album, permission)


def dicomweb_auth(view_func: Callable | None = None, *, metadata: bool = False) -> Callable:
    """
    Async decorator that enforces DICOMweb Bearer token authentication.

    ``metadata``: the view is a metadata read (QIDO-RS, the WADO-RS .../metadata resources), open to a token with metadata
    read access (``can_read_metadata``) too. Every other read (whole studies, frames, rendered images) requires ``can_read``.
    Used bare (``@dicomweb_auth``) or with the option (``@dicomweb_auth(metadata=True)``).

    Steps:
    1. Extract the Bearer token from the Authorization header → 401 if absent/malformed.
    2. Hash it with SHA-256 and look up in DB → 401 if not found.
    3. Check token.is_valid_token (not expired, not revoked) → 401 if invalid.
    4. Check can_read (GET; or can_read_metadata on a metadata view) or can_write (POST) → 403 if insufficient.
    5. Check that the token's creator still has that access to the album → 401 otherwise.
    6. Refresh token.last_used (best-effort, at most every few minutes).
    7. Attach token and album to request, then call the wrapped view.
    8. Answer an Orthanc failure raised by the view with a DICOM-JSON error (503 / 404 / 502).
    """
    if view_func is None:
        return functools.partial(_authenticated, metadata=metadata)
    return _authenticated(view_func, metadata=metadata)


def _authenticated(view_func: Callable, metadata: bool) -> Callable:
    """``view_func`` behind the DICOMweb token: the wrapper of ``dicomweb_auth``, the same code for every view
    (apps.external_viewer.dicomweb_urls recognizes the views of apps.dicomweb by it)."""

    @functools.wraps(view_func)
    async def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        # 1. Parse Authorization header.
        auth_header = request.META.get('HTTP_AUTHORIZATION', '')
        if not auth_header.startswith('Bearer '):
            return dicomweb_401('Missing or malformed Authorization header. Expected: Bearer <token>')

        raw_token = auth_header[len('Bearer ') :].strip()
        if not raw_token:
            return dicomweb_401('Bearer token value is empty')

        # 2. Look up token by SHA-256 hash.
        token_hash = _sha256(raw_token)
        try:
            token = await Token.objects.select_related('album', 'album__project', 'created_by', 'study').aget(hash_token=token_hash)
        except Token.DoesNotExist:
            return dicomweb_401('Invalid token')

        # 3. Validate token lifecycle (expiry / revocation).
        if not token.is_valid_token:
            return dicomweb_401('Token is expired or revoked')

        # 4. Check method-level permission. A token with metadata read access only reads the metadata views.
        method = request.method.upper()
        write = method in _WRITE_METHODS
        if not write and not (token.reads_metadata if metadata else token.can_read):
            if token.metadata_only:
                return dicomweb_403('Token only has metadata read access (can_read_metadata): this resource requires can_read')
            return dicomweb_403('Token does not have read permission (can_read=False)')
        if write and not token.can_write:
            return dicomweb_403('Token does not have write permission (can_write=False)')

        # 5. The token stops working once its creator loses that access: removed from the album, its project or the group
        # granting it, deactivated, no longer allowed to upload for a write, or to download from the album or a parent album
        # for a read (to access its metadata, for a metadata read).
        if not await _creator_still_has_access(token, write=write, metadata=metadata):
            return dicomweb_401('The creator of this token no longer has access to this album')

        # 6. Refresh last_used (best-effort: never fails the request).
        await touch_last_used(token)

        # 7. Attach context to request and delegate to the view.
        request.dicomweb_token = token
        request.dicomweb_album = token.album
        request.dicomweb_actor = token

        # 8. Orthanc failures become DICOM-JSON errors, never an HTML 500. A streamed response that already started cannot
        # change its status any more: its views resolve everything that can fail before the first byte.
        try:
            return await view_func(request, *args, **kwargs)
        except OrthancError as exc:
            logger.warning('DICOMweb %s %s: %s', method, request.path, exc)
            return dicomweb_orthanc_error(exc)

    return wrapper
