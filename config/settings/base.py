import os
import tempfile
from datetime import timedelta
from pathlib import Path

from django.utils.translation import gettext_lazy as _

# The Django LOGGING setting, for every settings module; its level comes from the LOG_LEVEL environment variable.
from config.logging import LOGGING  # noqa: F401

BASE_DIR = Path(__file__).resolve().parent.parent.parent

INSTALLED_APPS = [
    # Django
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.sites',
    'django.contrib.staticfiles',
    # allauth
    'allauth',
    'allauth.account',
    # Social accounts link a user to their SSO identity, whose id the OpenID Connect provider gives to applications
    # (the ``azure_oid`` claim, apps/core/oidc.py). The provider itself (Microsoft) is only installed in prod.
    'allauth.socialaccount',
    # OpenID Connect provider: the PARADIM applications (job-manager) sign their users in through Isengard (/o/).
    'oauth2_provider',
    # Swagger UI from django-ninja's own static files (templates/ninja/swagger.html) instead of its CDN template: /api/v1/docs/ and
    # /api/dicomweb/docs/ load nothing from cdn.jsdelivr.net (apps/core/vendor.py).
    'ninja',
    'tailwind',
    'theme',
    'apps.core',
    'apps.albums',
    'apps.dicomweb',
    'apps.api',
    'apps.external_viewer',
    'health_check',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    # Content-Security-Policy on the HTML pages (CSP_* below).
    'apps.core.csp.ContentSecurityPolicyMiddleware',
    # Permissions-Policy (PERMISSIONS_POLICY below) and Cache-Control: no-store on the HTML pages.
    'apps.core.page_headers.PageHeadersMiddleware',
    # /health// → /health/: nginx passes repeated slashes on, and no URL pattern matches them.
    'apps.core.slashes.MergeSlashesMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    # The language of the page: the language cookie set by the header's picker (set_language), else the browser's Accept-Language.
    'django.middleware.locale.LocaleMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'allauth.account.middleware.AccountMiddleware',
    # Every view requires a signed-in user unless marked with @login_not_required: see the public endpoints in config/urls.py.
    # Django's LoginRequiredMiddleware, with HX-Redirect for HTMX requests (apps/core/htmx_login.py).
    'apps.core.htmx_login.HtmxLoginRequiredMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # Orthanc failures raised by a view → 503 / 404 / 502 instead of a 500.
    'apps.core.orthanc_errors.OrthancErrorMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'theme' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.template.context_processors.i18n',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'apps.core.context_processors.site_announcements',
                'apps.core.context_processors.theme',
            ],
        },
    },
]
TAILWIND_APP_NAME = 'theme'

ASGI_APPLICATION = 'config.asgi.application'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# English is the source language: the strings of the code and templates are in English, translated in locale/<code>/LC_MESSAGES/.
# A new language goes here and gets its catalogue with `makemessages -l <code>` (see docs/developer-guide.md, Translations).
LANGUAGE_CODE = 'en'
LANGUAGES = [
    ('en', _('English')),
    ('fr', _('French')),
    ('de', _('German')),
]
LOCALE_PATHS = [BASE_DIR / 'locale']
# The language picked in the header outlives the session: kept for a year.
LANGUAGE_COOKIE_AGE = 365 * 24 * 3600
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}

SITE_ID = 1

AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
    'allauth.account.auth_backends.AuthenticationBackend',
]


DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Read by apps.core.services.orthanc only. Timeouts are set per kind of call in that module.
ORTHANC = {
    'ORTHANC_URL': '',
    'ORTHANC_USERNAME': '',
    'ORTHANC_PASSWORD': '',
    'CA_BUNDLE_PATH': None,
    'VERIFY_SSL': True,
    # DICOMweb frames sent by nginx straight from Orthanc's DICOMweb plugin, once Django has authorized the series (apps/dicomweb/nginx.py).
    'NGINX_FRAMES': False,
}

# The external viewer (apps/external_viewer, docs/external-viewer-docs.md). Off while EXTERNAL_VIEWER_URL or ISENGARD_PUBLIC_URL is empty.
EXTERNAL_VIEWER = {
    # Where the launch redirects, with ?launchToken=<uuid>; its origin is the only one CORS lets call Isengard.
    'URL': os.environ.get('EXTERNAL_VIEWER_URL', ''),
    # Isengard as the browser reaches it, without a trailing slash: the JWT's iss, and the base of the DICOMweb roots.
    'PUBLIC_URL': os.environ.get('ISENGARD_PUBLIC_URL', ''),
    # HS256 key of the JWT, 32 characters or more. Empty: a key derived from SECRET_KEY (apps.external_viewer.tokens).
    'JWT_SECRET': os.environ.get('EXTERNAL_VIEWER_JWT_SECRET', ''),
    'JWT_TTL': timedelta(hours=1),
    # How long the launchToken waits for the external viewer to fetch its configuration, once.
    'LAUNCH_TTL': timedelta(seconds=60),
    # The studies the eye icon of a patient opens together, the latest first: OxideViewer opens at most 4 side by side and
    # ignores the others, and every StudyInstanceUID (up to 64 characters) lengthens the redirect URL.
    'MAX_STUDIES': 4,
}

# 'default' is Django's own default, local to the worker. 'viewer_launch' holds the external viewer's launchTokens: shared by every worker
# and pod (the launch and the configuration fetch rarely hit the same process), in a table created by apps/external_viewer/migrations.
CACHES = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    # Past MAX_ENTRIES rows, DatabaseCache culls a third of them, live launchTokens included: far above a minute of launches.
    'viewer_launch': {'BACKEND': 'django.core.cache.backends.db.DatabaseCache', 'LOCATION': 'external_viewer_launch_cache', 'OPTIONS': {'MAX_ENTRIES': 10000}},
    # Small values computed for every worker of every pod alike (apps.albums.services.project_stats, activity): in a table created by
    # apps/core/migrations/0004_shared_cache_table. No Redis: these values are few and small, a database table is one service less to run.
    'shared': {'BACKEND': 'django.core.cache.backends.db.DatabaseCache', 'LOCATION': 'isengard_shared_cache', 'OPTIONS': {'MAX_ENTRIES': 50000}},
}

# The series thumbnails (apps.albums.services.thumbnails, PERF-06): JPEG files Orthanc rendered, on the pod's disk, shared by its
# workers and by nginx, lost with the pod. The pages link them by signed URLs; Django checks the signature without a query.
THUMBNAILS = {
    # docker/nginx.conf serves this directory as the internal location /_thumbnails/: keep both in step.
    'DIR': Path(tempfile.gettempdir()) / 'isengard-thumbnails',
    # A few KB each: 10,000 of them stay under 100 MB. Past it, the oldest are deleted.
    'MAX_FILES': 10000,
    # How long a signed URL lives at least; it is issued for the next whole half-hour on top, so that a page reloaded meanwhile
    # links the same URLs and the browser keeps the images. A revoked access still sees the thumbnails already issued, that long.
    'URL_LIFETIME': timedelta(hours=1),
    # nginx sends the file (X-Accel-Redirect to /_thumbnails/); off, Django sends it itself (development, or a way back).
    'VIA_NGINX': False,
    # Render the thumbnails of the series an upload or STOW-RS request stored, in the background, once it is answered.
    'PREGENERATE': True,
}

LOGIN_URL = 'account_login'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/accounts/login/'

# No "Successfully signed in" message, which no page of the application shows (apps/core/login.py).
ACCOUNT_ADAPTER = 'apps.core.login.AccountAdapter'
SOCIALACCOUNT_ADAPTER = 'apps.core.login.SocialAccountAdapter'
ACCOUNT_LOGIN_METHODS = {'username', 'email'}
ACCOUNT_EMAIL_VERIFICATION = 'none'

# A session ends 8 hours after it was last saved (in practice, sign-in), or when the browser closes.
# No SESSION_SAVE_EVERY_REQUEST: every request of a page (thumbnails, HTMX) carries the session cookie, so each one would write the session row.
SESSION_COOKIE_AGE = 8 * 3600
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

# Files in one web upload (a DICOM folder holds one file per instance). Django's default of 100 is too low for a single series.
DATA_UPLOAD_MAX_NUMBER_FILES = 10000
# The largest instance a web upload accepts, as a file or as a member of a ZIP (bytes). A ZIP member is refused on its declared size
# before it is decompressed: a ZIP bomb (a few MB inflating to tens of GB) would otherwise fill the pod's disk. Real instances
# (whole-slide images aside) weigh at most a few hundred MB. nginx bounds the whole request at 5 GB (docker/nginx.conf).
UPLOAD_MAX_INSTANCE_SIZE = 4 * 1024**3
# Instances in flight at once for one upload request or STOW-RS request (apps.core.services.ingestion.ingest_each, PERF-11):
# an instance mostly waits for Orthanc. With the browser sending UPLOAD_PARALLEL_BATCHES batches at once, Orthanc receives at
# most INGEST_CONCURRENCY × UPLOAD_PARALLEL_BATCHES POST /instances from one upload.
INGEST_CONCURRENCY = int(os.getenv('INGEST_CONCURRENCY') or 4)
# The web upload sends the files chosen in batches (FEAT-01, apps/albums/static/albums/upload.js), several at once, each a
# request: a lost batch is sent again, and what was sent stays even if the page closes. Off: one request for every file.
UPLOAD_BATCHING = (os.getenv('UPLOAD_BATCHING') or 'true').lower() not in ('0', 'false', 'no', 'off')
UPLOAD_BATCH_FILES = 64
UPLOAD_BATCH_BYTES = 256 * 1024**2
UPLOAD_PARALLEL_BATCHES = 3

# Longest lifetime of a new album (DICOMweb) or personal API token.
TOKEN_MAX_LIFETIME = timedelta(days=365)

# Content-Security-Policy of the HTML pages (apps.core.csp): what they may load. Every script and stylesheet is Isengard's own
# (the libraries are vendored, apps/core/vendor.py). 'unsafe-inline' and 'unsafe-eval': the templates hold inline scripts and
# htmx evaluates hx-on and js: expressions; tightening them is a later step. No form-action: the OIDC authorization page redirects
# a POST to the application's redirect URI, which Chrome checks against form-action.
CSP_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
)
# Enforced: the browser blocks what the policy forbids. CSP_REPORT_ONLY=true is the way back without a new image, should a page
# break: the browser then only logs the violations in its console.
CSP_REPORT_ONLY = (os.getenv('CSP_REPORT_ONLY') or 'false').lower() in ('1', 'true', 'yes', 'on')
# No policy on the APIs: JSON and DICOM answers, and the Swagger pages with django-ninja's inline bootstrap.
CSP_EXEMPT_PREFIXES = ('/api/', '/dicomweb/', '/o/')
# Permissions-Policy of the HTML pages (apps.core.page_headers): the browser features no page uses, off for the page and for
# anything it would embed. Not the clipboard (the Copy buttons) nor fullscreen. Only names Chrome knows: it warns in the console
# about the others.
PERMISSIONS_POLICY = 'accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), midi=(), payment=(), usb=()'

# /.well-known/security.txt (apps.core.security_txt, RFC 9116): where to report a vulnerability found on this deployment, to the
# people who run it. SECURITY_CONTACT holds one or several URIs, comma-separated (mailto:security@example.org,
# https://example.org/security); an address without a scheme is taken as a mailto:. Empty: the file isn't served (404).
SECURITY_CONTACTS = [contact.strip() for contact in os.getenv('SECURITY_CONTACT', '').split(',') if contact.strip()]


# REST API v1 list endpoints are paginated (``limit``/``offset``); a page holds at most this many items.
NINJA_PAGINATION_PER_PAGE = 100
NINJA_PAGINATION_MAX_LIMIT = 1000

# OpenID Connect provider (django-oauth-toolkit, mounted at /o/): an application registered in the admin signs its users in
# through Isengard, and calls the REST API with the access token it gets, as that user. See docs/album-access-docs.md,
# *Applications signing in with Isengard*. The ID token signing key comes from the environment (dev.py, prod.py): without
# it, OIDC is off.
# django-oauth-toolkit's own Application model, set so that a foreign key to it (Token.issued_via) can be migrated.
OAUTH2_PROVIDER_APPLICATION_MODEL = 'oauth2_provider.Application'
OAUTH2_PROVIDER = {
    'OIDC_ENABLED': False,
    'OIDC_RSA_PRIVATE_KEY': '',
    'OAUTH2_VALIDATOR_CLASS': 'apps.core.oidc.OAuth2Validator',
    'SCOPES': {
        'openid': 'Sign in with Isengard',
        'profile': 'Your name and account id',
        'email': 'Your email address',
        # The REST API scopes of an access token (apps/api/auth.py). A personal token is not limited by scopes.
        'albums:read': 'See the projects, albums and studies you see',
        'albums:write': 'Create, change and duplicate albums and sub-albums, and copy series between your albums',
        'album-tokens:write': 'List, create and revoke the DICOMweb tokens of your albums',
        'album-members:write': 'Add, change and remove the members of your albums',
    },
    'DEFAULT_SCOPES': ['openid'],
    # As long as a session (SESSION_COOKIE_AGE): an application signs the user in again rather than refreshing the token.
    'ACCESS_TOKEN_EXPIRE_SECONDS': SESSION_COOKIE_AGE,
    'REFRESH_TOKEN_EXPIRE_SECONDS': SESSION_COOKIE_AGE,
    'PKCE_REQUIRED': True,
    'ALLOWED_REDIRECT_URI_SCHEMES': ['https'],
    # The RFC 9700 behaviors, ahead of django-oauth-toolkit 4.0: only the checksum of a token is stored, as for Isengard's own tokens.
    'COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT': True,
    'COMPLIANT_BCP_RFC9700_PASSWORD_GRANT': True,
    'COMPLIANT_BCP_RFC9700_PKCE_METHOD': True,
    'COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT': True,
    'COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS': True,
    'COMPLIANT_BCP_RFC9700_TOKEN_STORAGE': True,
}
