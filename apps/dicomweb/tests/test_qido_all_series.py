"""QIDO-RS ``GET /api/dicomweb/series``: every series in the scope of the token, across its studies (PS3.18 §10.6.1)."""

import datetime
import hashlib
import json
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from pydicom import Dataset

from apps.albums.models import Album, Token
from apps.albums.models.project import Project
from apps.core.models import Series, Study
from apps.core.services.orthanc import OrthancNotFound, OrthancRejected, OrthancUnavailable

RAW_TOKEN = 'test-qido-all-series'
SCOPED_TOKEN = 'test-qido-all-series-study'

ORTHANC_SERIES = {
    'orthanc-study-a': [
        {'ID': 'se-a-ct', 'MainDicomTags': {'SeriesInstanceUID': '1.1.1', 'Modality': 'CT', 'SeriesNumber': '1'}, 'Instances': ['i1', 'i2']},
        # In Orthanc, but held by another album only.
        {'ID': 'se-a-mr', 'MainDicomTags': {'SeriesInstanceUID': '1.1.2', 'Modality': 'MR', 'SeriesNumber': '2'}, 'Instances': ['i3']},
    ],
    'orthanc-study-b': [
        {'ID': 'se-b-seg', 'MainDicomTags': {'SeriesInstanceUID': '1.2.1', 'Modality': 'SEG', 'SeriesNumber': '300'}, 'Instances': ['i4']},
    ],
}


async def series_of_study(orthanc_id):
    return ORTHANC_SERIES[orthanc_id]


@patch('apps.core.services.orthanc.series_of_study', new=series_of_study)
class QidoAllSeriesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='reader', password='x')
        project = Project.objects.create(name='Project')
        album = Album.objects.create(name='Album', project=project)
        other_album = Album.objects.create(name='Other', project=project)
        album.stewards.add(user)
        study_a = Study.objects.create(orthanc_id='orthanc-study-a', uid='1.1')
        study_b = Study.objects.create(orthanc_id='orthanc-study-b', uid='1.2')
        album.series.add(
            Series.objects.create(orthanc_id='se-a-ct', uid='1.1.1', modality='CT', study=study_a),
            Series.objects.create(orthanc_id='se-b-seg', uid='1.2.1', modality='SEG', study=study_b),
        )
        other_album.series.add(Series.objects.create(orthanc_id='se-a-mr', uid='1.1.2', modality='MR', study=study_a))
        Token.objects.create(hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(), description='read', created_by=user, album=album, can_read=True)
        Token.objects.create(hash_token=hashlib.sha256(SCOPED_TOKEN.encode()).hexdigest(), description='study', created_by=user, album=album, can_read=True, study=study_b)

    def search(self, token: str = RAW_TOKEN, **params):
        return self.client.get(reverse('qido-all-series'), params, HTTP_AUTHORIZATION=f'Bearer {token}', HTTP_ACCEPT='application/dicom+json')

    def datasets(self, response) -> list[Dataset]:
        return [Dataset.from_json(json.dumps(item)) for item in json.loads(response.content)]

    def test_every_series_of_the_scope_with_its_study(self):
        datasets = self.datasets(self.search())

        self.assertEqual([(ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.Modality) for ds in datasets], [('1.1', '1.1.1', 'CT'), ('1.2', '1.2.1', 'SEG')])
        self.assertEqual(datasets[0].NumberOfSeriesRelatedInstances, 2)

    def test_filters(self):
        self.assertEqual([ds.SeriesInstanceUID for ds in self.datasets(self.search(Modality='SEG'))], ['1.2.1'])
        self.assertEqual([ds.SeriesInstanceUID for ds in self.datasets(self.search(StudyInstanceUID='1.1'))], ['1.1.1'])
        self.assertEqual(self.search(Modality='MR').status_code, 204)

    def test_pagination(self):
        self.assertEqual([ds.SeriesInstanceUID for ds in self.datasets(self.search(limit=1, offset=1))], ['1.2.1'])
        self.assertEqual(self.search(limit=0).status_code, 400)

    def test_a_token_restricted_to_a_study_sees_its_series_only(self):
        self.assertEqual([ds.SeriesInstanceUID for ds in self.datasets(self.search(SCOPED_TOKEN))], ['1.2.1'])

    def test_without_token_answers_401(self):
        self.assertEqual(self.client.get(reverse('qido-all-series')).status_code, 401)

    def test_orthanc_down_answers_503(self):
        with patch('apps.core.services.orthanc.series_of_study', new=AsyncMock(side_effect=OrthancUnavailable('down'))):
            self.assertEqual(self.search().status_code, 503)

    def test_a_study_orthanc_no_longer_has_is_left_out_and_logged(self):
        """Deleted in Orthanc outside Isengard: the other studies are still listed, rather than the whole search failing."""

        async def study_a_lost(orthanc_id):
            if orthanc_id == 'orthanc-study-a':
                raise OrthancNotFound('GET /studies/orthanc-study-a/series: not found in Orthanc')
            return ORTHANC_SERIES[orthanc_id]

        with patch('apps.core.services.orthanc.series_of_study', new=study_a_lost), self.assertLogs('apps.dicomweb.api.qido', 'WARNING') as logs:
            datasets = self.datasets(self.search())

        self.assertEqual([ds.SeriesInstanceUID for ds in datasets], ['1.2.1'])
        self.assertIn('orthanc-study-a', logs.output[0])

    def test_no_study_left_answers_204(self):
        with patch('apps.core.services.orthanc.series_of_study', new=AsyncMock(side_effect=OrthancNotFound('gone'))), self.assertLogs('apps.dicomweb.api.qido', 'WARNING'):
            self.assertEqual(self.search().status_code, 204)

    def test_orthanc_rejecting_still_answers_502(self):
        with patch('apps.core.services.orthanc.series_of_study', new=AsyncMock(side_effect=OrthancRejected('refused'))):
            self.assertEqual(self.search().status_code, 502)


# (study uid, [(series uid, modality, date)]): the series of the album, in the order Orthanc lists them in each study.
PAGED_STUDIES = [
    ('2.1', [('2.1.1', 'CT', datetime.date(2026, 1, 1)), ('2.1.2', 'SEG', datetime.date(2026, 1, 1))]),
    ('2.2', [('2.2.1', 'MR', datetime.date(2026, 1, 2))]),
    ('2.3', [('2.3.3', 'CT', datetime.date(2026, 1, 3)), ('2.3.1', 'CT', datetime.date(2026, 1, 3)), ('2.3.2', 'MR', datetime.date(2026, 1, 4))]),
    ('2.4', [('2.4.1', 'CT', datetime.date(2026, 1, 5))]),
]
PAGED_TOKEN = 'test-qido-all-series-page'


class QidoAllSeriesPageTests(TestCase):
    """With filters on the local Series and Study rows only, Orthanc is read for the studies holding the series of the page.

    Each series' local fields are what ingestion copied from the instance Orthanc indexed; the fake Orthanc answers the same
    tags, plus SeriesNumber, which Isengard doesn't keep.
    """

    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='reader', password='x')
        album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))
        album.stewards.add(user)
        for study_uid, series_list in PAGED_STUDIES:
            study = Study.objects.create(orthanc_id=f'orthanc-{study_uid}', uid=study_uid)
            # Created in another order than Orthanc lists them: the order of a study's series is Orthanc's.
            for series_uid, modality, series_date in reversed(series_list):
                album.series.add(Series.objects.create(orthanc_id=f'orthanc-{series_uid}', uid=series_uid, modality=modality, date=series_date, study=study))
        Token.objects.create(hash_token=hashlib.sha256(PAGED_TOKEN.encode()).hexdigest(), description='read', created_by=user, album=album, can_read=True)

    def setUp(self):
        self.read_from_orthanc = []
        self.orthanc_series = {
            f'orthanc-{study_uid}': [
                {
                    'ID': f'orthanc-{series_uid}',
                    'MainDicomTags': {'SeriesInstanceUID': series_uid, 'Modality': modality, 'SeriesDate': series_date.strftime('%Y%m%d'), 'SeriesNumber': str(number)},
                    'Instances': ['i'],
                }
                for number, (series_uid, modality, series_date) in enumerate(series_list, start=1)
            ]
            for study_uid, series_list in PAGED_STUDIES
        }
        self.lost = set()
        patcher = patch('apps.core.services.orthanc.series_of_study', new=self.series_of_study)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def series_of_study(self, orthanc_id):
        self.read_from_orthanc.append(orthanc_id)
        if orthanc_id in self.lost:
            raise OrthancNotFound(f'GET /studies/{orthanc_id}/series: not found in Orthanc')
        return self.orthanc_series[orthanc_id]

    def search(self, **params) -> list[str]:
        response = self.client.get(reverse('qido-all-series'), params, HTTP_AUTHORIZATION=f'Bearer {PAGED_TOKEN}', HTTP_ACCEPT='application/dicom+json')
        if response.status_code == 204:
            return []
        self.assertEqual(response.status_code, 200)
        return [item['0020000E']['Value'][0] for item in json.loads(response.content)]

    def assertReadFromOrthanc(self, study_uids):
        self.assertCountEqual(self.read_from_orthanc, [f'orthanc-{uid}' for uid in study_uids])

    def test_unfiltered_page_reads_orthanc_for_its_studies_only(self):
        self.assertEqual(self.search(limit=2, offset=2), ['2.2.1', '2.3.3'])
        self.assertReadFromOrthanc(['2.2', '2.3'])

    def test_page_starting_inside_a_study_follows_orthanc_order(self):
        self.assertEqual(self.search(limit=2, offset=4), ['2.3.1', '2.3.2'])
        self.assertReadFromOrthanc(['2.3'])

    def test_every_page_together_is_the_whole_list(self):
        pages = [self.search(limit=3, offset=offset) for offset in (0, 3, 6, 9)]

        self.assertEqual(pages, [['2.1.1', '2.1.2', '2.2.1'], ['2.3.3', '2.3.1', '2.3.2'], ['2.4.1'], []])

    def test_filter_on_a_local_attribute_reads_orthanc_for_the_page_only(self):
        self.assertEqual(self.search(Modality='CT', limit=2, offset=1), ['2.3.3', '2.3.1'])
        self.assertReadFromOrthanc(['2.3'])

    def test_date_range_and_hexadecimal_tag_are_matched_on_the_local_series(self):
        self.assertEqual(self.search(SeriesDate='20260103-20260104'), ['2.3.3', '2.3.1', '2.3.2'])
        self.assertEqual(self.search(**{'00080060': 'MR'}), ['2.2.1', '2.3.2'])
        self.assertReadFromOrthanc(['2.3', '2.2', '2.3'])

    def test_filter_on_an_attribute_isengard_does_not_keep_still_reads_every_study(self):
        self.assertEqual(self.search(SeriesNumber='1', limit=2), ['2.1.1', '2.2.1'])
        self.assertReadFromOrthanc([uid for uid, _ in PAGED_STUDIES])

    def test_study_orthanc_no_longer_has_gives_its_place_on_the_page_to_the_next(self):
        self.lost = {'orthanc-2.2'}

        with self.assertLogs('apps.dicomweb.api.qido', 'WARNING'):
            self.assertEqual(self.search(limit=2, offset=2), ['2.3.3', '2.3.1'])
        self.assertReadFromOrthanc(['2.2', '2.3'])

    def test_series_whose_orthanc_tags_no_longer_match_is_left_out(self):
        # Changed in Orthanc after its ingestion: the answer only holds series Orthanc's tags match.
        self.orthanc_series['orthanc-2.3'][0]['MainDicomTags']['Modality'] = 'PT'

        self.assertEqual(self.search(Modality='CT'), ['2.1.1', '2.3.1', '2.4.1'])
