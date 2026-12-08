"""Test helpers: an application registered for "Sign in with Isengard", and the access tokens it gets for its users."""

import secrets
from datetime import timedelta

from django.utils import timezone
from oauth2_provider.models import AccessToken, Application

REDIRECT_URI = 'https://job-manager.example.org/oidc/callback/'
CLIENT_SECRET = 'job-manager-secret'
# What job-manager asks for.
JOB_MANAGER_SCOPE = 'openid profile email albums:read album-tokens:write'


def register_application(name: str = 'job-manager', **fields) -> Application:
    """A first-party application, registered as an administrator does in the admin."""
    return Application.objects.create(
        name=name,
        client_type=Application.CLIENT_CONFIDENTIAL,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        algorithm=Application.RS256_ALGORITHM,
        redirect_uris=REDIRECT_URI,
        client_secret=CLIENT_SECRET,
        skip_authorization=True,
        **fields,
    )


def create_access_token(user, application: Application, scope: str = JOB_MANAGER_SCOPE, expires_in: timedelta = timedelta(hours=8)) -> tuple[AccessToken, str]:
    """An access token of ``application`` for ``user``, as the token endpoint issues it; returns it with its raw value."""
    raw = secrets.token_urlsafe(30)
    token = AccessToken.objects.create(user=user, application=application, token=raw, scope=scope, expires=timezone.now() + expires_in)
    return token, raw
