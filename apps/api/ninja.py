"""Isengard REST API v1 — django-ninja entry point.

Mount at ``/api/v1/`` in ``config/urls.py``.
OpenAPI docs are served at ``/api/v1/docs/``.

It lists the projects and albums a token's user sees, searches the studies of those albums, creates albums and sub-albums and changes their
details, copies series between the albums of a project, lists, creates and revokes album (DICOMweb) tokens, and adds members to an album and
changes their permissions or removes them. The token is a personal token, or the access token of an application the user signed in to with Isengard
(see ``apps.api.auth``). The stewards and the personal tokens are managed from the web pages only.
"""

from django.core.exceptions import PermissionDenied
from ninja import NinjaAPI
from ninja.errors import AuthenticationError

from apps.api.auth import user_token_auth
from apps.api.v1.albums import router as albums_router
from apps.api.v1.me import router as me_router
from apps.api.v1.members import router as members_router
from apps.api.v1.projects import router as projects_router
from apps.api.v1.studies import router as studies_router
from apps.api.v1.tokens import router as tokens_router, self_router as album_token_self_router

api = NinjaAPI(
    version='1.0.0',
    title='Isengard API',
    description=(
        'Isengard REST API — the projects and albums you can see, the studies they hold, albums and sub-albums for your results, '
        'the copy of series between the albums of a project, the DICOMweb tokens and the members of your albums. '
        'Every call needs ``Authorization: Bearer <your-personal-token>`` (401 without it). '
        'An application that signs its users in with Isengard (OpenID Connect, ``/o/``) sends their access token instead, '
        'limited by its scopes: ``albums:read``, ``albums:write`` (albums, sub-albums, copies), ``album-tokens:write``, ``album-members:write``.'
    ),
    docs_url='/docs/',
    auth=user_token_auth,
)

api.add_router('/projects/', projects_router)
api.add_router('/albums/', albums_router)
api.add_router('/albums/', tokens_router)
api.add_router('/albums/', members_router)
api.add_router('/album-tokens/', album_token_self_router)
api.add_router('/studies/', studies_router)
api.add_router('/me/', me_router)


@api.exception_handler(AuthenticationError)
def unauthorized(request, exc):
    """No token, or an unknown, expired or revoked one: 401, with the challenge RFC 6750 asks for."""
    response = api.create_response(request, {'detail': 'Unauthorized'}, status=401)
    response['WWW-Authenticate'] = 'Bearer'
    return response


@api.exception_handler(PermissionDenied)
def permission_denied(request, exc):
    """``access.get_album_for`` raises PermissionDenied when the album is visible but the permission is missing: 403, as on the web pages."""
    return api.create_response(request, {'detail': 'Permission denied'}, status=403)
