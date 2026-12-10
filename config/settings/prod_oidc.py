"""Production settings whose single sign-on is the institution's own OpenID Connect provider instead of Microsoft's.

Everything else is config.settings.prod, copied: prod.py can't be imported here, as it requires the Microsoft variables whenever
local login is off. apps/core/tests/test_prod_oidc_settings.py fails when the two modules drift apart; the reasons behind each
setting are written in prod.py.
"""

# ruff: noqa: F401, F403, F405

import base64
import os

from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy

from .base import *

DEBUG = os.getenv('DEBUG', '').lower() in ('true', '1', 'yes')
SECRET_KEY = os.environ['DJANGO_SECRET_KEY']


def _env_list(name: str, default: str = '') -> list[str]:
    """A comma-separated environment variable; unset or empty means the default."""
    return [item.strip() for item in (os.getenv(name) or default).split(',') if item.strip()]


ALLOWED_HOSTS = _env_list('ALLOWED_HOSTS', '*')
CSRF_TRUSTED_ORIGINS = _env_list('CSRF_TRUSTED_ORIGINS')
if wildcards := [origin for origin in CSRF_TRUSTED_ORIGINS if '*' in origin]:
    raise ImproperlyConfigured(f'CSRF_TRUSTED_ORIGINS must name exact origins, no wildcard: {", ".join(wildcards)}')

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DATABASE_NAME', 'postgres'),
        'USER': os.getenv('DATABASE_USERNAME', 'postgres'),
        'PASSWORD': os.getenv('DATABASE_PASSWORD', 'postgres'),
        'HOST': os.getenv('DATABASE_HOST', 'localhost'),
        'PORT': os.getenv('DATABASE_PORT', '5432'),
        'OPTIONS': {'pool': {'min_size': 1, 'max_size': int(os.getenv('DATABASE_POOL_MAX_SIZE') or 10)}},
    }
}

LOCAL_LOGIN = os.getenv('LOCAL_LOGIN', '').lower() in ('true', '1', 'yes')
ACCOUNT_LOCAL_SIGNUP = False

# The institution's OpenID Connect provider, found by its discovery document (OAUTH_SERVER_URL/.well-known/openid-configuration).
# Required unless LOCAL_LOGIN, as Microsoft's in prod.py; with LOCAL_LOGIN, on when OAUTH_SERVER_URL is set.
if not LOCAL_LOGIN or os.getenv('OAUTH_SERVER_URL'):
    INSTALLED_APPS += [
        'allauth.socialaccount.providers.openid_connect',
    ]

    SOCIALACCOUNT_PROVIDERS = {
        'openid_connect': {
            # PKCE on top of the client secret: an authorization code intercepted on its way back can't be redeemed.
            'OAUTH_PKCE_ENABLED': True,
            'APPS': [
                {
                    # In the redirect URI to register at the provider (https://<host>/accounts/oidc/sso/login/callback/) and in
                    # every user's social account: changing it signs each user up anew, as a new account.
                    'provider_id': 'sso',
                    # The login page's button, shown when local login is on or after signing out.
                    'name': os.getenv('OAUTH_PROVIDER_NAME') or gettext_lazy("Your institution's account"),
                    'client_id': os.environ['OAUTH_CLIENT_ID'],
                    'secret': os.environ['OAUTH_CLIENT_SECRET'],
                    'settings': {
                        'server_url': os.environ['OAUTH_SERVER_URL'],
                        # Space- or comma-separated. A provider that only puts the claims of its own rules in the ID token for
                        # an extra scope needs it here.
                        'scope': (os.getenv('OAUTH_SCOPES') or 'openid profile email').replace(',', ' ').split(),
                        # The user's email and names come from the ID token. A provider whose userinfo endpoint gives no more
                        # than the subject would otherwise sign up users without them: allauth reads one source, userinfo
                        # first. OAUTH_FETCH_USERINFO=true for a provider that only gives them through userinfo.
                        'fetch_userinfo': os.getenv('OAUTH_FETCH_USERINFO', '').lower() in ('true', '1', 'yes'),
                        # The claim that identifies a user, for good: changing it later makes every user a new account.
                        'uid_field': os.getenv('OAUTH_UID_CLAIM') or 'sub',
                    },
                }
            ],
        }
    }


TIME_ZONE = 'America/Toronto'
SOCIALACCOUNT_ONLY = not LOCAL_LOGIN

if SOCIALACCOUNT_ONLY:
    AUTHENTICATION_BACKENDS = ['apps.core.auth_backends.SocialOnlyBackend']

SOCIALACCOUNT_LOGIN_ON_GET = False

# https in the redirect URI too: allauth builds it with this protocol.
ACCOUNT_DEFAULT_HTTP_PROTOCOL = 'https'

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
LANGUAGE_COOKIE_SECURE = True
SESSION_COOKIE_NAME = '__Host-sessionid'
CSRF_COOKIE_NAME = '__Host-csrftoken'

SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS') or 3600)
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SILENCED_SYSTEM_CHECKS = ['security.W005', 'security.W008', 'security.W021']

if oidc_rsa_private_key := os.getenv('OIDC_RSA_PRIVATE_KEY'):
    OAUTH2_PROVIDER['OIDC_ENABLED'] = True
    OAUTH2_PROVIDER['OIDC_RSA_PRIVATE_KEY'] = base64.b64decode(oidc_rsa_private_key).decode()

ORTHANC = {
    'ORTHANC_URL': os.environ['ORTHANC_URL'],
    'ORTHANC_USERNAME': os.environ['ORTHANC_USERNAME'],
    'ORTHANC_PASSWORD': os.environ['ORTHANC_PASSWORD'],
    'CA_BUNDLE_PATH': os.environ.get('ORTHANC_CA_BUNDLE_PATH') or None,
    'VERIFY_SSL': os.environ.get('ORTHANC_VERIFY_SSL', 'true').lower() not in ('false', '0', 'no'),
    'NGINX_FRAMES': os.environ.get('ORTHANC_NGINX_FRAMES', '').lower() in ('true', '1', 'yes'),
}

THUMBNAILS = {**THUMBNAILS, 'VIA_NGINX': os.environ.get('THUMBNAILS_VIA_NGINX', 'true').lower() not in ('false', '0', 'no')}
