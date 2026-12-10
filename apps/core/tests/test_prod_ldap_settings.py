"""config.settings.prod_ldap: production signed in with the institution's LDAP directory instead of Microsoft's
SSO. Everything but the sign-in is config.settings.prod's.

Each case imports the settings in a fresh process, with a controlled environment, as test_prod_settings does for config.settings.prod.
"""

import json
import os
import subprocess
import sys
import tempfile

from django.conf import settings
from django.test import SimpleTestCase

from apps.core.tests.test_logging import PROD_ENV
from apps.core.tests.test_prod_oidc_settings import DUMP_PROBE

MODULE = 'config.settings.prod_ldap'
BACKEND = 'apps.core.ldap_auth.LdapBackend'

LDAP_ENV = {
    'DJANGO_SECRET_KEY': 'x',
    'LDAP_SERVER_URI': 'ldaps://dc1.example.org, ldaps://dc2.example.org:3269',
    'LDAP_USER_SEARCH_BASE': 'DC=example,DC=org',
    'LDAP_BIND_DN': 'CN=svc-isengard,OU=Services,DC=example,DC=org',
    'LDAP_BIND_PASSWORD': 'service-secret',
    'ORTHANC_URL': 'http://orthanc.invalid',
    'ORTHANC_USERNAME': 'x',
    'ORTHANC_PASSWORD': 'x',
}


def _run(probe: str, module: str = MODULE, **env_overrides) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.startswith(('LDAP_', 'OAUTH_')) and key != 'LOCAL_LOGIN'}
    env.update(LDAP_ENV, DJANGO_SETTINGS_MODULE=module)
    env.update(env_overrides)
    env = {key: value for key, value in env.items() if value is not None}
    return subprocess.run([sys.executable, '-c', probe], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)


LOGIN_PROBE = """
import json

from django.conf import settings

apps = [app for app in settings.INSTALLED_APPS if '.providers.' in app]
print(json.dumps([settings.SOCIALACCOUNT_ONLY, settings.ACCOUNT_LOCAL_SIGNUP, apps, settings.AUTHENTICATION_BACKENDS, getattr(settings, 'LDAP', None)]))
"""


class TestLdapLogin(SimpleTestCase):
    """As in prod: LOCAL_LOGIN turns local passwords on and makes the directory optional; off, the directory is required."""

    def _settings(self, **env_overrides) -> list:
        result = _run(LOGIN_PROBE, **env_overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _refused(self, **env_overrides) -> str:
        result = _run(LOGIN_PROBE, **env_overrides)
        self.assertNotEqual(result.returncode, 0)
        return result.stderr

    def test_by_default_the_directory_is_the_only_way_in(self):
        socialaccount_only, local_signup, providers, backends, ldap = self._settings()

        self.assertEqual((socialaccount_only, local_signup, providers, backends), (False, False, [], [BACKEND]))
        self.assertEqual(
            ldap,
            {
                'SERVER_URIS': ['ldaps://dc1.example.org', 'ldaps://dc2.example.org:3269'],
                'START_TLS': False,
                'CA_BUNDLE_PATH': None,
                'BIND_DN': 'CN=svc-isengard,OU=Services,DC=example,DC=org',
                'BIND_PASSWORD': 'service-secret',
                'USER_SEARCH_BASE': 'DC=example,DC=org',
                'USER_FILTER': '(&(objectCategory=person)(objectClass=user)(|(sAMAccountName={login})(userPrincipalName={login})(mail={login})))',
                'USERNAME_ATTRIBUTE': 'sAMAccountName',
                'REQUIRE_GROUP': '',
                'TIMEOUT': 10,
            },
        )

    def test_the_optional_variables(self):
        with tempfile.NamedTemporaryFile(suffix='.crt') as ca:
            ldap = self._settings(
                LDAP_SERVER_URI='ldap://dc1.example.org',
                LDAP_START_TLS='true',
                LDAP_CA_BUNDLE=ca.name,
                LDAP_USER_FILTER='(uid={login})',
                LDAP_USERNAME_ATTRIBUTE='uid',
                LDAP_REQUIRE_GROUP='CN=Isengard,OU=Groups,DC=example,DC=org',
            )[4]

        self.assertEqual(
            {key: ldap[key] for key in ('SERVER_URIS', 'START_TLS', 'CA_BUNDLE_PATH', 'USER_FILTER', 'USERNAME_ATTRIBUTE', 'REQUIRE_GROUP')},
            {
                'SERVER_URIS': ['ldap://dc1.example.org'],
                'START_TLS': True,
                'CA_BUNDLE_PATH': ca.name,
                'USER_FILTER': '(uid={login})',
                'USERNAME_ATTRIBUTE': 'uid',
                'REQUIRE_GROUP': 'CN=Isengard,OU=Groups,DC=example,DC=org',
            },
        )

    def test_empty_optional_variables_mean_the_defaults(self):
        """A deploy template renders a missing variable as an empty string."""
        empty = {name: '' for name in ('LDAP_START_TLS', 'LDAP_CA_BUNDLE', 'LDAP_USER_FILTER', 'LDAP_USERNAME_ATTRIBUTE', 'LDAP_REQUIRE_GROUP')}

        self.assertEqual(self._settings(**empty)[4], self._settings()[4])

    def test_without_local_login_the_directory_is_required(self):
        for name in ('LDAP_SERVER_URI', 'LDAP_USER_SEARCH_BASE'):
            with self.subTest(name):
                self.assertIn(name, self._refused(**{name: None}))

    def test_local_login_without_directory(self):
        socialaccount_only, _, providers, backends, ldap = self._settings(LOCAL_LOGIN='true', LDAP_SERVER_URI=None, LDAP_USER_SEARCH_BASE=None)

        self.assertEqual((socialaccount_only, providers, ldap), (False, [], None))
        self.assertEqual(backends, ['django.contrib.auth.backends.ModelBackend', 'allauth.account.auth_backends.AuthenticationBackend'])

    def test_local_login_with_directory(self):
        """Local passwords first, then the directory."""
        backends = self._settings(LOCAL_LOGIN='true')[3]

        self.assertEqual(backends, ['django.contrib.auth.backends.ModelBackend', 'allauth.account.auth_backends.AuthenticationBackend', BACKEND])


class TestLdapRefusals(SimpleTestCase):
    """Settings that would send passwords in clear, or never find a user, stop the start."""

    def _stderr(self, **env_overrides) -> str:
        result = _run(LOGIN_PROBE, **env_overrides)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        return result.stderr

    def test_plain_ldap_without_start_tls(self):
        self.assertIn(
            'ldap://dc1.example.org would send the passwords in clear: use ldaps://, or LDAP_START_TLS=true',
            self._stderr(LDAP_SERVER_URI='ldaps://dc2.example.org,ldap://dc1.example.org'),
        )

    def test_start_tls_on_ldaps(self):
        stderr = self._stderr(LDAP_SERVER_URI='ldaps://dc1.example.org', LDAP_START_TLS='true')

        self.assertIn('LDAP_START_TLS is for ldap:// servers, ldaps://dc1.example.org is already TLS', stderr)

    def test_another_scheme(self):
        self.assertIn('LDAP_SERVER_URI must start with ldaps:// or ldap://: dc1.example.org', self._stderr(LDAP_SERVER_URI='dc1.example.org'))

    def test_no_server(self):
        self.assertIn('LDAP_SERVER_URI names no server', self._stderr(LDAP_SERVER_URI=' , '))

    def test_a_filter_without_the_login(self):
        self.assertIn('LDAP_USER_FILTER must contain {login}', self._stderr(LDAP_USER_FILTER='(objectClass=user)'))

    def test_a_missing_ca_bundle(self):
        self.assertIn('LDAP_CA_BUNDLE: no file /ca/missing.crt', self._stderr(LDAP_CA_BUNDLE='/ca/missing.crt'))


# What the two modules may set differently: the sign-in, and the module's own name.
SIGN_IN_SETTINGS = {'SETTINGS_MODULE', 'SOCIALACCOUNT_PROVIDERS', 'INSTALLED_APPS', 'SOCIALACCOUNT_ONLY', 'AUTHENTICATION_BACKENDS', 'LDAP', 'LDAP_LOGIN'}


class TestLdapIsProduction(SimpleTestCase):
    """prod_ldap copies prod.py, which it can't import (prod.py requires the Microsoft variables): a change to prod.py that isn't
    made to prod_ldap.py too fails here."""

    def _dump(self, module: str, **env_overrides) -> dict:
        result = _run(DUMP_PROBE, module=module, **{**PROD_ENV, **env_overrides})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _assert_same_but_the_sign_in(self, **env_overrides):
        prod, ldap = self._dump('config.settings.prod', **env_overrides), self._dump(MODULE, **env_overrides)

        self.assertEqual(sorted((set(prod) ^ set(ldap)) - SIGN_IN_SETTINGS), [])
        for name in sorted(set(prod) - SIGN_IN_SETTINGS):
            with self.subTest(name):
                self.assertEqual(ldap[name], prod[name])
        self.assertEqual(ldap['INSTALLED_APPS'], [app for app in prod['INSTALLED_APPS'] if '.providers.' not in app])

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
