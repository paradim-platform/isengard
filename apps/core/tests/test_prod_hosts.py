"""Production settings read ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS from comma-separated environment variables; a wildcard origin
stops the start.

Each case imports config.settings.prod in a fresh process, with a controlled environment.
"""

import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

from apps.core.tests.test_logging import PROD_ENV

PROBE = """
import json

from django.conf import settings

print(json.dumps([settings.ALLOWED_HOSTS, settings.CSRF_TRUSTED_ORIGINS]))
"""


class TestProductionHosts(SimpleTestCase):
    def _run(self, **env_overrides) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if key not in ('ALLOWED_HOSTS', 'CSRF_TRUSTED_ORIGINS')}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod', **env_overrides)
        return subprocess.run([sys.executable, '-c', PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)

    def _hosts_and_origins(self, **env_overrides) -> list:
        result = self._run(**env_overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_comma_separated_values_are_split(self):
        hosts, origins = self._hosts_and_origins(ALLOWED_HOSTS='isengard.example.org, .example.org', CSRF_TRUSTED_ORIGINS='https://viewer.example.org,https://portal.example.com')

        self.assertEqual(hosts, ['isengard.example.org', '.example.org'])
        self.assertEqual(origins, ['https://viewer.example.org', 'https://portal.example.com'])

    def test_a_wildcard_origin_refuses_to_start(self):
        """https://*.example.org would trust every host of the domain, one a third party controls included (cookie tossing)."""
        result = self._run(CSRF_TRUSTED_ORIGINS='https://viewer.example.org,https://*.example.org')

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CSRF_TRUSTED_ORIGINS must name exact origins, no wildcard: https://*.example.org', result.stderr)

    def test_unset_variables_allow_any_host_and_no_other_origin(self):
        self.assertEqual(self._hosts_and_origins(), [['*'], []])

    def test_empty_variables_mean_the_defaults(self):
        """A deploy template renders a missing variable as an empty string: that must not reject every host."""
        self.assertEqual(self._hosts_and_origins(ALLOWED_HOSTS='', CSRF_TRUSTED_ORIGINS=''), [['*'], []])
