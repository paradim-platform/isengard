"""
Bearer token authentication for the REST API v1.

Two kinds of tokens authenticate a user:
- a personal token (``UserToken``, apps.albums), created by the user on their tokens page: full access to the API;
- an OAuth access token (django-oauth-toolkit), given to an application that signed the user in with Isengard
  (OpenID Connect, apps.core.oidc): limited by its scopes, ``albums:read`` for every call and ``SCOPE_*`` below for writes.
Neither raw value is stored, only its SHA-256 hex digest.

Every call needs a token: a request without one, or with an unknown, expired or revoked one, is answered 401 with
``WWW-Authenticate: Bearer`` (apps.api.ninja). Public albums are public to the signed-in users of the institution, not to the
Internet: the web pages require the SSO for them, and so does the API (finding 4 of docs/security-assessment-2026-11-07.md).
Views get the caller with ``token_user(request)``: the token's user. No private Django attributes are mutated.
"""

import logging

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser
from django.utils import timezone
from ninja.errors import AuthenticationError, HttpError
from ninja.security import HttpBearer
from oauth2_provider.models import AccessToken

from apps.albums.models.user_token import UserToken
from apps.core.crypto import sha256_hex
from apps.core.services.token_usage import touch_last_used

logger = logging.getLogger(__name__)

# The REST API scopes of an access token (settings.OAUTH2_PROVIDER['SCOPES']).
SCOPE_READ = 'albums:read'
SCOPE_ALBUMS_WRITE = 'albums:write'
SCOPE_ALBUM_TOKENS_WRITE = 'album-tokens:write'
SCOPE_ALBUM_MEMBERS_WRITE = 'album-members:write'


async def _resolve_user_token(token_hash: str) -> UserToken | None:
    """Look up and validate a UserToken by the digest of its raw value, refreshing its last_used: None when unknown, expired, revoked or its user deactivated."""
    try:
        user_token = await UserToken.objects.select_related('user').aget(hash_token=token_hash)
    except UserToken.DoesNotExist:
        return None
    if not user_token.is_valid_token or not user_token.user.is_active:
        return None
    await touch_last_used(user_token)
    return user_token


async def _resolve_access_token(token_hash: str) -> AccessToken | None:
    """Look up and validate an OAuth access token by the digest of its raw value: None when unknown, expired, without a user (client credentials) or its user deactivated."""
    access_token = await AccessToken.objects.select_related('user', 'application').filter(token_checksum=token_hash).afirst()
    if access_token is None or access_token.expires <= timezone.now():
        return None
    if access_token.user is None or not access_token.user.is_active:
        return None
    return access_token


class UserTokenAuth(HttpBearer):
    """Bearer authentication with a personal or an OAuth access token.

    - No ``Authorization`` header, or not a Bearer one → 401.
    - Valid Bearer token                                → ``request.auth`` = the ``UserToken`` or ``AccessToken``.
    - Unknown, expired or revoked token                 → 401.
    - Access token without ``albums:read``              → 403.

    ``__call__`` is overridden because ``HttpBearer.__call__`` is synchronous, and the lookups are async.
    The class name is the security scheme of the OpenAPI document (django-ninja).
    """

    async def __call__(self, request):  # type: ignore[override]
        auth_value = request.headers.get('Authorization', '')
        parts = auth_value.split(' ', 1)
        if len(parts) != 2 or parts[0].lower() != 'bearer':
            # No header, or not a Bearer one → 401 (django-ninja answers for a None).
            return None
        return await self.authenticate(request, parts[1].strip())

    async def authenticate(self, request, token: str):  # type: ignore[override]
        token_hash = sha256_hex(token)
        if user_token := await _resolve_user_token(token_hash):
            return user_token
        access_token = await _resolve_access_token(token_hash)
        if access_token is None:
            return None  # invalid/expired token → 401
        if not access_token.allow_scopes([SCOPE_READ]):
            raise HttpError(403, f'This access token lacks the {SCOPE_READ} scope.')
        application = access_token.application.name if access_token.application else '-'
        logger.info("'%s' via '%s': %s %s", access_token.user.get_username(), application, request.method, request.path)
        return access_token


user_token_auth = UserTokenAuth()


def token_user(request) -> AbstractBaseUser | AnonymousUser:
    """The user of the request's token. AnonymousUser, who sees nothing but public albums, if a view ever ran without one (none does)."""
    if not isinstance(request.auth, UserToken | AccessToken):
        return AnonymousUser()
    return request.auth.user


def required_token(request, scope: str) -> UserToken | AccessToken:
    """The token of the request, for the writes: 401 without one, 403 for an access token without ``scope``."""
    if not isinstance(request.auth, UserToken | AccessToken):
        raise AuthenticationError()
    if isinstance(request.auth, AccessToken) and not request.auth.allow_scopes([scope]):
        raise HttpError(403, f'This access token lacks the {scope} scope.')
    return request.auth
