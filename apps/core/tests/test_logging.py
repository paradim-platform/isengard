"""OPS-1 (#89): every settings module loads the logging configuration, at the level set by LOG_LEVEL.

Logging is configured once per process, by django.setup(): each case starts a fresh process that logs one probe per
level, and checks what reaches its stderr.
"""

import os
import re
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

PROBE = """
import logging

import django

django.setup()
for name in ('apps.albums.views.albums.delete', 'apps.api.v1.albums', 'httpx'):
    logger = logging.getLogger(name)
    for level in ('debug', 'info', 'warning'):
        getattr(logger, level)(f'probe {name} {level}')
"""

# What config.settings.prod requires at import time, besides LOG_LEVEL.
PROD_ENV = {
    'DJANGO_SECRET_KEY': 'x',
    'OAUTH_CLIENT_ID': 'x',
    'OAUTH_CLIENT_SECRET': 'x',
    'OAUTH_TENANT_ID': 'x',
    'ORTHANC_URL': 'http://orthanc.invalid',
    'ORTHANC_USERNAME': 'x',
    'ORTHANC_PASSWORD': 'x',
}

DELETE_VIEW = 'apps.albums.views.albums.delete'
API = 'apps.api.v1.albums'


def _formatted(name: str, level: str) -> re.Pattern:
    """The probe line, in the configured format: '{asctime} - {name} - {levelname} - {message}'."""
    return re.compile(
        rf'^\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}},\d{{3}} - {re.escape(name)} - {level.upper()} - probe {re.escape(name)} {level}$',
        re.MULTILINE,
    )


class TestLoggingConfiguration(SimpleTestCase):
    def _stderr(self, settings_module: str = 'config.settings.dev', log_level: str | None = None, **extra_env) -> str:
        env = {key: value for key, value in os.environ.items() if key != 'LOG_LEVEL'}
        env.update(DJANGO_SETTINGS_MODULE=settings_module, **extra_env)
        if log_level is not None:
            env['LOG_LEVEL'] = log_level
        result = subprocess.run([sys.executable, '-c', PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stderr

    def test_application_info_logs_are_emitted_in_the_configured_format(self):
        stderr = self._stderr()

        self.assertRegex(stderr, _formatted(DELETE_VIEW, 'info'))
        self.assertRegex(stderr, _formatted(API, 'info'))
        self.assertNotIn(f'probe {DELETE_VIEW} debug', stderr)

    def test_production_settings_load_the_logging_configuration(self):
        stderr = self._stderr('config.settings.prod', **PROD_ENV)

        self.assertRegex(stderr, _formatted(DELETE_VIEW, 'info'))

    def test_log_level_from_the_environment_sets_the_effective_level(self):
        stderr = self._stderr(log_level='WARNING')

        self.assertNotIn(f'probe {DELETE_VIEW} info', stderr)
        self.assertRegex(stderr, _formatted(DELETE_VIEW, 'warning'))

    def test_log_level_is_case_insensitive(self):
        stderr = self._stderr(log_level='debug')

        self.assertRegex(stderr, _formatted(DELETE_VIEW, 'debug'))

    def test_unknown_log_level_falls_back_to_info_instead_of_failing_at_startup(self):
        stderr = self._stderr(log_level='verbose')

        self.assertRegex(stderr, _formatted(DELETE_VIEW, 'info'))
        self.assertNotIn(f'probe {DELETE_VIEW} debug', stderr)
        self.assertIn("LOG_LEVEL='verbose'", stderr)  # the misconfiguration is reported, not silently ignored

    def test_httpx_request_logs_are_kept_out(self):
        """httpx logs every request to Orthanc at INFO."""
        stderr = self._stderr()

        self.assertNotIn('probe httpx info', stderr)
        self.assertRegex(stderr, _formatted('httpx', 'warning'))
