"""Production settings take the secret key from DJANGO_SECRET_KEY, and refuse to start without it. Behind the TLS proxy, requests
count as HTTPS and the cookies are marked Secure, and the session and CSRF cookies carry the __Host- prefix. Answers to HTTPS
requests carry Strict-Transport-Security, and the Content-Security-Policy is enforced.

Each case imports config.settings.prod in a fresh process, with a controlled environment.
"""

import base64
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

from apps.core.tests.test_logging import PROD_ENV

PROBE = """
from django.conf import settings

print(settings.SECRET_KEY)
"""


class TestProductionSecretKey(SimpleTestCase):
    def _run(self, **env_overrides) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if key not in ('DJANGO_SECRET_KEY', 'SECRET_KEY')}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod')
        env.update(env_overrides)
        env = {key: value for key, value in env.items() if value is not None}
        return subprocess.run([sys.executable, '-c', PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)

    def test_the_secret_key_comes_from_django_secret_key(self):
        result = self._run(DJANGO_SECRET_KEY='a-production-key')

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'a-production-key')

    def test_production_settings_refuse_to_load_without_a_secret_key(self):
        result = self._run(DJANGO_SECRET_KEY=None, SECRET_KEY='the-old-variable-is-ignored')

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DJANGO_SECRET_KEY', result.stderr)


HTTPS_PROBE = """
import django
from django.conf import settings
from django.test import RequestFactory

django.setup()
factory = RequestFactory()
print(factory.get('/', HTTP_X_FORWARDED_PROTO='https').is_secure())
print(factory.get('/', HTTP_X_FORWARDED_PROTO='http').is_secure())
print(settings.SESSION_COOKIE_SECURE, settings.CSRF_COOKIE_SECURE)
"""


class TestProductionHttps(SimpleTestCase):
    def test_requests_forwarded_as_https_are_secure_and_cookies_are_https_only(self):
        env = {**os.environ, **PROD_ENV, 'DJANGO_SETTINGS_MODULE': 'config.settings.prod'}
        result = subprocess.run([sys.executable, '-c', HTTPS_PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split('\n')[:3], ['True', 'False', 'True True'])


COOKIES_PROBE = """
from django.conf import settings

print(settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME)
print(settings.SESSION_COOKIE_SECURE, settings.CSRF_COOKIE_SECURE)
print(settings.SESSION_COOKIE_DOMAIN, settings.CSRF_COOKIE_DOMAIN, settings.SESSION_COOKIE_PATH, settings.CSRF_COOKIE_PATH)
print(settings.CSRF_TRUSTED_ORIGINS)
"""


class TestProductionCookies(SimpleTestCase):
    """The __Host- prefix: a browser only keeps the cookie when it is Secure, has no Domain and Path=/, and only from this host."""

    def test_session_and_csrf_cookies_are_host_prefixed(self):
        env = {key: value for key, value in os.environ.items() if key != 'CSRF_TRUSTED_ORIGINS'}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod')
        result = subprocess.run([sys.executable, '-c', COOKIES_PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], '__Host-sessionid __Host-csrftoken')
        self.assertEqual(lines[1], 'True True')
        self.assertEqual(lines[2], 'None None / /')
        self.assertEqual(lines[3], '[]')

    def test_development_keeps_the_plain_names(self):
        """The prefix refuses plain HTTP, which development uses."""
        self.assertEqual((settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME), ('sessionid', 'csrftoken'))


OIDC_PROBE = """
from django.conf import settings

provider = settings.OAUTH2_PROVIDER
print(provider['OIDC_ENABLED'], provider['OIDC_RSA_PRIVATE_KEY'].splitlines()[0] if provider['OIDC_RSA_PRIVATE_KEY'] else '-')
"""


class TestProductionOidcKey(SimpleTestCase):
    """The ID token signing key comes from OIDC_RSA_PRIVATE_KEY, a PEM in base64; without it, the OpenID Connect provider is off."""

    def _run(self, **env_overrides) -> str:
        env = {key: value for key, value in os.environ.items() if key != 'OIDC_RSA_PRIVATE_KEY'}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod', **env_overrides)
        result = subprocess.run([sys.executable, '-c', OIDC_PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_the_key_is_decoded_from_base64(self):
        pem = '-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----\n'

        self.assertEqual(self._run(OIDC_RSA_PRIVATE_KEY=base64.b64encode(pem.encode()).decode()), 'True -----BEGIN PRIVATE KEY-----')

    def test_without_a_key_oidc_is_off(self):
        self.assertEqual(self._run(), 'False -')


LOGIN_PROBE = """
from django.conf import settings

print(settings.SOCIALACCOUNT_ONLY, settings.ACCOUNT_LOCAL_SIGNUP, 'allauth.socialaccount.providers.microsoft' in settings.INSTALLED_APPS)
print(settings.AUTHENTICATION_BACKENDS)
"""


class TestProductionLocalLogin(SimpleTestCase):
    """LOCAL_LOGIN turns local passwords on, and makes the Microsoft SSO optional; off, the SSO is required."""

    def _run(self, **env_overrides) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if key != 'LOCAL_LOGIN'}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod')
        env.update(env_overrides)
        env = {key: value for key, value in env.items() if value is not None}
        return subprocess.run([sys.executable, '-c', LOGIN_PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)

    def _lines(self, **env_overrides) -> list[str]:
        result = self._run(**env_overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_by_default_the_sso_is_the_only_way_in(self):
        lines = self._lines()

        self.assertEqual(lines[0], 'True False True')
        self.assertEqual(lines[1], "['apps.core.auth_backends.SocialOnlyBackend']")

    def test_without_local_login_the_oauth_variables_are_required(self):
        result = self._run(OAUTH_CLIENT_ID=None)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('OAUTH_CLIENT_ID', result.stderr)

    def test_local_login_without_sso(self):
        lines = self._lines(LOCAL_LOGIN='true', OAUTH_CLIENT_ID=None, OAUTH_CLIENT_SECRET=None, OAUTH_TENANT_ID=None)

        self.assertEqual(lines[0], 'False False False')
        self.assertIn("'django.contrib.auth.backends.ModelBackend'", lines[1])

    def test_local_login_with_sso(self):
        self.assertEqual(self._lines(LOCAL_LOGIN='true')[0], 'False False True')


BROWSER_PROBE = """
import django
from django.conf import settings
from django.http import HttpResponse
from django.middleware.security import SecurityMiddleware
from django.test import RequestFactory

django.setup()
factory = RequestFactory()
middleware = SecurityMiddleware(lambda request: HttpResponse())
for proto in ('https', 'http'):
    print(middleware(factory.get('/', HTTP_X_FORWARDED_PROTO=proto)).headers.get('Strict-Transport-Security'))
print(settings.CSP_REPORT_ONLY)
print(settings.SECURITY_CONTACTS)
"""


class TestProductionBrowserHardening(SimpleTestCase):
    """Strict-Transport-Security on the answers to HTTPS requests only, an hour unless SECURE_HSTS_SECONDS; the Content-Security-Policy
    enforced unless CSP_REPORT_ONLY; the contacts of security.txt from SECURITY_CONTACT."""

    VARIABLES = ('SECURE_HSTS_SECONDS', 'CSP_REPORT_ONLY', 'SECURITY_CONTACT')

    def _lines(self, **env_overrides) -> list[str]:
        env = {key: value for key, value in os.environ.items() if key not in self.VARIABLES}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod', **env_overrides)
        result = subprocess.run([sys.executable, '-c', BROWSER_PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_by_default(self):
        """An hour of HSTS, never over plain HTTP nor for the subdomains (other services); the policy enforced; no security.txt."""
        self.assertEqual(self._lines(), ['max-age=3600', 'None', 'False', '[]'])

    def test_hsts_lasts_what_the_deployment_says(self):
        self.assertEqual(self._lines(SECURE_HSTS_SECONDS='31536000')[:2], ['max-age=31536000', 'None'])

    def test_hsts_can_be_turned_off(self):
        self.assertEqual(self._lines(SECURE_HSTS_SECONDS='0')[:2], ['None', 'None'])

    def test_empty_variables_mean_the_defaults(self):
        """A deploy template renders a missing variable as an empty string."""
        self.assertEqual(self._lines(SECURE_HSTS_SECONDS='', CSP_REPORT_ONLY='', SECURITY_CONTACT=''), ['max-age=3600', 'None', 'False', '[]'])

    def test_report_only_is_the_way_back_for_the_content_security_policy(self):
        self.assertEqual(self._lines(CSP_REPORT_ONLY='true')[2], 'True')

    def test_the_security_contacts_are_comma_separated(self):
        lines = self._lines(SECURITY_CONTACT='mailto:security@example.org, https://example.org/security')

        self.assertEqual(lines[3], "['mailto:security@example.org', 'https://example.org/security']")
