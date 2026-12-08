"""Creation and revocation of album (DICOMweb) tokens, shared by the web pages and the REST API.

Tokens exist only in Isengard (not in Orthanc): creating, revoking or deleting one is a local operation.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import QuerySet
from django.utils.translation import gettext as _
from oauth2_provider.models import Application

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.token import BaseToken, Token, expiration_date_error
from apps.albums.models.user_token import UserToken
from apps.albums.services.access import has_album_permission, holds_on_visible_ancestors, visible_lineage_ids
from apps.core.crypto import sha256_hex


class TokenRefused(Exception):
    """A token that cannot be created: ``field`` is the faulty field (None for the token as a whole), ``message`` says why."""

    def __init__(self, field: str | None, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class ReadAccess:
    """The read accesses ``user`` may give a token of ``album`` (``read_access``), and over which scope."""

    # Read access (can_read), which retrieves whole studies: can_download on the album.
    read: bool
    # Metadata read access (can_read_metadata): can_access_metadata on the album, which can_download implies.
    metadata: bool
    # The album is a sub-album whose parent albums ``user`` sees: a read token may also read their series (``reads_parent_albums``).
    has_parents: bool = False
    # Each read access over the parent albums too: the same permission on each parent album ``user`` sees.
    read_with_parents: bool = False
    metadata_with_parents: bool = False

    def with_parents(self, can_read: bool) -> bool:
        """Whether a token with read access (``can_read``), else with metadata read access, may also read the parent albums."""
        return self.read_with_parents if can_read else self.metadata_with_parents


async def read_access(user: AbstractBaseUser, album: Album) -> ReadAccess:
    """The read accesses ``user`` may give a token of ``album``, for the creation page: the rules of ``create_album_token``."""
    metadata = await has_album_permission(user, album, AlbumMembership.Permissions.CAN_ACCESS_METADATA)
    read = metadata and await has_album_permission(user, album, AlbumMembership.Permissions.CAN_DOWNLOAD)
    has_parents = await _has_visible_parents(user, album)
    metadata_with_parents = metadata and has_parents and await holds_on_visible_ancestors(user, album, AlbumMembership.Permissions.CAN_ACCESS_METADATA)
    read_with_parents = read and has_parents and await holds_on_visible_ancestors(user, album, AlbumMembership.Permissions.CAN_DOWNLOAD)
    return ReadAccess(read=read, metadata=metadata, has_parents=has_parents, read_with_parents=read_with_parents, metadata_with_parents=metadata_with_parents)


async def _has_visible_parents(user: AbstractBaseUser, album: Album) -> bool:
    """Whether ``album`` is a sub-album with parent albums ``user`` sees, whose series it shows them."""
    return album.parent_id is not None and len(await visible_lineage_ids(user, album)) > 1


async def create_album_token(
    user: AbstractBaseUser,
    album: Album,
    *,
    description: str,
    can_read: bool,
    can_write: bool,
    can_read_metadata: bool = False,
    reads_parent_albums: bool = True,
    expiration_date: datetime,
    issued_via: Application | None = None,
    issued_through: UserToken | None = None,
) -> tuple[Token, str]:
    """Create an integration token of ``album`` for ``user``; returns it with its raw value, shown once and never stored.

    ``user`` must hold ``can_create_token`` on the album: callers get the album with ``access.get_album_for``.
    Created through the REST API: ``issued_via`` is the application whose access token made the call, ``issued_through``
    the personal token of the call. Both None from the web pages.
    ``can_read`` reads everything (whole studies); ``can_read_metadata`` the metadata only (QIDO-RS, the WADO-RS .../metadata
    resources), which ``can_read`` includes.
    ``reads_parent_albums``: the reads of a token of a sub-album also reach the series of its parent albums ``user`` sees, as
    the album page shows them; False limits them to the album's own series. Stored False when it changes nothing: a root
    album, parents ``user`` does not see, a token that reads nothing.
    Raises TokenRefused when the token is not allowed. The token never grants more than ``user`` holds: that is checked
    again on every request (``apps.dicomweb.auth``).
    """
    if not can_read and not can_read_metadata and not can_write:
        raise TokenRefused(None, _('You must select at least one permission.'))
    if can_write and album.is_frozen:
        raise TokenRefused('can_write', _('This album is frozen: no one can add studies to it.'))
    if can_write and album.is_folder:
        raise TokenRefused('can_write', _('This album is a folder: its sub-albums hold the studies.'))
    if error := expiration_date_error(expiration_date):
        raise TokenRefused('expiration_date', error)
    reads_parent_albums = reads_parent_albums and (can_read or can_read_metadata) and await _has_visible_parents(user, album)
    # A read token retrieves whole studies: an export of the album's data, that its creator must be allowed to download. Through
    # a token of a sub-album that reads its parent albums, it also reads the series of the parent albums its creator sees: the
    # same goes for each of them (checked again on every request, see apps.dicomweb.auth).
    if can_read and not await has_album_permission(user, album, AlbumMembership.Permissions.CAN_DOWNLOAD):
        raise TokenRefused('can_read', _('Read access requires the Download permission on this album.'))
    if can_read and reads_parent_albums and not await holds_on_visible_ancestors(user, album, AlbumMembership.Permissions.CAN_DOWNLOAD):
        raise TokenRefused('reads_parent_albums', _('Reading the parent albums through a token requires the Download permission on them: limit the token to this album.'))
    # Metadata read access reads the metadata of the same series: can_access_metadata (or can_download, which implies it).
    if can_read_metadata and not can_read:
        if not await has_album_permission(user, album, AlbumMembership.Permissions.CAN_ACCESS_METADATA):
            raise TokenRefused('can_read_metadata', _('Metadata read access requires the Metadata access permission on this album.'))
        if reads_parent_albums and not await holds_on_visible_ancestors(user, album, AlbumMembership.Permissions.CAN_ACCESS_METADATA):
            raise TokenRefused(
                'reads_parent_albums',
                _('Reading the metadata of the parent albums through a token requires the Metadata access permission on them: limit the token to this album.'),
            )

    raw_token = secrets.token_hex(32)
    token = await Token.objects.acreate(
        description=description,
        expiration_date=expiration_date,
        can_read=can_read,
        can_read_metadata=can_read_metadata,
        can_write=can_write,
        reads_parent_albums=reads_parent_albums,
        album=album,
        created_by=user,
        issued_via=issued_via,
        issued_through=issued_through,
        hash_token=sha256_hex(raw_token),
    )
    return token, raw_token


async def revoke_album_token(token: Token) -> None:
    """Revoke ``token``, which stops authenticating at once. Revoking a revoked token changes nothing."""
    if token.status != Token.Status.REVOKED:
        token.status = Token.Status.REVOKED
        await token.asave(update_fields=['status'])


def revoke_tokens(tokens: QuerySet[Token] | QuerySet[UserToken]) -> int:
    """Revoke every active token of ``tokens`` (album or personal tokens), which stop authenticating at once; returns how many.
    For the admin and its bulk actions, in a single UPDATE. Revoking a revoked token changes nothing."""
    return tokens.filter(status=BaseToken.Status.ACTIVE).update(status=BaseToken.Status.REVOKED)
