"""PERF-5 (#117): a burst of requests with one token only writes its last_used once every few minutes."""

import hashlib
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, Token
from apps.albums.models.user_token import UserToken
from apps.core.services.token_usage import LAST_USED_INTERVAL

User = get_user_model()

DICOMWEB_TOKEN = 'perf-5-dicomweb-token'
BURST = 50


def _last_used_updates(queries, table: str) -> list[str]:
    return [q['sql'] for q in queries if q['sql'].startswith(f'UPDATE "{table}"') and 'last_used' in q['sql']]


class TestDicomwebTokenLastUsed(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Perf Project')
        cls.album = Album.objects.create(name='Perf Album', category='acquisition', project=project)
        creator = User.objects.create_user(username='perf_creator', password='x')
        AlbumMembership.objects.create(album=cls.album, user=creator, can_create_token=True, can_download=True)
        cls.token = Token.objects.create(
            hash_token=hashlib.sha256(DICOMWEB_TOKEN.encode()).hexdigest(),
            description='perf',
            album=cls.album,
            created_by=creator,
            can_read=True,
        )

    def _burst(self, count: int = BURST) -> list[str]:
        # QIDO on an album without studies answers from the database alone: Orthanc is never called.
        with CaptureQueriesContext(connection) as ctx:
            for _ in range(count):
                response = self.client.get(reverse('dicomweb-studies'), HTTP_AUTHORIZATION=f'Bearer {DICOMWEB_TOKEN}', HTTP_ACCEPT='application/dicom+json')
                self.assertEqual(response.status_code, 204)
        return _last_used_updates(ctx.captured_queries, Token._meta.db_table)

    def test_burst_writes_last_used_once(self):
        self.assertEqual(len(self._burst()), 1)
        self.token.refresh_from_db()
        self.assertIsNotNone(self.token.last_used)

    def test_recent_last_used_is_not_rewritten(self):
        recent = timezone.now() - timedelta(minutes=1)
        Token.objects.filter(pk=self.token.pk).update(last_used=recent)

        self.assertEqual(self._burst(5), [])
        self.token.refresh_from_db()
        self.assertEqual(self.token.last_used, recent)

    def test_stale_last_used_is_refreshed(self):
        stale = timezone.now() - LAST_USED_INTERVAL - timedelta(seconds=1)
        Token.objects.filter(pk=self.token.pk).update(last_used=stale)

        self.assertEqual(len(self._burst(5)), 1)
        self.token.refresh_from_db()
        self.assertGreater(self.token.last_used, stale)


class TestUserTokenLastUsed(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='perf_api_user', password='x')
        cls.user_token, cls.raw = UserToken.create_token(cls.user, name='CI', expiration_date=timezone.now() + timedelta(days=30))

    def _burst(self, url: str) -> list[str]:
        with CaptureQueriesContext(connection) as ctx:
            for _ in range(BURST):
                self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION=f'Bearer {self.raw}').status_code, 200)
        return _last_used_updates(ctx.captured_queries, UserToken._meta.db_table)

    def test_burst_writes_last_used_once(self):
        self.assertEqual(len(self._burst('/api/v1/projects/')), 1)
        self.user_token.refresh_from_db()
        self.assertIsNotNone(self.user_token.last_used)

    def test_burst_writes_last_used_once_where_authentication_is_optional(self):
        self.assertEqual(len(self._burst('/api/v1/albums/')), 1)
