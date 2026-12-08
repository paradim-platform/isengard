"""Album token endpoints: list, create and revoke the DICOMweb tokens of an album, and an album token's revocation of itself.

The same rules as the album's "DICOMweb tokens" page: the caller needs ``can_create_token`` on the album, and the token
never grants more than the caller holds (checked again on every DICOMweb request). A token created here records how:
the application whose access token made the call (``Token.issued_via``), or the personal token of the call
(``Token.issued_through``), so that the album's administrators see who holds it.
"""

from django.shortcuts import aget_object_or_404
from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import LimitOffsetPagination, paginate
from ninja.security import HttpBearer
from oauth2_provider.models import AccessToken

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.token import Token
from apps.albums.services.access import get_album_for
from apps.albums.services.tokens import TokenRefused, create_album_token, revoke_album_token
from apps.api.auth import SCOPE_ALBUM_TOKENS_WRITE, required_token, token_user
from apps.api.v1.schemas import AlbumTokenIn, CreatedAlbumTokenOut, ErrorOut, ListedAlbumTokenOut
from apps.core.crypto import sha256_hex

router = Router(tags=['Album tokens'])


class AlbumTokenAuth(HttpBearer):
    """Bearer authentication with an album (DICOMweb) token, valid or not: ``request.auth`` is the token, unknown → 401."""

    openapi_scheme = 'bearer'

    async def authenticate(self, request, token: str):  # type: ignore[override]
        return await Token.objects.filter(hash_token=sha256_hex(token)).afirst()


# Mounted at /album-tokens/: authenticated by the album token itself, not by a user's token.
self_router = Router(tags=['Album tokens'], auth=AlbumTokenAuth())


@router.get(
    '/{album_id}/tokens/',
    response={200: list[ListedAlbumTokenOut], 401: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary='List the album tokens',
)
@paginate(LimitOffsetPagination)
async def list_tokens(request, album_id: str, inactive: bool = False):
    """Return the DICOMweb tokens of the album, latest first, as its token page: the active ones, and with ``inactive``
    the expired and revoked ones too. Never their value, which is not stored.

    Requires a token (an access token: with the ``album-tokens:write`` scope) and ``can_create_token`` on the album.
    The list is paginated with ``limit`` and ``offset``.
    """
    required_token(request, SCOPE_ALBUM_TOKENS_WRITE)
    album = await get_album_for(token_user(request), album_id, AlbumMembership.Permissions.CAN_CREATE_TOKEN)
    tokens = album.tokens.select_related('created_by', 'issued_via', 'issued_through', 'study').order_by('-created_at', '-id')
    return tokens if inactive else tokens.valid()


@router.post(
    '/{album_id}/tokens/',
    response={201: CreatedAlbumTokenOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 422: ErrorOut},
    summary='Create an album token',
)
async def create_token(request, album_id: str, payload: AlbumTokenIn):
    """Create a DICOMweb token of the album and return it with its raw value, shown this once only.

    Requires a token (an access token: with the ``album-tokens:write`` scope) and ``can_create_token`` on the album.
    Read access (``can_read``), which retrieves whole studies, also requires ``can_download`` on the album and, for a
    token of a sub-album that also reads its parent albums (``reads_parent_albums``, the default), on the parent albums
    the caller sees; metadata read access (``can_read_metadata``: QIDO-RS and the WADO-RS ``.../metadata`` resources only)
    requires ``can_access_metadata`` there, which ``can_download`` implies. Without that permission on the parent albums,
    send ``reads_parent_albums: false``: the token then reads the album's own series only.
    """
    issuing_token = required_token(request, SCOPE_ALBUM_TOKENS_WRITE)
    user = token_user(request)
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_CREATE_TOKEN)
    try:
        token, raw_token = await create_album_token(
            user,
            album,
            description=payload.description,
            can_read=payload.can_read,
            can_read_metadata=payload.can_read_metadata,
            can_write=payload.can_write,
            reads_parent_albums=payload.reads_parent_albums,
            expiration_date=payload.expiration_date,
            issued_via=issuing_token.application if isinstance(issuing_token, AccessToken) else None,
            issued_through=None if isinstance(issuing_token, AccessToken) else issuing_token,
        )
    except TokenRefused as refused:
        raise HttpError(422, refused.message) from refused
    token.token = raw_token
    return 201, token


@router.delete(
    '/{album_id}/tokens/{token_id}/',
    response={204: None, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary='Revoke an album token',
)
async def revoke_token(request, album_id: str, token_id: int):
    """Revoke a DICOMweb token of the album: it stops authenticating at once. Revoking it again changes nothing.

    Requires a token (an access token: with the ``album-tokens:write`` scope) and ``can_create_token`` on the album,
    like the album's token page.
    """
    required_token(request, SCOPE_ALBUM_TOKENS_WRITE)
    album = await get_album_for(token_user(request), album_id, AlbumMembership.Permissions.CAN_CREATE_TOKEN)
    # Looked up within the album of the URL: a token of another album is a 404 and is never touched.
    token = await aget_object_or_404(album.tokens.all(), id=token_id)
    await revoke_album_token(token)
    return 204, None


@self_router.delete(
    '/self/',
    response={204: None, 401: ErrorOut},
    summary='Revoke the album token of the call',
)
async def revoke_own_token(request):
    """Revoke the album token sent in ``Authorization: Bearer <album token>``: its holder gives it up once done with it.

    Needs no user's token: an application revokes the album token it was given (e.g. once the jobs that write with it
    have ended). An already revoked or expired token answers 204 too; an unknown one, 401.
    """
    await revoke_album_token(request.auth)
    return 204, None
