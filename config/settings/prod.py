"""Production settings using environment variables and PostgreSQL."""

# ruff: noqa: F401, F403, F405

import base64
import os

from django.core.exceptions import ImproperlyConfigured

from .base import *

DEBUG = os.getenv('DEBUG', '').lower() in ('true', '1', 'yes')
# Required: no fallback, so a missing key stops the start instead of signing with a key published in the repository.
SECRET_KEY = os.environ['DJANGO_SECRET_KEY']


def _env_list(name: str, default: str = '') -> list[str]:
    """A comma-separated environment variable; unset or empty means the default."""
    return [item.strip() for item in (os.getenv(name) or default).split(',') if item.strip()]


# '*' by default: health probes call with the container's IP as host, and the proxy in front only routes the site's own names.
ALLOWED_HOSTS = _env_list('ALLOWED_HOSTS', '*')
# Origins allowed to POST besides the site itself, scheme included (https://viewer.example.org). Empty in practice: every form
# posts to the same origin, the DICOMweb and viewer routes are csrf_exempt and Bearer-authenticated, and the OIDC token endpoint
# is server-to-server. No wildcard (https://*.example.org): it would trust every host of the domain, including one a third party
# controls, which could then plant a csrftoken cookie and post as a signed-in user.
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
        # One pool per gunicorn worker. Without it each request opens a new connection: persistent connections (CONN_MAX_AGE)
        # aren't reused under ASGI, every request runs its queries in a thread of its own. Workers × max_size must fit in the
        # server's max_connections; a request waits up to 30 s for a free connection, then fails.
        'OPTIONS': {'pool': {'min_size': 1, 'max_size': int(os.getenv('DATABASE_POOL_MAX_SIZE') or 10)}},
    }
}

# Local accounts (username and password), for a deployment without SSO. Opt-in: a missing OAUTH_*
# variable must stop the start of production, not open it to passwords. The accounts are made by an administrator (createsuperuser,
# then the admin site), never by signing up; the Microsoft SSO stays on when OAUTH_CLIENT_ID is set too.
LOCAL_LOGIN = os.getenv('LOCAL_LOGIN', '').lower() in ('true', '1', 'yes')
ACCOUNT_LOCAL_SIGNUP = False

if not LOCAL_LOGIN or os.getenv('OAUTH_CLIENT_ID'):
    INSTALLED_APPS += [
        'allauth.socialaccount.providers.microsoft',
    ]

    SOCIALACCOUNT_PROVIDERS = {
        'microsoft': {
            'APP': {
                'client_id': os.environ['OAUTH_CLIENT_ID'],
                'secret': os.environ['OAUTH_CLIENT_SECRET'],
                'settings': {
                    'tenant': os.environ['OAUTH_TENANT_ID'],
                },
            },
        }
    }


TIME_ZONE = 'America/Toronto'
SOCIALACCOUNT_ONLY = not LOCAL_LOGIN

# SOCIALACCOUNT_ONLY only hides allauth's password forms. With local login off, no backend accepts a local password, so the admin form can't either.
if SOCIALACCOUNT_ONLY:
    AUTHENTICATION_BACKENDS = ['apps.core.auth_backends.SocialOnlyBackend']

# Sign-in goes through allauth's POST confirmation page (CSRF-protected) to prevent login CSRF.
SOCIALACCOUNT_LOGIN_ON_GET = False

ACCOUNT_DEFAULT_HTTP_PROTOCOL = 'https'

# Production is served over HTTPS, with TLS ended by the proxy in front of the container: trust the X-Forwarded-Proto it sets
# (docker/nginx.conf passes it on), so request.is_secure() and absolute URLs say https. The proxy must overwrite a client's value.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
# The browser sends the session and CSRF cookies over HTTPS only.
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
LANGUAGE_COOKIE_SECURE = True
# The __Host- prefix: a browser only keeps such a cookie when it is Secure, has no Domain and Path=/, and only from this very
# host. A cookie planted by another host of the domain (cookie tossing from *.ulaval.ca) can neither replace nor shadow them.
# Development keeps Django's names: the prefix refuses plain HTTP. Renaming signs every open session out, once.
SESSION_COOKIE_NAME = '__Host-sessionid'
CSRF_COOKIE_NAME = '__Host-csrftoken'

# Strict-Transport-Security on every answer to a request forwarded as HTTPS (none over plain HTTP: a trial on
# http://localhost:8080 keeps working): the browser then refuses plain HTTP for this host, and a certificate error can't be
# clicked through. An hour by default, as long as a mistake would last; SECURE_HSTS_SECONDS=31536000 (a year) once a release has
# run without incident, 0 for no header. Not includeSubDomains: the hosts below this one are other services.
SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS') or 3600)
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
# What `check --deploy` need not ask for: includeSubDomains and the preload list (W005, W021), decided against above, and
# SECURE_SSL_REDIRECT (W008), as the proxy that ends TLS already redirects plain HTTP to HTTPS.
SILENCED_SYSTEM_CHECKS = ['security.W005', 'security.W008', 'security.W021']

# OpenID Connect provider: the RSA private key that signs the ID tokens, a PEM encoded in base64 (one line, for the secret).
# Optional: without it, OIDC is off and no application can sign in with Isengard.
if oidc_rsa_private_key := os.getenv('OIDC_RSA_PRIVATE_KEY'):
    OAUTH2_PROVIDER['OIDC_ENABLED'] = True
    OAUTH2_PROVIDER['OIDC_RSA_PRIVATE_KEY'] = base64.b64decode(oidc_rsa_private_key).decode()

ORTHANC = {
    'ORTHANC_URL': os.environ['ORTHANC_URL'],
    'ORTHANC_USERNAME': os.environ['ORTHANC_USERNAME'],
    'ORTHANC_PASSWORD': os.environ['ORTHANC_PASSWORD'],
    # TLS verification of the Orthanc connection: a CA bundle for a private PKI, or off (local development only).
    'CA_BUNDLE_PATH': os.environ.get('ORTHANC_CA_BUNDLE_PATH') or None,
    'VERIFY_SSL': os.environ.get('ORTHANC_VERIFY_SSL', 'true').lower() not in ('false', '0', 'no'),
    # DICOMweb frames sent by the image's nginx straight from Orthanc: needs Orthanc's DICOMweb plugin (1.9 or later).
    'NGINX_FRAMES': os.environ.get('ORTHANC_NGINX_FRAMES', '').lower() in ('true', '1', 'yes'),
}

# The image's nginx sends the thumbnail files (docker/nginx.conf, /_thumbnails/); THUMBNAILS_VIA_NGINX=false lets Django send them.
THUMBNAILS = {**THUMBNAILS, 'VIA_NGINX': os.environ.get('THUMBNAILS_VIA_NGINX', 'true').lower() not in ('false', '0', 'no')}
