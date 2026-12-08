"""REST API v1: ``POST /api/v1/albums/{album_id}/duplicate/``, the album page's "Duplicate" button."""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.models.user_token import UserToken
from apps.api.tests.oauth import create_access_token, register_application
from apps.core.models import Series, Study

User = get_user_model()


class DuplicateApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Duplicate API')
        cls.ct = Album.objects.create(name='CT', category='acquisition', project=cls.project, public=True, description='Scans', license='CC0')
        cls.seg = Album.objects.create(name='SEG', category='algorithm', project=cls.project, parent=cls.ct, public=True)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=Project.objects.create(name='Elsewhere'))
        study = Study.objects.create(orthanc_id='study-dapi', uid='1.9')
        cls.ct_series = Series.objects.create(orthanc_id='series-dapi-ct', uid='1.9.1', modality='CT', study=study)
        cls.seg_series = Series.objects.create(orthanc_id='series-dapi-seg', uid='1.9.2', modality='SEG', study=study)
        cls.ct.series.add(cls.ct_series)
        cls.seg.series.add(cls.seg_series)

        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project.stewards.add(cls.steward)
        cls.album_steward = User.objects.create_user(username='album_steward', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        for user in (cls.album_steward, cls.member):
            ProjectMembership.objects.create(project=cls.project, user=user)
        cls.ct.stewards.add(cls.album_steward)
        cls.seg.stewards.add(cls.album_steward)
        AlbumMembership.objects.create(album=cls.ct, user=cls.member, **dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True))
        cls.raw = {user.username: UserToken.create_token(user, name='duplicate')[1] for user in (cls.steward, cls.album_steward, cls.member)}
        cls.application = register_application('job-manager')

    def duplicate(self, album: Album, raw: str, headers: dict | None = None, **payload):
        body = {'name': 'Copy'} | payload
        headers = {'Authorization': f'Bearer {raw}'} | (headers or {})
        return self.client.post(f'/api/v1/albums/{album.album_id}/duplicate/', body, content_type='application/json', headers=headers)

    def test_a_root_album_is_duplicated_without_its_rights(self):
        response = self.duplicate(self.ct, self.raw['steward'], name='CT v2')

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        body = response.json()
        self.assertEqual(body['parents'], [])
        self.assertEqual(body['series_count'], 1)
        album = body['album']
        self.assertEqual((album['name'], album['category'], album['description'], album['license']), ('CT v2', 'acquisition', 'Scans', 'CC0'))
        self.assertEqual((album['public'], album['parent_album_id'], album['series_count']), (False, None, 1))
        copy = Album.objects.get(album_id=album['album_id'])
        self.assertEqual(list(copy.stewards.all()), [self.steward])
        self.assertFalse(copy.memberships.exists())

    def test_lineage_copies_the_parents_with_default_english_names(self):
        response = self.duplicate(self.seg, self.raw['steward'], headers={'Accept-Language': 'fr'}, name='SEG v2', mode='lineage')

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        body = response.json()
        (parent,) = body['parents']
        self.assertEqual(parent['name'], 'CT (copy)')
        self.assertEqual(body['album']['parent_album_id'], parent['album_id'])
        self.assertEqual(body['series_count'], 2)

    def test_lineage_takes_the_given_parent_names(self):
        response = self.duplicate(self.seg, self.raw['steward'], name='SEG v2', mode='lineage', parent_names={self.ct.album_id: 'CT v2'})

        self.assertEqual([album['name'] for album in response.json()['parents']], ['CT v2'])

    def test_merged_and_album_modes(self):
        merged = self.duplicate(self.seg, self.raw['steward'], name='Merged', mode='merged').json()
        alone = self.duplicate(self.seg, self.raw['steward'], name='Alone', mode='album', category='human').json()

        self.assertEqual(set(Album.objects.get(album_id=merged['album']['album_id']).series.all()), {self.ct_series, self.seg_series})
        self.assertEqual(set(Album.objects.get(album_id=alone['album']['album_id']).series.all()), {self.seg_series})
        self.assertEqual(alone['album']['category'], 'human')

    def test_refusals(self):
        Album.objects.create(name='Taken', category='acquisition', project=self.project)
        snapshot = Album.objects.create(name='Snapshot', category='snapshot', project=self.project, frozen_at=timezone.now())
        for album, payload, status in (
            (self.ct, {'name': 'Taken'}, HTTPStatus.CONFLICT),
            (self.seg, {'name': 'New', 'mode': 'lineage', 'parent_names': {self.ct.album_id: 'Taken'}}, HTTPStatus.CONFLICT),
            (self.ct, {'name': 'New', 'mode': 'lineage'}, HTTPStatus.UNPROCESSABLE_ENTITY),
            (self.seg, {'name': 'New', 'mode': 'lineage', 'parent_names': {self.hidden.album_id: 'X'}}, HTTPStatus.UNPROCESSABLE_ENTITY),
            (self.ct, {'name': 'New', 'mode': 'everything'}, HTTPStatus.UNPROCESSABLE_ENTITY),
            (self.seg, {'name': 'New', 'mode': 'merged', 'parent_names': {self.ct.album_id: 'CT v2'}}, HTTPStatus.UNPROCESSABLE_ENTITY),
            (self.ct, {'name': 'New', 'category': 'snapshot'}, HTTPStatus.UNPROCESSABLE_ENTITY),
            (snapshot, {'name': 'New'}, HTTPStatus.UNPROCESSABLE_ENTITY),
        ):
            with self.subTest(album=album.name, payload=payload):
                self.assertEqual(self.duplicate(album, self.raw['steward'], **payload).status_code, status)
        self.assertFalse(Album.objects.filter(name='New').exists())

    def test_only_the_project_stewards_duplicate(self):
        for username in ('album_steward', 'member'):
            with self.subTest(username=username):
                self.assertEqual(self.duplicate(self.ct, self.raw[username]).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.duplicate(self.hidden, self.raw['steward']).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self.client.post(f'/api/v1/albums/{self.ct.album_id}/duplicate/', {'name': 'Copy'}, content_type='application/json').status_code, HTTPStatus.UNAUTHORIZED)
        self.assertFalse(Album.objects.filter(name='Copy').exists())

    def test_an_access_token_needs_albums_write(self):
        _, reader = create_access_token(self.steward, self.application, scope='albums:read')
        _, writer = create_access_token(self.steward, self.application, scope='albums:read albums:write')

        self.assertEqual(self.duplicate(self.ct, reader).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.duplicate(self.ct, writer).status_code, HTTPStatus.CREATED)
