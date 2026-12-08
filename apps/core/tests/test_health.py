"""
Tests for the healthcheck endpoints, WITHOUT mocks: they hit the real Orthanc.
"""

import json
import time

from asgiref.sync import async_to_sync
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.core.services import orthanc

DATABASE_KEY = "Database(alias='default')"
UPTIME_PREFIX = 'Uptime(seconds='
ORTHANC_KEY = 'Orthanc()'


_DEAD_ORTHANC = {
    'ORTHANC_URL': 'http://localhost:9999',
    'ORTHANC_USERNAME': 'x',
    'ORTHANC_PASSWORD': 'x',
}


def _find(payload: dict, prefix: str) -> str:
    """Return the key of the check whose repr starts with the given prefix."""
    return next(key for key in payload if key.startswith(prefix))


def _uptime_seconds(payload: dict) -> float:
    """Extract the uptime value from the key "Uptime(seconds=12.3)"."""
    return float(_find(payload, UPTIME_PREFIX).removeprefix(UPTIME_PREFIX).rstrip(')'))


def _orthanc_is_up() -> bool:
    """Real ping against the real Orthanc; False if it is unreachable."""
    try:
        async_to_sync(orthanc.ping)()
        return True
    except Exception:  # noqa: BLE001 — unavailable = integration tests skipped.
        return False


class HealthWithRealOrthancTests(TestCase):
    """Requires a reachable Orthanc; skips itself otherwise."""

    def setUp(self):
        if not _orthanc_is_up():
            self.skipTest('Orthanc unreachable: tests against the real server skipped.')

    def test_everything_is_ok(self):
        response = self.client.get(reverse('health'), {'format': 'json'})

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload[DATABASE_KEY], 'OK')
        self.assertEqual(payload[ORTHANC_KEY], 'OK')


class OrthancDownTests(TestCase):
    """Orthanc outage reproduced with a real call to a closed port."""

    def test_orthanc_unreachable(self):
        with override_settings(ORTHANC=_DEAD_ORTHANC):
            response = self.client.get(reverse('health'), {'format': 'json'})
        self.assertEqual(response.status_code, 500)
        payload = json.loads(response.content)
        self.assertEqual(payload[DATABASE_KEY], 'OK')
        self.assertTrue(payload[ORTHANC_KEY].startswith('Unavailable:'))
        self.assertNotIn('http', payload[ORTHANC_KEY])


class UptimeTests(TestCase):
    """Uptime does not depend on Orthanc: no server needed."""

    def test_uptime_is_exposed_and_positive(self):
        payload = json.loads(self.client.get(reverse('health-live'), {'format': 'json'}).content)

        self.assertGreaterEqual(_uptime_seconds(payload), 0)

    def test_uptime_never_fails_the_liveness(self):
        payload = json.loads(self.client.get(reverse('health-live'), {'format': 'json'}).content)

        self.assertEqual(payload[_find(payload, UPTIME_PREFIX)], 'OK')

    def test_uptime_increases_between_two_calls(self):
        """The default_factory must be re-evaluated on every request, not frozen at import."""
        first = json.loads(self.client.get(reverse('health-live'), {'format': 'json'}).content)
        time.sleep(0.2)
        second = json.loads(self.client.get(reverse('health-live'), {'format': 'json'}).content)

        self.assertGreater(_uptime_seconds(second), _uptime_seconds(first))


class LivenessTests(TestCase):
    def test_liveness_stays_200_even_if_orthanc_is_down(self):
        """Liveness tests no dependency: it answers even with Orthanc down."""
        with override_settings(ORTHANC=_DEAD_ORTHANC):
            self.assertEqual(self.client.get(reverse('health-live')).status_code, 200)


class PublicOutputTests(TestCase):
    def test_health_does_not_reveal_the_host_or_the_orthanc_version(self):
        """The endpoints are public: they report OK or the failure, not the pod name, PID or Orthanc version."""
        with override_settings(ORTHANC=_DEAD_ORTHANC):
            payload = json.loads(self.client.get(reverse('health'), {'format': 'json'}).content)

        self.assertEqual({key.split('(')[0] for key in payload}, {'Uptime', 'Database', 'Orthanc'})
        self.assertIn(ORTHANC_KEY, payload)
