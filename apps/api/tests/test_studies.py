"""REST API v1: GET /api/v1/studies/?q= — the study search of the web page (apps/albums/services/study_search.py)."""

from datetime import date
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.albums.models import Album, Project
from apps.api.tests.test_api import BaseApiTest, _make_user_token
from apps.core.models import Series, Study

URL = '/api/v1/studies/'


class TestStudySearch(BaseApiTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.public_study = Study.objects.create(
            orthanc_id='study-public', uid='1.2.1', patient_id='PUB-1', patient_name='DOE^JOHN', description='CT chest', accession_number='ACC-1', date=date(2024, 2, 3)
        )
        cls.private_study = Study.objects.create(orthanc_id='study-private', uid='1.2.2', patient_id='PRIV-1', patient_name='DOE^JANE', description='MR brain')
        public_ct = Series.objects.create(orthanc_id='series-public', uid='1.2.1.1', modality='CT', study=cls.public_study)
        private_mr = Series.objects.create(orthanc_id='series-private', uid='1.2.2.1', modality='MR', study=cls.private_study)
        cls.public_album.series.add(public_ct)
        cls.private_album.series.add(private_mr)

    def search(self, raw: str | None = None, **params):
        return self.client.get(URL, params, **(self.auth(raw) if raw else {}))

    def test_a_hit_carries_the_study_its_modalities_and_its_albums(self):
        response = self.search(self.owner_raw, q='john')

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(
            response.json(),
            {
                'items': [
                    {
                        'orthanc_id': 'study-public',
                        'uid': '1.2.1',
                        'patient_id': 'PUB-1',
                        'patient_name': 'DOE^JOHN',
                        'date': '2024-02-03',
                        'description': 'CT chest',
                        'accession_number': 'ACC-1',
                        'modalities': ['CT'],
                        'albums': [{'album_id': self.public_album.album_id, 'name': 'Public Album', 'project_id': self.project.id, 'project_name': 'API Test Project'}],
                    }
                ],
                'has_more': False,
            },
        )

    def test_the_caller_finds_the_studies_of_every_album_they_see(self):
        response = self.search(self.owner_raw, q='doe')

        self.assertEqual([item['uid'] for item in response.json()['items']], ['1.2.2', '1.2.1'])

    def test_another_user_finds_the_public_albums_only(self):
        response = self.search(self.other_raw, q='doe')

        self.assertEqual([item['uid'] for item in response.json()['items']], ['1.2.1'])

    def test_anonymous_caller_answers_401(self):
        """A full-text search on patient names is never open to the Internet."""
        response = self.search(q='doe')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.json(), {'detail': 'Unauthorized'})
        self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')

    def test_a_hidden_album_holding_the_study_is_not_listed(self):
        self.private_album.series.add(Series.objects.get(uid='1.2.1.1'))

        response = self.search(self.other_raw, q='PUB-1')

        self.assertEqual([album['name'] for album in response.json()['items'][0]['albums']], ['Public Album'])

    def test_the_limit_caps_the_hits(self):
        response = self.search(self.owner_raw, q='doe', limit=1)

        self.assertEqual(len(response.json()['items']), 1)
        self.assertTrue(response.json()['has_more'])

    def test_the_query_and_the_limit_are_validated(self):
        for params in ({}, {'q': 'a'}, {'q': 'doe', 'limit': 0}, {'q': 'doe', 'limit': 201}):
            with self.subTest(params=params):
                self.assertEqual(self.search(self.owner_raw, **params).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_an_invalid_token_is_refused(self):
        _, raw = _make_user_token(self.owner)

        response = self.client.get(URL, {'q': 'doe'}, HTTP_AUTHORIZATION='Bearer wrong')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.search(raw, q='doe').status_code, HTTPStatus.OK)

    def test_documented_in_the_openapi_schema(self):
        schema = self.client.get('/api/v1/openapi.json').json()

        self.assertIn('/api/v1/studies/', schema['paths'])


class TestStudySearchFilters(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Filters')
        album = Album.objects.create(name='Album', category='acquisition', project=project, public=True)
        mr = Study.objects.create(orthanc_id='f-mr', uid='9.1', patient_id='FILT-1', date=date(2023, 1, 1))
        pt = Study.objects.create(orthanc_id='f-pt', uid='9.2', patient_id='FILT-2', date=date(2024, 1, 1))
        album.series.add(
            Series.objects.create(orthanc_id='f-se-mr', uid='9.1.1', modality='MR', study=mr),
            Series.objects.create(orthanc_id='f-se-pt', uid='9.2.1', modality='PT', study=pt),
        )
        # Any signed-in user sees the public album; every call needs a token.
        _, raw = _make_user_token(get_user_model().objects.create_user(username='filters', password='x'))
        cls.headers = {'HTTP_AUTHORIZATION': f'Bearer {raw}'}

    def uids(self, **params) -> list[str]:
        return [item['uid'] for item in self.client.get(URL, {'q': 'filt'} | params, **self.headers).json()['items']]

    def test_modality_and_dates_narrow_the_search(self):
        self.assertEqual(self.uids(), ['9.1', '9.2'])
        self.assertEqual(self.uids(modality='PT'), ['9.2'])
        self.assertEqual(self.uids(date_to='2023-06-01'), ['9.1'])
        self.assertEqual(self.uids(date_from='2023-06-01', modality=['MR', 'PT']), ['9.2'])

    def test_invalid_date_answers_422(self):
        self.assertEqual(self.client.get(URL, {'q': 'filt', 'date_from': 'soon'}, **self.headers).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
