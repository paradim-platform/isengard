"""Development settings for local work with SQLite and browser reload."""

# ruff: noqa: E402, F401, F403, F405
import base64
import os
import sys
import tempfile
from pathlib import Path

import environ
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

BASE_DIR = Path(__file__).resolve().parent.parent.parent
# Before base: LOG_LEVEL (config/logging.py) and the ORTHANC_* read below may come from dev.env.
env = environ.Env()
environ.Env.read_env(BASE_DIR / 'dev.env')

from .base import *

DEBUG = True
ALLOWED_HOSTS = []

SECRET_KEY = 'django-insecure-#4adwuj&!lroa=gggo^1b&!+_8t@u0(b9@@dkk8sxla6a=6x0m'  # noqa: S105 (development only, see #88)

# Add django_browser_reload app and middleware
INSTALLED_APPS += ['django_browser_reload']
MIDDLEWARE += ['django_browser_reload.middleware.BrowserReloadMiddleware']
STORAGES['staticfiles']['BACKEND'] = 'django.contrib.staticfiles.storage.StaticFilesStorage'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

TIME_ZONE = 'America/Toronto'

# Tests only: PBKDF2's million rounds made every create_user cost ~0.4 s, 90 % of the suite's run time.
# The parallel runner's workers get the parent's argv, so they hash with MD5 too.
if sys.argv[1:2] == ['test']:
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
    # A thumbnail kept on disk would answer for the Orthanc of another test, or of a previous run: a directory of this process only.
    # No background rendering after the uploads of the tests: it would outlive the test, and call Orthanc (the tests turn it on).
    THUMBNAILS = {**THUMBNAILS, 'DIR': Path(tempfile.mkdtemp(prefix='isengard-thumbnails-test-')), 'PREGENERATE': False}

# OpenID Connect provider: the ID token signing key of OIDC_RSA_PRIVATE_KEY (a PEM in base64, as in prod), else a new key
# at each start, enough for local sign-ins (an application reads the keys again at each sign-in).
OAUTH2_PROVIDER['OIDC_ENABLED'] = True
if os.environ.get('OIDC_RSA_PRIVATE_KEY'):
    OAUTH2_PROVIDER['OIDC_RSA_PRIVATE_KEY'] = base64.b64decode(os.environ['OIDC_RSA_PRIVATE_KEY']).decode()
else:
    OAUTH2_PROVIDER['OIDC_RSA_PRIVATE_KEY'] = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        .decode()
    )
# A local application (job-manager on http://localhost:8000) has an http redirect URI.
OAUTH2_PROVIDER['ALLOWED_REDIRECT_URI_SCHEMES'] = ['http', 'https']

ORTHANC = {
    'ORTHANC_URL': os.environ['ORTHANC_URL'],
    'ORTHANC_USERNAME': os.environ['ORTHANC_USERNAME'],
    'ORTHANC_PASSWORD': os.environ['ORTHANC_PASSWORD'],
    # TLS verification of the Orthanc connection: a CA bundle for a private PKI, or off (local development only).
    'CA_BUNDLE_PATH': os.environ.get('ORTHANC_CA_BUNDLE_PATH') or None,
    'VERIFY_SSL': os.environ.get('ORTHANC_VERIFY_SSL', 'true').lower() not in ('false', '0', 'no'),
}
