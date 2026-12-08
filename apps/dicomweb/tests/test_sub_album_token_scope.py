"""The scope of a token of a sub-album (Token.reads_parent_albums): its album only, or its album and its parent albums.

A user who downloads from a sub-album but not from its parents creates a read token of the sub-album limited to it: the
token reads the sub-album's own series, never those of the parents, and needs nothing on them.
"""

import importlib
from datetime import timedelta
from http import HTTPStatus
from unittest.mock import AsyncMock, patch

from django.apps import apps as django_apps
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Token
from apps.albums.models.user_token import UserToken
from apps.albums.services.tokens import TokenRefused, create_album_token, read_access
from apps.core.models import Series
from apps.core.tests.orthanc_stubs import studies_found
from apps.dicomweb.tests.test_sub_album_scope import CT_UID, SEG_UID, STUDY_UID, SubAlbumTokenTestCase

ALBUM_ONLY_TOKEN = 'sub-album-only-token'


class TokenScopeTestCase(SubAlbumTokenTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # The researcher downloads from the algorithm album, not from the acquisition album, its parent, which they see.
        cls.seg = Series.objects.create(orthanc_id='orthanc-seg', uid=SEG_UID, modality='SEG', study=cls.study)
        cls.algorithm.series.add(cls.seg)
        cls.album_only = cls._token(ALBUM_ONLY_TOKEN, cls.researcher, can_read=True, reads_parent_albums=False)


class TestReadAccess(TokenScopeTestCase):
    async def test_a_user_who_downloads_from_the_sub_album_only_may_give_read_access_to_it_only(self):
        access = await read_access(self.researcher, self.algorithm)

        self.assertEqual((access.read, access.metadata, access.has_parents), (True, True, True))
        self.assertEqual((access.read_with_parents, access.metadata_with_parents), (False, False))

    async def test_a_user_who_downloads_from_the_parents_too_may_give_both_scopes(self):
        access = await read_access(self.curator, self.algorithm)

        self.assertTrue(access.read_with_parents and access.metadata_with_parents)

    async def test_a_root_album_has_no_scope_to_choose(self):
        access = await read_access(self.curator, self.acquisition)

        self.assertFalse(access.has_parents)

    async def test_metadata_on_the_parents_allows_a_metadata_token_over_them_but_not_a_read_one(self):
        await AlbumMembership.objects.filter(album=self.acquisition, user=self.researcher).aupdate(can_access_metadata=True)

        access = await read_access(self.researcher, self.algorithm)

        self.assertEqual((access.with_parents(True), access.with_parents(False)), (False, True))


class TestCreation(TokenScopeTestCase):
    def create(self, user, album=None, **fields):
        fields = {'description': 'pipeline', 'can_read': True, 'can_write': False, 'expiration_date': timezone.now() + timedelta(days=7)} | fields
        return create_album_token(user, album or self.algorithm, **fields)

    async def test_a_token_limited_to_the_sub_album_needs_download_on_it_only(self):
        token, _ = await self.create(self.researcher, reads_parent_albums=False)

        self.assertFalse(token.reads_parent_albums)

    async def test_a_token_over_the_parents_needs_download_on_them(self):
        with self.assertRaises(TokenRefused) as refused:
            await self.create(self.researcher, reads_parent_albums=True)

        self.assertEqual(refused.exception.field, 'reads_parent_albums')

    async def test_the_scope_is_stored_only_when_it_changes_something(self):
        root, _ = await self.create(self.curator, album=self.acquisition, reads_parent_albums=True)
        write_only, _ = await self.create(self.researcher, can_read=False, can_write=True, reads_parent_albums=True)
        over_parents, _ = await self.create(self.curator, reads_parent_albums=True)

        self.assertEqual((root.reads_parent_albums, write_only.reads_parent_albums, over_parents.reads_parent_albums), (False, False, True))

    async def test_parents_the_creator_does_not_see_give_a_token_of_the_album_only(self):
        await AlbumMembership.objects.filter(album=self.acquisition, user=self.researcher).adelete()

        token, _ = await self.create(self.researcher, reads_parent_albums=True)

        self.assertFalse(token.reads_parent_albums)


class TestReadingThroughATokenOfTheAlbumOnly(TokenScopeTestCase):
    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: {'MainDicomTags': {'StudyInstanceUID': STUDY_UID}}))
    def test_it_reads_the_sub_album_without_download_on_the_parent(self, _):
        response = self._get(reverse('dicomweb-studies'), token=ALBUM_ONLY_TOKEN)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        # The study is listed through the sub-album's own segmentation: the CT of the parent is not part of it.
        self.assertEqual(response.json()[0]['00080061']['Value'], ['SEG'])

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_the_series_of_the_parent_are_out_of_its_scope(self, series_of_study):
        series_of_study.return_value = [
            {'ID': 'orthanc-ct', 'MainDicomTags': {'SeriesInstanceUID': CT_UID}, 'Instances': ['i1']},
            {'ID': 'orthanc-seg', 'MainDicomTags': {'SeriesInstanceUID': SEG_UID}, 'Instances': ['i2']},
        ]

        response = self._get(reverse('qido-series', kwargs={'study_uid': STUDY_UID}), token=ALBUM_ONLY_TOKEN)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual([item['0020000E']['Value'] for item in response.json()], [[SEG_UID]])

    def test_an_inherited_series_is_refused(self):
        url = reverse('wado-series-metadata', kwargs={'study_uid': STUDY_UID, 'series_uid': CT_UID})

        self.assertEqual(self._get(url, token=ALBUM_ONLY_TOKEN).status_code, HTTPStatus.NOT_FOUND)

    def test_it_stops_once_its_creator_loses_download_on_the_sub_album(self):
        AlbumMembership.objects.filter(album=self.algorithm, user=self.researcher).update(can_download=False)

        self.assertEqual(self._get(reverse('dicomweb-studies'), token=ALBUM_ONLY_TOKEN).status_code, HTTPStatus.UNAUTHORIZED)


class TestStoringThroughATokenOfTheAlbumOnly(TokenScopeTestCase):
    def test_it_stores_into_a_study_of_the_parent_album(self):
        # A write only links to the album itself: limiting the reads leaves the studies it may store into as they were.
        from apps.dicomweb.tests.test_sub_album_scope import STORE_IN_ORTHANC, _multipart, _stored

        # The study is then held by the parent album only.
        self.algorithm.series.remove(self.seg)
        AlbumMembership.objects.filter(album=self.algorithm, user=self.researcher).update(can_upload=True)
        Token.objects.filter(pk=self.album_only.pk).update(can_write=True)
        new_uid = f'{SEG_UID}.9'
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=_stored('orthanc-seg-2')):
            response = self._stow(_multipart(new_uid, f'{new_uid}.1'), token=ALBUM_ONLY_TOKEN)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(list(Series.objects.get(uid=new_uid).album_set.all()), [self.algorithm])


class TestCreationPage(TokenScopeTestCase):
    def page(self, user, album=None):
        self.client.force_login(user)
        return self.client.get(reverse('create_token', args=[(album or self.algorithm).album_id]))

    def test_without_download_on_the_parents_the_page_opens_on_the_album_only(self):
        response = self.page(self.researcher)

        self.assertEqual(response.context['form']['reads_parent_albums'].value(), '0')
        self.assertContains(response, 'id="token-scope"')
        self.assertContains(response, 'data-read-with-parents=""')
        self.assertContains(response, 'This album and its parent albums')

    def test_with_download_on_the_parents_the_page_opens_on_both(self):
        response = self.page(self.curator)

        self.assertEqual(response.context['form']['reads_parent_albums'].value(), '1')
        self.assertContains(response, 'data-read-with-parents="1"')

    def test_a_root_album_offers_no_scope(self):
        AlbumMembership.objects.filter(album=self.acquisition, user=self.curator).update(can_create_token=True)

        response = self.page(self.curator, album=self.acquisition)

        self.assertEqual(response.status_code, HTTPStatus.OK)

        self.assertNotIn('reads_parent_albums', response.context['form'].fields)
        self.assertNotContains(response, 'id="token-scope"')

    def test_the_list_shows_the_scope_of_each_token(self):
        AlbumMembership.objects.filter(album=self.algorithm, user=self.curator).update(can_create_token=True)
        self.client.force_login(self.curator)

        response = self.client.get(reverse('album_tokens', args=[self.algorithm.album_id]))

        self.assertContains(response, 'This album only')
        self.assertContains(response, '+ parent albums')


class TestThroughTheApi(TokenScopeTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.personal = UserToken.create_token(cls.researcher, name='api')[1]

    def post(self, **fields):
        body = {'description': 'pipeline', 'can_read': True, 'expiration_date': (timezone.now() + timedelta(days=7)).isoformat()} | fields
        return self.client.post(f'/api/v1/albums/{self.algorithm.album_id}/tokens/', body, content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {self.personal}')

    def test_by_default_the_token_reads_the_parents_too_which_requires_download_on_them(self):
        response = self.post()

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertIn('limit the token to this album', response.json()['detail'])

    def test_a_token_of_the_album_only(self):
        response = self.post(reads_parent_albums=False)

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertFalse(response.json()['reads_parent_albums'])
        self.assertFalse(Token.objects.get(pk=response.json()['id']).reads_parent_albums)


class TestMigration(TestCase):
    """The tokens created before the scope choice keep reading what they read: the parent albums for a read token of a sub-album."""

    def test_existing_reading_tokens_of_sub_albums_keep_reading_the_parents(self):
        migration = importlib.import_module('apps.albums.migrations.0021_token_reads_parent_albums')
        from django.contrib.auth import get_user_model

        from apps.albums.models import Project

        user = get_user_model().objects.create_user(username='creator', password='x')
        project = Project.objects.create(name='Migration')
        root = Album.objects.create(name='Root', category='acquisition', project=project)
        sub_album = Album.objects.create(name='Sub', category='algorithm', project=project, parent=root)
        tokens = {
            name: Token.objects.create(hash_token=name * 8, description=name, album=album, created_by=user, **permissions)
            for name, album, permissions in (
                ('rootread', root, {'can_read': True}),
                ('subread1', sub_album, {'can_read': True}),
                ('submeta1', sub_album, {'can_read_metadata': True}),
                ('subwrite', sub_album, {'can_write': True}),
            )
        }

        migration.keep_reading_the_parent_albums(django_apps, None)

        self.assertEqual({name for name, token in tokens.items() if Token.objects.get(pk=token.pk).reads_parent_albums}, {'subread1', 'submeta1'})
