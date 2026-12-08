"""Album tokens of a frozen album: read only, since no one may add series to it."""

import hashlib
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from apps.albums.models import Album, Project, Token
from apps.albums.services.tokens import TokenRefused, create_album_token

User = get_user_model()

WRITE_TOKEN = 'frozen-write-token'


class FrozenAlbumTokenTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(username='admin', password='x')
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Frozen tokens')
        cls.frozen = Album.objects.create(name='Frozen', category='snapshot', project=project, frozen_at=timezone.now())
        cls.frozen.stewards.add(cls.steward)
        cls.live = Album.objects.create(name='Live', category='acquisition', project=project)

    def _create(self, user, **permissions):
        return create_album_token(user, self.frozen, description='t', expiration_date=timezone.now() + timedelta(days=7), **permissions)

    async def test_write_token_on_frozen_album_is_refused(self):
        for user in (self.superuser, self.steward):
            with self.subTest(user=user.username), self.assertRaises(TokenRefused) as refused:
                await self._create(user, can_read=True, can_write=True)
            self.assertEqual(refused.exception.field, 'can_write')
        self.assertFalse(await Token.objects.filter(album=self.frozen).aexists())

    async def test_read_token_on_frozen_album_is_created(self):
        token, _ = await self._create(self.steward, can_read=True, can_write=False)
        self.assertTrue(token.can_read)

    def test_token_form_offers_no_write_access(self):
        self.client.force_login(self.steward)
        with override('en'):
            response = self.client.get(reverse('create_token', args=[self.frozen.album_id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="can_write"')
        self.assertContains(response, 'name="can_read"')

    def _stow(self, album: Album, raw_token: str):
        Token.objects.create(
            hash_token=hashlib.sha256(raw_token.encode()).hexdigest(),
            description='w',
            created_by=self.superuser,
            album=album,
            can_read=True,
            can_write=True,
        )
        return self.client.post(
            reverse('dicomweb-studies'),
            data=b'--STOWBOUNDARY--\r\n',
            content_type='multipart/related; type="application/dicom"; boundary=STOWBOUNDARY',
            HTTP_AUTHORIZATION=f'Bearer {raw_token}',
        )

    def test_stow_to_frozen_album_is_refused(self):
        """A write token in the database (e.g. created by the admin): its creator cannot upload, so the token does not
        authenticate a write (401, as for a creator who lost their access: apps.dicomweb.auth)."""
        self.assertEqual(self._stow(self.frozen, WRITE_TOKEN).status_code, 401)

    def test_stow_to_live_album_passes_authentication(self):
        """The same token on a live album gets past authentication, to the body validation (400: no instance)."""
        self.assertEqual(self._stow(self.live, 'live-write-token').status_code, 400)
