"""SEC-10 (#91): a deactivated user's personal tokens are refused. A personal token mints no personal token, and album
tokens only with ``can_create_token`` (see test_album_tokens)."""

from datetime import timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, Project
from apps.albums.models.user_token import UserToken

User = get_user_model()


class TestPersonalTokenSecurity(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='api_user', password='x')
        project = Project.objects.create(name='API Project')
        cls.album = Album.objects.create(name='API Album', category='acquisition', project=project)
        cls.album.stewards.add(cls.user)
        _, cls.raw = UserToken.create_token(cls.user, name='CI', expiration_date=timezone.now() + timedelta(days=30))

    def _auth(self) -> dict:
        return {'HTTP_AUTHORIZATION': f'Bearer {self.raw}'}

    def _deactivate_user(self):
        self.user.is_active = False
        self.user.save()

    def test_deactivated_user_token_returns_401(self):
        self._deactivate_user()

        for url in ('/api/v1/projects/', '/api/v1/albums/'):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, **self._auth()).status_code, HTTPStatus.UNAUTHORIZED)
