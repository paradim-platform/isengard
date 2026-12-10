"""Production settings whose sign-in is the institution's LDAP directory instead of Microsoft's SSO: the login
page's password form, checked by the directory (apps.core.ldap_auth.LdapBackend).

Everything else is config.settings.prod, copied: prod.py can't be imported here, as it requires the Microsoft variables whenever
local login is off. apps/core/tests/test_prod_ldap_settings.py fails when the two modules drift apart; the reasons behind each
setting are written in prod.py.
"""

# ruff: noqa: F401, F403, F405

import base64
import os

from django.core.exceptions import ImproperlyConfigured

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

# The directory. Required unless LOCAL_LOGIN, as Microsoft's SSO in prod.py; with LOCAL_LOGIN, on when LDAP_SERVER_URI is set.
LDAP_LOGIN = not LOCAL_LOGIN or bool(os.getenv('LDAP_SERVER_URI'))

if LDAP_LOGIN:
    LDAP = {
        # One server or several (domain controllers, comma-separated), tried in turn: ldaps://dc1.example.org,ldaps://dc2.example.org
        'SERVER_URIS': [uri.strip() for uri in os.environ['LDAP_SERVER_URI'].split(',') if uri.strip()],
        # StartTLS on ldap:// servers, before the bind.
        'START_TLS': os.getenv('LDAP_START_TLS', '').lower() in ('true', '1', 'yes'),
        # The CA that signed the servers' certificates (PEM), when it isn't one of the system's.
        'CA_BUNDLE_PATH': os.getenv('LDAP_CA_BUNDLE') or None,
        # The service account that finds a user's entry; empty: an anonymous search, for a directory that allows it.
        'BIND_DN': os.getenv('LDAP_BIND_DN', ''),
        'BIND_PASSWORD': os.getenv('LDAP_BIND_PASSWORD', ''),
        'USER_SEARCH_BASE': os.environ['LDAP_USER_SEARCH_BASE'],
        # {login}: what the user typed, escaped. The default suits a directory whose people are objectCategory=person and
        # objectClass=user, named by sAMAccountName or userPrincipalName; computers and contacts aren't found.
        'USER_FILTER': os.getenv('LDAP_USER_FILTER') or '(&(objectCategory=person)(objectClass=user)(|(sAMAccountName={login})(userPrincipalName={login})(mail={login})))',
        # The Django username, lower-cased. Choose it before the first sign-in: changing it makes every user a new account.
        'USERNAME_ATTRIBUTE': os.getenv('LDAP_USERNAME_ATTRIBUTE') or 'sAMAccountName',
        # The DN of the group whose members, nested groups included, may sign in; empty: every entry the filter finds.
        'REQUIRE_GROUP': os.getenv('LDAP_REQUIRE_GROUP', ''),
        # Seconds to connect and to wait for each answer.
        'TIMEOUT': 10,
    }
    if not LDAP['SERVER_URIS']:
        raise ImproperlyConfigured('LDAP_SERVER_URI names no server')
    for uri in LDAP['SERVER_URIS']:
        if not uri.lower().startswith(('ldaps://', 'ldap://')):
            raise ImproperlyConfigured(f'LDAP_SERVER_URI must start with ldaps:// or ldap://: {uri}')
        # The users' passwords cross the connection: never in clear.
        if uri.lower().startswith('ldap://') and not LDAP['START_TLS']:
            raise ImproperlyConfigured(f'{uri} would send the passwords in clear: use ldaps://, or LDAP_START_TLS=true')
        if uri.lower().startswith('ldaps://') and LDAP['START_TLS']:
            raise ImproperlyConfigured(f'LDAP_START_TLS is for ldap:// servers, {uri} is already TLS')
    if '{login}' not in LDAP['USER_FILTER']:
        raise ImproperlyConfigured('LDAP_USER_FILTER must contain {login}')
    if LDAP['CA_BUNDLE_PATH'] and not os.path.isfile(LDAP['CA_BUNDLE_PATH']):
        raise ImproperlyConfigured(f'LDAP_CA_BUNDLE: no file {LDAP["CA_BUNDLE_PATH"]}')

    # With LOCAL_LOGIN, local passwords first (base.py's backends), then the directory; without, the directory alone.
    AUTHENTICATION_BACKENDS = [*AUTHENTICATION_BACKENDS, 'apps.core.ldap_auth.LdapBackend'] if LOCAL_LOGIN else ['apps.core.ldap_auth.LdapBackend']


TIME_ZONE = 'America/Toronto'
# The login page's password form is the directory's: never hidden.
SOCIALACCOUNT_ONLY = False

SOCIALACCOUNT_LOGIN_ON_GET = False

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
