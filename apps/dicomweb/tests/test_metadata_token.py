"""A DICOMweb token with metadata read access (Token.can_read_metadata) reads QIDO-RS and the three WADO-RS .../metadata
resources only; its creator needs can_access_metadata (or can_download, which implies it) on the album."""

import hashlib
from datetime import timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.models.user_token import UserToken

User = get_user_model()

STUDY, SERIES, INSTANCE = '1.2.3', '1.2.3.4', '1.2.3.4.5'
# Not in the album: a read the token may make answers 404 (the scope is checked by the view), one it may not answers 403.
METADATA_READS = [
    ('dicomweb-studies', {}),
    ('qido-all-series', {}),
    ('qido-series', {'study_uid': STUDY}),
    ('qido-instances', {'study_uid': STUDY, 'series_uid': SERIES}),
    ('wado-study-metadata', {'study_uid': STUDY}),
    ('wado-series-metadata', {'study_uid': STUDY, 'series_uid': SERIES}),
    ('wado-instance-metadata', {'study_uid': STUDY, 'series_uid': SERIES, 'instance_uid': INSTANCE}),
]
OTHER_READS = [
    ('dicomweb-study', {'study_uid': STUDY}),
    ('wado-study-rendered', {'study_uid': STUDY}),
    ('wado-series', {'study_uid': STUDY, 'series_uid': SERIES}),
    ('wado-series-rendered', {'study_uid': STUDY, 'series_uid': SERIES}),
    ('wado-instance', {'study_uid': STUDY, 'series_uid': SERIES, 'instance_uid': INSTANCE}),
    ('wado-instance-rendered', {'study_uid': STUDY, 'series_uid': SERIES, 'instance_uid': INSTANCE}),
    ('wado-instance-frames', {'study_uid': STUDY, 'series_uid': SERIES, 'instance_uid': INSTANCE, 'frames': '1'}),
    ('dicomweb-frames-authorization', {'study_uid': STUDY, 'series_uid': SERIES}),
]


def _token(raw: str, album: Album, creator, **permissions) -> Token:
    return Token.objects.create(hash_token=hashlib.sha256(raw.encode()).hexdigest(), description=raw, album=album, created_by=creator, **permissions)


class MetadataTokenTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Project')
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=cls.project)
        cls.reader = User.objects.create_user(username='reader', password='x')
        cls.downloader = User.objects.create_user(username='downloader', password='x')
        cls.viewer = User.objects.create_user(username='viewer', password='x')
        for user in (cls.reader, cls.downloader, cls.viewer):
            ProjectMembership.objects.create(project=cls.project, user=user)
        cls.reader_membership = AlbumMembership.objects.create(album=cls.album, user=cls.reader, can_access_metadata=True, can_create_token=True)
        cls.downloader_membership = AlbumMembership.objects.create(album=cls.album, user=cls.downloader, can_download=True, can_create_token=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.viewer, can_create_token=True, can_upload=True)
        _token('metadata', cls.album, cls.reader, can_read_metadata=True)
        _token('metadata-of-a-downloader', cls.album, cls.downloader, can_read_metadata=True)
        _token('read', cls.album, cls.downloader, can_read=True)
        _token('write', cls.album, cls.viewer, can_write=True)

    def get(self, raw: str, name: str, kwargs: dict):
        return self.client.get(reverse(name, kwargs=kwargs), HTTP_AUTHORIZATION=f'Bearer {raw}', HTTP_ACCEPT='*/*')


class TestWhatAMetadataTokenReads(MetadataTokenTestCase):
    def test_it_reads_qido_rs_and_the_metadata_resources(self):
        for name, kwargs in METADATA_READS:
            with self.subTest(name):
                self.assertIn(self.get('metadata', name, kwargs).status_code, (HTTPStatus.NO_CONTENT, HTTPStatus.NOT_FOUND))

    def test_it_reads_nothing_else(self):
        for name, kwargs in OTHER_READS:
            with self.subTest(name):
                response = self.get('metadata', name, kwargs)

                self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
                self.assertIn('metadata read access', response.json()['reason'])

    def test_capabilities_need_no_token(self):
        self.assertEqual(self.client.get(reverse('dicomweb-capabilities')).status_code, HTTPStatus.OK)

    def test_a_read_token_reads_both(self):
        for name, kwargs in METADATA_READS + OTHER_READS:
            with self.subTest(name):
                self.assertNotIn(self.get('read', name, kwargs).status_code, (HTTPStatus.FORBIDDEN, HTTPStatus.UNAUTHORIZED))

    def test_no_other_http_method_skips_the_read_check(self):
        # TRACE is neither a read nor a write method: it is checked as a read all the same (the /studies and /studies/<uid>
        # dispatchers answer 405 before).
        for name, kwargs in OTHER_READS:
            with self.subTest(name):
                response = self.client.generic('TRACE', reverse(name, kwargs=kwargs), HTTP_AUTHORIZATION='Bearer metadata-of-a-downloader')

                self.assertIn(response.status_code, (HTTPStatus.FORBIDDEN, HTTPStatus.METHOD_NOT_ALLOWED))
        for name, kwargs in METADATA_READS:
            with self.subTest(name):
                response = self.client.generic('TRACE', reverse(name, kwargs=kwargs), HTTP_AUTHORIZATION='Bearer write')

                self.assertIn(response.status_code, (HTTPStatus.FORBIDDEN, HTTPStatus.METHOD_NOT_ALLOWED))

    def test_a_write_only_token_reads_no_metadata(self):
        for name, kwargs in METADATA_READS:
            with self.subTest(name):
                self.assertEqual(self.get('write', name, kwargs).status_code, HTTPStatus.FORBIDDEN)


class TestItsCreatorsAccess(MetadataTokenTestCase):
    def search(self, raw: str):
        return self.get(raw, 'dicomweb-studies', {})

    def test_it_works_while_its_creator_accesses_the_metadata(self):
        self.assertEqual(self.search('metadata').status_code, HTTPStatus.NO_CONTENT)
        self.assertEqual(self.search('metadata-of-a-downloader').status_code, HTTPStatus.NO_CONTENT)

    def test_it_stops_working_when_its_creator_loses_metadata_access(self):
        self.reader_membership.can_access_metadata = False
        self.reader_membership.save()

        self.assertEqual(self.search('metadata').status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_read_token_keeps_the_metadata_of_a_creator_who_only_accesses_them_now(self):
        self.downloader_membership.can_download = False
        self.downloader_membership.can_access_metadata = True
        self.downloader_membership.save()

        self.assertEqual(self.search('read').status_code, HTTPStatus.NO_CONTENT)
        self.assertEqual(self.get('read', 'dicomweb-study', {'study_uid': STUDY}).status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_sub_album_token_requires_metadata_access_on_the_parents(self):
        sub_album = Album.objects.create(name='Sub-album', category=Album.Category.ACQUISITION, project=self.project, parent=self.album)
        AlbumMembership.objects.create(album=sub_album, user=self.viewer, can_access_metadata=True)
        _token('sub-album-metadata', sub_album, self.viewer, can_read_metadata=True, reads_parent_albums=True)

        self.assertEqual(self.search('sub-album-metadata').status_code, HTTPStatus.UNAUTHORIZED)

        AlbumMembership.objects.filter(album=self.album, user=self.viewer).update(can_access_metadata=True)
        self.assertEqual(self.search('sub-album-metadata').status_code, HTTPStatus.NO_CONTENT)

    def test_a_sub_album_token_limited_to_its_album_needs_nothing_on_the_parents(self):
        sub_album = Album.objects.create(name='Sub-album', category=Album.Category.ACQUISITION, project=self.project, parent=self.album)
        AlbumMembership.objects.create(album=sub_album, user=self.viewer, can_access_metadata=True)
        _token('sub-album-only', sub_album, self.viewer, can_read_metadata=True)

        self.assertEqual(self.search('sub-album-only').status_code, HTTPStatus.NO_CONTENT)


class TestCreation(MetadataTokenTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.api_tokens = {}
        for user in (cls.reader, cls.viewer):
            raw = f'api-{user.username}'
            UserToken.objects.create(user=user, name='api', hash_token=hashlib.sha256(raw.encode()).hexdigest())
            cls.api_tokens[user] = raw

    def post(self, user, **permissions):
        self.client.force_login(user)
        data = {'description': 'Created in test', 'expiration_date': (timezone.now() + timedelta(days=7)).date().isoformat(), **permissions}
        return self.client.post(reverse('create_token', args=[self.album.album_id]), data)

    def post_api(self, user, **permissions):
        body = {'description': 'Created in test', 'expiration_date': (timezone.now() + timedelta(days=7)).isoformat(), **permissions}
        return self.client.post(f'/api/v1/albums/{self.album.album_id}/tokens/', data=body, content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {self.api_tokens[user]}')

    def test_a_member_who_accesses_the_metadata_creates_a_metadata_token(self):
        self.assertEqual(self.post(self.reader, can_read_metadata='on').status_code, HTTPStatus.OK)

        token = Token.objects.get(description='Created in test')
        self.assertEqual((token.can_read, token.can_read_metadata, token.can_write), (False, True, False))

    def test_a_member_without_metadata_access_cannot(self):
        response = self.post(self.viewer, can_read_metadata='on')

        self.assertContains(response, 'Metadata read access requires the Metadata access permission on this album.', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(Token.objects.filter(description='Created in test').exists())

    def test_a_sub_album_token_requires_metadata_access_on_the_parents(self):
        sub_album = Album.objects.create(name='Sub-album', category=Album.Category.ACQUISITION, project=self.project, parent=self.album)
        AlbumMembership.objects.create(album=sub_album, user=self.viewer, can_access_metadata=True, can_create_token=True)
        self.client.force_login(self.viewer)

        response = self.client.post(
            reverse('create_token', args=[sub_album.album_id]),
            {
                'description': 'Created in test',
                'expiration_date': (timezone.now() + timedelta(days=7)).date().isoformat(),
                'can_read_metadata': 'on',
                'reads_parent_albums': '1',
            },
        )

        self.assertContains(
            response, 'Reading the metadata of the parent albums through a token requires the Metadata access permission on them', status_code=HTTPStatus.BAD_REQUEST
        )

    def test_through_the_api(self):
        response = self.post_api(self.reader, can_read_metadata=True)

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual((response.json()['can_read'], response.json()['can_read_metadata']), (False, True))
        self.assertEqual(self.post_api(self.reader, can_read=True).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(self.post_api(self.viewer, can_read_metadata=True).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_the_page_offers_the_accesses_the_member_may_give(self):
        self.client.force_login(self.reader)

        html = self.client.get(reverse('create_token', args=[self.album.album_id])).content.decode()

        read = html[html.index('name="can_read"') - 200 : html.index('name="can_read"') + 400]
        metadata = html[html.index('name="can_read_metadata"') - 200 : html.index('name="can_read_metadata"') + 400]
        self.assertRegex(read, r'\sdisabled[\s>]')
        self.assertNotRegex(metadata, r'\sdisabled[\s>]')
        self.assertRegex(metadata, r'\schecked[\s>]')
        self.assertIn('Requires the Download permission on this album', html)

    def test_the_page_opens_with_read_access_for_a_downloader(self):
        self.client.force_login(self.downloader)

        html = self.client.get(reverse('create_token', args=[self.album.album_id])).content.decode()

        read = html[html.index('name="can_read"') : html.index('>', html.index('name="can_read"'))]
        self.assertRegex(read, r'\schecked')
        self.assertIn('QIDO-RS and the three WADO-RS metadata resources only', html)

    def test_the_token_list_shows_a_metadata_token(self):
        self.client.force_login(self.reader)

        self.assertContains(self.client.get(reverse('album_tokens', args=[self.album.album_id])), 'tiny-badge-amber')
