"""config.settings.prod_oidc: production signed in with the institution's own OpenID Connect provider instead of
Microsoft's. Everything but the sign-in is config.settings.prod's.

Each case imports the settings in a fresh process, with a controlled environment, as test_prod_settings does for config.settings.prod.
"""

import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

from apps.core.tests.test_logging import PROD_ENV

MODULE = 'config.settings.prod_oidc'

OIDC_ENV = {
    'DJANGO_SECRET_KEY': 'x',
    'OAUTH_SERVER_URL': 'https://sso.example.org/idp',
    'OAUTH_CLIENT_ID': 'isengard-client',
    'OAUTH_CLIENT_SECRET': 'a-secret',
    'ORTHANC_URL': 'http://orthanc.invalid',
    'ORTHANC_USERNAME': 'x',
    'ORTHANC_PASSWORD': 'x',
}

# The variables these settings read for the sign-in, cleared from the environment the tests run in.
SIGN_IN_VARIABLES = ('LOCAL_LOGIN', 'OAUTH_PROVIDER_NAME', 'OAUTH_SCOPES', 'OAUTH_FETCH_USERINFO', 'OAUTH_UID_CLAIM')


def _run(probe: str, module: str = MODULE, **env_overrides) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.startswith('OAUTH_') and key not in SIGN_IN_VARIABLES}
    env.update(OIDC_ENV, DJANGO_SETTINGS_MODULE=module)
    env.update(env_overrides)
    env = {key: value for key, value in env.items() if value is not None}
    return subprocess.run([sys.executable, '-c', probe], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)


LOGIN_PROBE = """
from django.conf import settings

apps = settings.INSTALLED_APPS
print(settings.SOCIALACCOUNT_ONLY, settings.ACCOUNT_LOCAL_SIGNUP, 'allauth.socialaccount.providers.openid_connect' in apps,
      'allauth.socialaccount.providers.microsoft' in apps)
print(settings.AUTHENTICATION_BACKENDS)
"""


class TestOidcLocalLogin(SimpleTestCase):
    """As in prod: LOCAL_LOGIN turns local passwords on and makes the SSO optional; off, the SSO is required."""

    def _lines(self, **env_overrides) -> list[str]:
        result = _run(LOGIN_PROBE, **env_overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_by_default_the_sso_is_the_only_way_in(self):
        lines = self._lines()

        self.assertEqual(lines[0], 'True False True False')
        self.assertEqual(lines[1], "['apps.core.auth_backends.SocialOnlyBackend']")

    def test_without_local_login_the_oauth_variables_are_required(self):
        for name in ('OAUTH_SERVER_URL', 'OAUTH_CLIENT_ID', 'OAUTH_CLIENT_SECRET'):
            with self.subTest(name):
                result = _run(LOGIN_PROBE, **{name: None})

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)

    def test_local_login_without_sso(self):
        lines = self._lines(LOCAL_LOGIN='true', OAUTH_SERVER_URL=None, OAUTH_CLIENT_ID=None, OAUTH_CLIENT_SECRET=None)

        self.assertEqual(lines[0], 'False False False False')
        self.assertIn("'django.contrib.auth.backends.ModelBackend'", lines[1])

    def test_local_login_with_sso(self):
        self.assertEqual(self._lines(LOCAL_LOGIN='true')[0], 'False False True False')


PROVIDER_PROBE = """
import json

import django
from django.conf import settings

django.setup()
provider = settings.SOCIALACCOUNT_PROVIDERS['openid_connect']
(app,) = provider['APPS']
print(json.dumps({**app, 'name': str(app['name'])}))
print(provider['OAUTH_PKCE_ENABLED'])
"""


class TestOidcProvider(SimpleTestCase):
    def _provider(self, **env_overrides) -> tuple[dict, str]:
        result = _run(PROVIDER_PROBE, **env_overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        app, pkce = result.stdout.splitlines()
        return json.loads(app), pkce

    def test_the_provider_comes_from_the_oauth_variables(self):
        app, pkce = self._provider()

        self.assertEqual(
            app,
            {
                'provider_id': 'sso',
                'name': "Your institution's account",
                'client_id': 'isengard-client',
                'secret': 'a-secret',
                'settings': {
                    'server_url': 'https://sso.example.org/idp',
                    'scope': ['openid', 'profile', 'email'],
                    'fetch_userinfo': False,
                    'uid_field': 'sub',
                },
            },
        )
        self.assertEqual(pkce, 'True')

    def test_the_optional_variables_override_the_defaults(self):
        app, _ = self._provider(OAUTH_PROVIDER_NAME='Example University', OAUTH_SCOPES='openid, profile email extra', OAUTH_FETCH_USERINFO='true', OAUTH_UID_CLAIM='upn')

        self.assertEqual(app['name'], 'Example University')
        self.assertEqual(
            app['settings'], {'server_url': 'https://sso.example.org/idp', 'scope': ['openid', 'profile', 'email', 'extra'], 'fetch_userinfo': True, 'uid_field': 'upn'}
        )

    def test_empty_optional_variables_mean_the_defaults(self):
        """A deploy template renders a missing variable as an empty string."""
        app, _ = self._provider(OAUTH_PROVIDER_NAME='', OAUTH_SCOPES='', OAUTH_FETCH_USERINFO='', OAUTH_UID_CLAIM='')

        self.assertEqual(app['name'], "Your institution's account")
        self.assertEqual(app['settings'], {'server_url': 'https://sso.example.org/idp', 'scope': ['openid', 'profile', 'email'], 'fetch_userinfo': False, 'uid_field': 'sub'})


SITE_PROBE = """
import django
from django.conf import settings
from django.urls import reverse
from django.utils import translation

django.setup()
print(reverse('openid_connect_callback', kwargs={'provider_id': 'sso'}))
(app,) = settings.SOCIALACCOUNT_PROVIDERS['openid_connect']['APPS']
for language in ('fr', 'de'):
    with translation.override(language):
        print(app['name'])
"""


class TestOidcSite(SimpleTestCase):
    def test_callback_url_and_translated_button(self):
        """The redirect URI to register at the provider; the button's default label is in the language of the page."""
        result = _run(SITE_PROBE)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['/accounts/oidc/sso/login/callback/', 'Compte de votre établissement', 'Konto Ihrer Einrichtung'])


DUMP_PROBE = """
import json

import django
from django.conf import settings
from django.utils.functional import Promise

django.setup()


def plain(value):
    if isinstance(value, Promise):
        return str(value)
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted(plain(item) for item in value)
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


print(json.dumps({name: plain(getattr(settings, name)) for name in dir(settings) if name.isupper()}))
"""

# What the two modules may set differently: the sign-in, and the module's own name.
SIGN_IN_SETTINGS = {'SETTINGS_MODULE', 'SOCIALACCOUNT_PROVIDERS', 'INSTALLED_APPS'}
PROVIDER_APPS = {'allauth.socialaccount.providers.microsoft', 'allauth.socialaccount.providers.openid_connect'}


class TestOidcIsProduction(SimpleTestCase):
    """prod_oidc copies prod.py, which it can't import (prod.py requires the Microsoft variables): a change to prod.py that isn't
    made to prod_oidc.py too fails here."""

    def _dump(self, module: str, **env_overrides) -> dict:
        result = _run(DUMP_PROBE, module=module, **{**PROD_ENV, **OIDC_ENV, **env_overrides})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _assert_same_but_the_sign_in(self, **env_overrides):
        prod, oidc = self._dump('config.settings.prod', **env_overrides), self._dump(MODULE, **env_overrides)

        self.assertEqual(sorted(set(prod) ^ set(oidc)), [])
        for name in sorted(set(prod) - SIGN_IN_SETTINGS):
            with self.subTest(name):
                self.assertEqual(oidc[name], prod[name])
        self.assertEqual([app for app in oidc['INSTALLED_APPS'] if app not in PROVIDER_APPS], [app for app in prod['INSTALLED_APPS'] if app not in PROVIDER_APPS])

    def test_everything_but_the_sign_in_is_prod(self):
        self._assert_same_but_the_sign_in()

    def test_with_local_login_too(self):
        self._assert_same_but_the_sign_in(LOCAL_LOGIN='true')

    def test_with_the_optional_production_variables(self):
        self._assert_same_but_the_sign_in(
            ALLOWED_HOSTS='isengard.example.org',
            CSRF_TRUSTED_ORIGINS='https://viewer.example.org',
            DEBUG='true',
            DATABASE_HOST='db.example.org',
            DATABASE_POOL_MAX_SIZE='4',
            OIDC_RSA_PRIVATE_KEY='LS0tLS1CRUdJTiBQUklWQVRFIEtFWS0tLS0tCk1JSUUKLS0tLS1FTkQgUFJJVkFURSBLRVktLS0tLQo=',
            ORTHANC_CA_BUNDLE_PATH='/ca/orthanc.crt',
            ORTHANC_VERIFY_SSL='false',
            ORTHANC_NGINX_FRAMES='true',
            THUMBNAILS_VIA_NGINX='false',
            SECURE_HSTS_SECONDS='31536000',
        )
