"""Production settings use a connection pool per worker, sized by DATABASE_POOL_MAX_SIZE (10 by default).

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

database = settings.DATABASES['default']
print(json.dumps([database['OPTIONS'], database.get('CONN_MAX_AGE', 0)]))
"""


class TestProductionDatabasePool(SimpleTestCase):
    def _options_and_max_age(self, **env_overrides) -> list:
        env = {key: value for key, value in os.environ.items() if key != 'DATABASE_POOL_MAX_SIZE'}
        env.update(PROD_ENV, DJANGO_SETTINGS_MODULE='config.settings.prod', **env_overrides)
        result = subprocess.run([sys.executable, '-c', PROBE], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=120)  # noqa: S603 (fixed argv)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_connections_come_from_a_pool_of_ten_by_default(self):
        options, conn_max_age = self._options_and_max_age()

        self.assertEqual(options, {'pool': {'min_size': 1, 'max_size': 10}})
        self.assertEqual(conn_max_age, 0)  # Django refuses persistent connections together with a pool

    def test_the_pool_size_comes_from_the_environment(self):
        options, _ = self._options_and_max_age(DATABASE_POOL_MAX_SIZE='25')

        self.assertEqual(options['pool']['max_size'], 25)
