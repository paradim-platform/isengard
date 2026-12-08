"""REST API v1: creating a sub-album (``POST /api/v1/albums/{album_id}/sub-albums/``), e.g. for an algorithm's results."""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.models.user_token import UserToken
from apps.api.tests.oauth import create_access_token, register_application
from apps.core.models import Series, Study

User = get_user_model()


class SubAlbumApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Sub-album Project')
        cls.album = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.study = Study.objects.create(orthanc_id='study-sub', uid='1.2.840.1', patient_id='P1')
        cls.series = Series.objects.create(orthanc_id='series-sub', uid='1.2.840.1.1', modality='CT', study=cls.study)
        cls.album.series.add(cls.series)

        cls.alice = User.objects.create_user(username='alice', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.admin = User.objects.create_superuser(username='root', password='x')
        for user in (cls.alice, cls.member):
            ProjectMembership.objects.create(project=cls.project, user=user)
        AlbumMembership.objects.create(album=cls.album, user=cls.alice, can_create_subalbum=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.member, can_upload=True)

        _, cls.alice_raw = UserToken.create_token(cls.alice, name='alice')
        _, cls.member_raw = UserToken.create_token(cls.member, name='member')
        _, cls.outsider_raw = UserToken.create_token(cls.outsider, name='outsider')
        _, cls.admin_raw = UserToken.create_token(cls.admin, name='root')

        cls.application = register_application('job-manager')

    @staticmethod
    def auth(raw: str) -> dict:
        return {'HTTP_AUTHORIZATION': f'Bearer {raw}'}

    def create(self, headers: dict, album: Album | None = None, **payload):
        body = {'name': 'TotalSegmentator 2.4', 'description': 'Organ masks', 'category': 'algorithm'} | payload
        url = f'/api/v1/albums/{(album or self.album).album_id}/sub-albums/'
        return self.client.post(url, body, content_type='application/json', **headers)


class TestCreateSubAlbum(SubAlbumApiTestCase):
    def test_creates_a_sub_album_of_the_album_administered_by_the_caller(self):
        response = self.create(self.auth(self.alice_raw))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        body = response.json()
        sub_album = Album.objects.get(album_id=body['album_id'])
        self.assertEqual(sub_album.parent, self.album)
        self.assertEqual(sub_album.project, self.project)
        self.assertEqual(sub_album.category, Album.Category.ALGO)
        self.assertEqual(sub_album.description, 'Organ masks')
        self.assertEqual(list(sub_album.stewards.all()), [self.alice])
        self.assertEqual(body['parent_album_id'], self.album.album_id)
        self.assertEqual(body['project_name'], 'Sub-album Project')
        self.assertEqual((body['study_count'], body['series_count']), (0, 0))

    def test_the_sub_album_shows_the_series_of_its_parent(self):
        album_id = self.create(self.auth(self.alice_raw)).json()['album_id']

        response = self.client.get(f'/api/v1/albums/{album_id}/series/', **self.auth(self.alice_raw))

        self.assertEqual([(item['uid'], item['inherited']) for item in response.json()['items']], [('1.2.840.1.1', True)])

    def test_requires_can_create_subalbum(self):
        self.assertEqual(self.create(self.auth(self.member_raw)).status_code, HTTPStatus.FORBIDDEN)
        self.assertFalse(Album.objects.filter(parent=self.album).exists())

    def test_album_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.create(self.auth(self.outsider_raw)).status_code, HTTPStatus.NOT_FOUND)

    def test_anonymous_caller_answers_401(self):
        self.album.public = True
        self.album.save()

        self.assertEqual(self.create({}).status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_name_taken_by_a_sibling_answers_409(self):
        self.assertEqual(self.create(self.auth(self.alice_raw), name='Masks').status_code, HTTPStatus.CREATED)
        response = self.create(self.auth(self.alice_raw), name='Masks')

        self.assertEqual(response.status_code, HTTPStatus.CONFLICT)
        self.assertEqual(response.json()['detail'], 'name: A sub-album with this name already exists in this album.')
        self.assertEqual(Album.objects.filter(name='Masks').count(), 1)

    def test_a_sub_album_may_take_the_name_of_an_album_that_is_not_its_sibling(self):
        response = self.create(self.auth(self.alice_raw), name='Source')

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(Album.objects.filter(name='Source').count(), 2)

    def test_the_error_stays_in_english_whatever_the_language_asked(self):
        self.create(self.auth(self.alice_raw), name='Masks')
        response = self.create(self.auth(self.alice_raw), name='Masks', HTTP_ACCEPT_LANGUAGE='fr')

        self.assertIn('already exists', response.json()['detail'])

    def test_invalid_payloads_answer_422(self):
        for payload in ({'category': 'unknown'}, {'name': ''}, {'name': 'x' * 256}, {'description': 'x' * 2001}):
            with self.subTest(payload=payload):
                self.assertEqual(self.create(self.auth(self.alice_raw), **payload).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertFalse(Album.objects.filter(parent=self.album).exists())

    def test_description_is_optional(self):
        response = self.client.post(
            f'/api/v1/albums/{self.album.album_id}/sub-albums/', {'name': 'No description', 'category': 'human'}, content_type='application/json', **self.auth(self.alice_raw)
        )

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(response.json()['description'], '')

    def test_an_application_creates_it_with_the_users_access_token_and_the_albums_write_scope(self):
        _, raw = create_access_token(self.alice, self.application, scope='albums:read albums:write')

        response = self.create(self.auth(raw))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(list(Album.objects.get(album_id=response.json()['album_id']).stewards.all()), [self.alice])

    def test_an_access_token_without_the_albums_write_scope_is_refused(self):
        _, raw = create_access_token(self.alice, self.application, scope='albums:read album-tokens:write')

        self.assertEqual(self.create(self.auth(raw)).status_code, HTTPStatus.FORBIDDEN)
        self.assertFalse(Album.objects.filter(parent=self.album).exists())

    def test_a_superuser_who_does_not_see_the_parent_through_a_membership_is_not_made_steward(self):
        response = self.create(self.auth(self.admin_raw))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertFalse(Album.objects.get(album_id=response.json()['album_id']).stewards.exists())

    def test_the_sub_album_of_a_sub_album(self):
        child_id = self.create(self.auth(self.alice_raw)).json()['album_id']

        response = self.create(self.auth(self.alice_raw), album=Album.objects.get(album_id=child_id), name='Corrections')

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(response.json()['parent_album_id'], child_id)

    def test_listed_in_the_openapi_schema(self):
        paths = self.client.get('/api/v1/openapi.json').json()['paths']

        self.assertIn('post', paths['/api/v1/albums/{album_id}/sub-albums/'])
