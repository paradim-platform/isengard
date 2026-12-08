"""The external viewer JWT (apps.external_viewer.tokens) on the album-scoped DICOMweb routes /dicomweb/<album_id>/{qido,wado}/...

Usage (apps/external_viewer/dicomweb_urls.py, which answers 405 for a method a URL doesn't serve):

    require_jwt_for_collection(view)              # a read: needs the dicomweb.read scope
    require_jwt_for_collection(view, write=True)  # STOW-RS: needs dicomweb.write, and the user's can_upload, now
    # view(request, *args, **kwargs), album_id taken from the URL

Answers, before the view runs:
    401  no Bearer token, or one whose signature, algorithm, expiration, issuer, audience or claims are wrong
         (the external viewer launches again)
    403  a valid token for another album than the URL's, whose user no longer sees the album or is deactivated, or
         without the scope of the request; for a write, a user who can no longer upload to the album

Then, like dicomweb_auth, it sets request.dicomweb_token (a ViewerGrant), request.dicomweb_album and
request.dicomweb_actor (the user: a push ingests as a web upload of theirs), so the existing views of apps.dicomweb
serve the album with their own scope rules, and answers an Orthanc failure in DICOM JSON.
"""

import functools
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import jwt
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.db.models import QuerySet
from django.http import Http404, HttpRequest
from django.http.response import HttpResponseBase

from apps.albums.models import Album, AlbumMembership
from apps.albums.services.access import get_album_for, has_album_permission, series_scope
from apps.core.models import Series
from apps.core.services.orthanc import OrthancError
from apps.dicomweb.exceptions import dicomweb_401, dicomweb_403, dicomweb_orthanc_error
from apps.external_viewer.tokens import SCOPE_READ, SCOPE_WRITE, decode_viewer_jwt, scopes_of, study_uids_of

logger = logging.getLogger(__name__)


@dataclass
class ViewerGrant:
    """What an external viewer JWT grants, in the shape the DICOMweb views read from a Token (request.dicomweb_token):
    the series ``album`` shows ``created_by`` (``access.series_scope``, inherited series included), narrowed to the studies
    ``study_uids`` when the JWT names some, until ``expiration_date``. A push adds series to ``album`` itself only.
    """

    album: Album
    created_by: AbstractBaseUser
    expiration_date: datetime
    jti: str
    study_uids: tuple[str, ...] = ()
    _scope: QuerySet[Series] | None = field(default=None, init=False, repr=False)

    async def scoped_series(self, *, write: bool = False) -> QuerySet[Series]:
        # Computed once per request, as Token.scoped_series: a fresh copy each time, callers never share its result cache.
        # ``write`` (a STOW-RS, Token.scoped_series) changes nothing: the viewer's grant always reaches the inherited series.
        if self._scope is None:
            series = await series_scope(self.created_by, self.album)
            self._scope = series.filter(study__uid__in=self.study_uids) if self.study_uids else series
        return self._scope.all()


def require_jwt_for_collection(view_func: Callable, *, write: bool = False) -> Callable:
    @functools.wraps(view_func)
    async def wrapper(request: HttpRequest, album_id: str, *args, **kwargs) -> HttpResponseBase:
        scheme, _, raw_token = request.META.get('HTTP_AUTHORIZATION', '').partition(' ')
        if scheme != 'Bearer' or not raw_token.strip():
            return dicomweb_401('Missing or malformed Authorization header. Expected: Bearer <token>')
        try:
            claims = decode_viewer_jwt(raw_token.strip())
        except jwt.ExpiredSignatureError:
            return dicomweb_401('Token is expired: launch the viewer again')
        except jwt.InvalidTokenError as exc:
            logger.info('External viewer JWT refused on %s: %s', request.path, exc)
            return dicomweb_401('Invalid token')

        if claims['context']['collection_id'] != album_id:
            return dicomweb_403('Token is not valid for this collection')

        user = await _active_user(claims['sub'])
        try:
            album = await get_album_for(user, album_id) if user else None
        except Http404:
            album = None
        if album is None:
            return dicomweb_403('The user of this token no longer has access to this collection')

        scope = SCOPE_WRITE if write else SCOPE_READ
        if scope not in scopes_of(claims):
            return dicomweb_403(f'Token does not have the {scope} scope')
        # The scope says what the user could do at launch; a push also needs them to still be allowed to upload.
        if write and not await has_album_permission(user, album, AlbumMembership.Permissions.CAN_UPLOAD):
            return dicomweb_403('The user of this token can no longer upload to this collection')

        request.dicomweb_token = ViewerGrant(
            album=album,
            created_by=user,
            expiration_date=datetime.fromtimestamp(claims['exp'], tz=UTC),
            jti=claims['jti'],
            study_uids=study_uids_of(claims),
        )
        request.dicomweb_album = album
        request.dicomweb_actor = user

        # As dicomweb_auth: Orthanc failures become DICOM-JSON errors, never an HTML 500.
        try:
            return await view_func(request, *args, **kwargs)
        except OrthancError as exc:
            logger.warning('DICOMweb (external viewer) %s %s: %s', request.method, request.path, exc)
            return dicomweb_orthanc_error(exc)

    return wrapper


async def _active_user(user_id: str) -> AbstractBaseUser | None:
    try:
        return await get_user_model().objects.aget(pk=user_id, is_active=True)
    except (get_user_model().DoesNotExist, ValueError):
        return None
