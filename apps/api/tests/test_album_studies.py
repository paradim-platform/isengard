"""REST API v1: the studies of an album (``GET /api/v1/albums/{album_id}/studies/``), with the filters of the album page."""

from datetime import date
from http import HTTPStatus

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.models.user_token import UserToken
from apps.albums.services.study_filters import StudyFilters, album_study_slice
from apps.core.models import Series, Study

User = get_user_model()


class TestAlbumStudies(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Project')
        cls.album = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.public_album = Album.objects.create(name='Public', category='acquisition', project=cls.project, public=True)
        cls.user = User.objects.create_user(username='user', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        AlbumMembership.objects.create(album=cls.album, user=cls.user)
        _, cls.raw = UserToken.create_token(cls.user, name='user')
        _, cls.outsider_raw = UserToken.create_token(cls.outsider, name='outsider')

        cls.brain = Study.objects.create(orthanc_id='s-brain', uid='1.1', patient_id='P1', patient_name='DOE^JOHN', date=date(2020, 1, 2), description='Brain MR')
        cls.chest = Study.objects.create(orthanc_id='s-chest', uid='1.2', patient_id='P2', patient_name='ROE^JANE', date=date(2023, 5, 6), description='Chest CT')
        cls.album.series.add(
            Series.objects.create(orthanc_id='se-1', uid='1.1.1', modality='MR', study=cls.brain),
            Series.objects.create(orthanc_id='se-2', uid='1.1.2', modality='SEG', study=cls.brain),
            Series.objects.create(orthanc_id='se-3', uid='1.2.1', modality='CT', study=cls.chest),
        )
        # Another series of the chest study, held by another album only: it does not count.
        cls.public_album.series.add(Series.objects.create(orthanc_id='se-4', uid='1.2.2', modality='PT', study=cls.chest))

    def get(self, album: Album | None = None, raw: str | None = None, **params):
        headers = {'HTTP_AUTHORIZATION': f'Bearer {raw or self.raw}'} if raw != '' else {}
        return self.client.get(f'/api/v1/albums/{(album or self.album).album_id}/studies/', params, **headers)

    def test_lists_the_studies_with_their_series_in_the_album(self):
        body = self.get().json()

        self.assertEqual(body['count'], 2)
        self.assertEqual(
            [(item['uid'], item['patient_id'], item['patient_name'], item['date'], item['modalities'], item['series_count']) for item in body['items']],
            [('1.1', 'P1', 'DOE^JOHN', '2020-01-02', ['MR', 'SEG'], 2), ('1.2', 'P2', 'ROE^JANE', '2023-05-06', ['CT'], 1)],
        )

    def test_filters_of_the_album_page(self):
        for params, uids in (
            ({'patient_name': 'john doe'}, ['1.1']),
            ({'patient_id': 'p2'}, ['1.2']),
            ({'description': 'chest'}, ['1.2']),
            ({'date_from': '2021-01-01'}, ['1.2']),
            ({'date_to': '2021-01-01'}, ['1.1']),
            ({'modality': ['SEG', 'CT']}, ['1.1', '1.2']),
            ({'modality': 'PT'}, []),
        ):
            with self.subTest(params=params):
                self.assertEqual([item['uid'] for item in self.get(**params).json()['items']], uids)

    def test_paginated_with_limit_and_offset(self):
        body = self.get(limit=1, offset=1).json()

        self.assertEqual(body['count'], 2)
        self.assertEqual([item['uid'] for item in body['items']], ['1.2'])

    def test_invalid_limit_or_offset_answers_422(self):
        for params in ({'limit': 0}, {'limit': 1001}, {'offset': -1}, {'date_from': 'yesterday'}):
            with self.subTest(params=params):
                self.assertEqual(self.get(**params).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_a_sub_album_lists_its_parents_studies_unless_own_is_asked(self):
        sub_album = Album.objects.create(name='Masks', category='algorithm', project=self.project, parent=self.album)
        AlbumMembership.objects.create(album=sub_album, user=self.user)
        sub_album.series.add(Series.objects.create(orthanc_id='se-5', uid='1.1.3', modality='SEG', study=self.brain))

        self.assertEqual([item['uid'] for item in self.get(sub_album).json()['items']], ['1.1', '1.2'])
        self.assertEqual([(item['uid'], item['series_count']) for item in self.get(sub_album, own='true').json()['items']], [('1.1', 1)])

    def test_album_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.get(raw=self.outsider_raw).status_code, HTTPStatus.NOT_FOUND)

    def test_anonymous_caller_answers_401(self):
        """Even for a public album: public means visible to every signed-in user, not to the Internet."""
        for album in (self.album, self.public_album):
            with self.subTest(album=album.name):
                response = self.get(album, raw='')
                self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
                self.assertEqual(response.json(), {'detail': 'Unauthorized'})
                self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')

    def test_three_queries_for_a_page(self):
        scope = self.album.series.all()

        with self.assertNumQueries(3):
            studies, count = async_to_sync(album_study_slice)(scope, StudyFilters(), 0, 10)
        self.assertEqual((len(studies), count), (2, 2))

    def test_listed_in_the_openapi_schema(self):
        self.assertIn('get', self.client.get('/api/v1/openapi.json').json()['paths']['/api/v1/albums/{album_id}/studies/'])
