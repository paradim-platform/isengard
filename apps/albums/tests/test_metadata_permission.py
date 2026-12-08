"""can_access_metadata, the album permission of the DICOM metadata, implied by can_download; and a read token, which retrieves
whole studies, requires can_download on the album."""

import hashlib
import re
from datetime import timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.models.user_token import UserToken
from apps.albums.services.access import albums_where, has_album_permission, permission_flags
from apps.albums.tests.settings_data import album_settings_data

User = get_user_model()

METADATA = AlbumMembership.Permissions.CAN_ACCESS_METADATA


class MetadataPermissionTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.downloader = User.objects.create_user(username='downloader', password='x')
        cls.reader = User.objects.create_user(username='reader', password='x')
        cls.viewer = User.objects.create_user(username='viewer', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        for user in (cls.downloader, cls.reader, cls.viewer):
            ProjectMembership.objects.create(project=cls.project, user=user)
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=cls.project)
        cls.downloader_membership = AlbumMembership.objects.create(album=cls.album, user=cls.downloader, can_download=True, can_create_token=True)
        cls.reader_membership = AlbumMembership.objects.create(album=cls.album, user=cls.reader, can_access_metadata=True, can_create_token=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.viewer, can_create_token=True)


class TestImpliedByDownload(MetadataPermissionTestCase):
    async def test_download_implies_metadata_access(self):
        self.assertTrue(await has_album_permission(self.downloader, self.album, METADATA))
        self.assertTrue(await has_album_permission(self.reader, self.album, METADATA))
        self.assertFalse(await has_album_permission(self.viewer, self.album, METADATA))
        self.assertFalse(await has_album_permission(self.reader, self.album, AlbumMembership.Permissions.CAN_DOWNLOAD))

    async def test_an_administrator_holds_it(self):
        self.assertTrue((await permission_flags(self.steward, self.album))[METADATA])

    async def test_through_a_group_too(self):
        group = await Group.objects.acreate(name='downloaders')
        await self.viewer.groups.aadd(group)
        await AlbumMembership.objects.acreate(album=self.album, group=group, can_download=True)

        self.assertTrue(await has_album_permission(self.viewer, self.album, METADATA))

    def test_albums_where_counts_the_implied_permission(self):
        other = Album.objects.create(name='Other', category=Album.Category.ACQUISITION, project=self.project)
        AlbumMembership.objects.create(album=other, user=self.downloader)

        self.assertEqual(list(albums_where(self.downloader, METADATA)), [self.album])
        self.assertEqual(list(albums_where(self.viewer, METADATA)), [])

    async def test_the_own_value_counts_again_once_download_is_revoked(self):
        self.downloader_membership.can_download = False
        await self.downloader_membership.asave()

        self.assertFalse(await has_album_permission(self.downloader, self.album, METADATA))


class TestAccessTable(MetadataPermissionTestCase):
    url = property(lambda self: reverse('edit_album', args=[self.album.album_id]))

    def _metadata_box(self, html: str, user) -> str:
        start = html.index(f'name="can_access_metadata" value="{user.pk}"')
        return html[html.rindex('<input', 0, start) : html.index('>', start)]

    def test_the_box_is_checked_and_locked_while_download_is_checked(self):
        self.client.force_login(self.steward)

        html = self.client.get(self.url).content.decode()

        box = self._metadata_box(html, self.downloader)
        self.assertIn('data-implied-by="can_download"', box)
        self.assertRegex(box, r'\schecked\s')
        self.assertRegex(box, r'\sdisabled\s')
        self.assertIn('title="Included in Download"', box)
        reader_box = self._metadata_box(html, self.reader)
        self.assertRegex(reader_box, r'\schecked\s')
        self.assertIsNone(re.search(r'\sdisabled\s', reader_box))

    def test_saving_with_download_keeps_the_own_value(self):
        # The locked box is not submitted: the own value, True here, is kept.
        AlbumMembership.objects.filter(pk=self.downloader_membership.pk).update(can_access_metadata=True)
        self.client.force_login(self.steward)

        response = self.client.post(self.url, album_settings_data(self.album, permissions={self.downloader: ['can_download', 'can_create_token']}))

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.downloader_membership.refresh_from_db()
        self.assertEqual((self.downloader_membership.can_download, self.downloader_membership.can_access_metadata), (True, True))

    def test_a_group_row_keeps_its_own_value_too(self):
        group = Group.objects.create(name='downloaders')
        membership = AlbumMembership.objects.create(album=self.album, group=group, can_download=True, can_access_metadata=True)
        self.client.force_login(self.steward)
        data = album_settings_data(self.album)
        data['group_can_access_metadata'] = []

        self.assertEqual(self.client.post(self.url, data).status_code, HTTPStatus.FOUND)

        membership.refresh_from_db()
        self.assertEqual((membership.can_download, membership.can_access_metadata), (True, True))

    def test_a_page_shown_again_after_an_error_keeps_the_own_value(self):
        AlbumMembership.objects.filter(pk=self.downloader_membership.pk).update(can_access_metadata=True)
        stranger = User.objects.create_user(username='stranger', password='x')  # not a member of the project: refused
        self.client.force_login(self.steward)
        data = album_settings_data(self.album, permissions={self.downloader: ['can_download', 'can_create_token']})
        data['members'] = [*data['members'], stranger.pk]

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertIn('data-own-checked="1"', self._metadata_box(response.content.decode(), self.downloader))

    def test_unchecking_download_leaves_the_box_as_submitted(self):
        self.client.force_login(self.steward)

        self.client.post(self.url, album_settings_data(self.album, permissions={self.downloader: ['can_access_metadata']}))

        self.downloader_membership.refresh_from_db()
        self.assertEqual((self.downloader_membership.can_download, self.downloader_membership.can_access_metadata), (False, True))

    def test_the_column_is_offered(self):
        self.client.force_login(self.steward)

        self.assertContains(self.client.get(self.url), 'Metadata access')


class TestMembersApi(MetadataPermissionTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.raw = 'metadata-permission-api'
        UserToken.objects.create(user=cls.steward, name='api', hash_token=hashlib.sha256(cls.raw.encode()).hexdigest())

    def _change(self, user, **body):
        return self.client.patch(
            f'/api/v1/albums/{self.album.album_id}/members/{user.pk}/',
            data=body,
            content_type='application/json',
            HTTP_AUTHORIZATION=f'Bearer {self.raw}',
        )

    def test_metadata_access_is_listed_with_download(self):
        response = self.client.get(f'/api/v1/albums/{self.album.album_id}/members/', HTTP_AUTHORIZATION=f'Bearer {self.raw}')

        rows = {row['user']['username']: row['permissions'] for row in response.json() if row['user']}
        self.assertEqual(rows['downloader'], ['can_download', 'can_access_metadata', 'can_create_token'])
        self.assertEqual(rows['reader'], ['can_access_metadata', 'can_create_token'])

    def test_revoking_it_while_download_is_kept_is_refused(self):
        response = self._change(self.downloader, revoke=['can_access_metadata'])

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertIn('can_download', response.json()['detail'])

    def test_revoking_both_is_accepted(self):
        response = self._change(self.downloader, revoke=['can_download', 'can_access_metadata'])

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()['permissions'], ['can_create_token'])

    def test_granting_download_then_revoking_it_leaves_the_own_value(self):
        self._change(self.viewer, grant=['can_download'])
        response = self._change(self.viewer, revoke=['can_download'])

        self.assertEqual(response.json()['permissions'], ['can_create_token'])


class TestReadTokenRequiresDownload(MetadataPermissionTestCase):
    def _post(self, user, **permissions):
        self.client.force_login(user)
        data = {'description': 'Created in test', 'expiration_date': (timezone.now() + timedelta(days=7)).date().isoformat(), **permissions}
        return self.client.post(reverse('create_token', args=[self.album.album_id]), data)

    def test_a_member_without_download_cannot_create_a_read_token(self):
        for user in (self.viewer, self.reader):
            with self.subTest(user=user.username):
                response = self._post(user, can_read='on')

                self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
                self.assertContains(response, 'Read access requires the Download permission on this album.', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(Token.objects.exists())

    def test_a_member_with_download_creates_one(self):
        self.assertEqual(self._post(self.downloader, can_read='on').status_code, HTTPStatus.OK)

        self.assertTrue(Token.objects.get().can_read)

    def test_a_read_token_stops_working_when_its_creator_loses_download(self):
        raw = 'read-token-download'
        Token.objects.create(hash_token=hashlib.sha256(raw.encode()).hexdigest(), description='t', album=self.album, created_by=self.downloader, can_read=True)

        def search():
            return self.client.get(reverse('dicomweb-studies'), HTTP_AUTHORIZATION=f'Bearer {raw}', HTTP_ACCEPT='application/dicom+json')

        self.assertEqual(search().status_code, HTTPStatus.NO_CONTENT)  # an album without studies: answered from the database
        self.downloader_membership.can_download = False
        self.downloader_membership.save()
        self.assertEqual(search().status_code, HTTPStatus.UNAUTHORIZED)
