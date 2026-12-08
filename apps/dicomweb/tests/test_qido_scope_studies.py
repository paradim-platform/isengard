"""QIDO-RS study search on the database: the studies the database filters, orders and pages are exactly those, in the same
order, that matching every study of the scope in Python finds (``qido._matches`` on ``qido._local_study_tags``)."""

import datetime
import hashlib
import json
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.albums.models import Album, Token
from apps.albums.models.project import Project
from apps.core.models import Series, Study
from apps.core.tests.orthanc_stubs import studies_asked, studies_found
from apps.dicomweb import scope_studies
from apps.dicomweb.api import qido
from apps.dicomweb.scope_studies import ScopeStudy

D = datetime.date
T = datetime.time
# (uid, date, time, patient ID, patient name, accession number, description, modalities of the album's series)
STUDIES = [
    ('1.2.9', D(2026, 1, 2), T(9, 0), 'P1', 'DOE^JOHN', 'A1', 'Thorax 50%', ['CT', 'CT']),
    ('1.2.10', D(2026, 1, 2), T(9, 0), 'P1', 'DOE^JOHN', 'A2', 'Thorax_low', ['CT', 'SEG']),
    ('1.21.1', D(2026, 1, 2), T(9, 0), 'P2', 'doe^jane', '', 'a.b (x)', ['MR']),
    ('1.2.1', D(2026, 1, 2), T(18, 30), 'P2', 'DOE^JANE', 'A3', 'axb', ['MR', 'SR']),
    ('1.2.2', D(2026, 1, 2), None, 'P3', 'ROE^RICHARD', 'A4', '', ['CT']),
    ('1.2.3', D(2026, 1, 1), T(7, 15), 'P3', 'ROE^RICHARD', 'A5', 'Abdomen', ['US']),
    ('1.2.4', D(2026, 1, 3), T(12, 0), 'p1', 'Émile^ZOLA', 'A6', 'bébé', ['CT', 'MR']),
    ('1.2.5', None, T(10, 0), 'P4', 'POE^EDGAR', 'A7', 'No date', ['OT']),
    ('1.2.6', None, None, '', '', '', '', ['']),
    ('1.2.7', D(2025, 12, 31), T(23, 59), 'P5', 'DOE^J?HN', 'A8', '[ab]c', ['CT', 'CT', 'CT']),
]
FILTERS = [
    {},
    {'PatientName': 'DOE^JOHN'},
    {'PatientName': 'doe*'},
    {'PatientName': '*o?n*'},
    {'PatientName': 'DOE^J?HN'},
    {'PatientName': 'é*'},
    {'PatientName': ''},
    {'PatientID': 'p1'},
    {'PatientID': 'P1'},
    {'AccessionNumber': ''},
    {'AccessionNumber': 'A*'},
    {'StudyDescription': 'Thorax 50%'},
    {'StudyDescription': '*50%*'},
    {'StudyDescription': '*_*'},
    {'StudyDescription': 'a.b*'},
    {'StudyDescription': '*(x)'},
    {'StudyDescription': '?'},
    {'StudyDescription': '*'},
    {'StudyDescription': '[ab]*'},
    {'StudyInstanceUID': '1.2.1*'},
    {'StudyInstanceUID': '1.2.10'},
    {'StudyDate': '20260102'},
    {'StudyDate': ''},
    {'StudyDate': '2026'},
    {'StudyDate': '20261340'},
    {'StudyDate': '20260101-20260102'},
    {'StudyDate': '-20260101'},
    {'StudyDate': '20260102-'},
    {'StudyDate': '-'},
    {'StudyDate': '2026-2027'},
    {'StudyDate': '202601*'},
    {'ModalitiesInStudy': '*MR*'},
    {'ModalitiesInStudy': 'CT'},
    {'ModalitiesInStudy': 'ct'},
    {'ModalitiesInStudy': 'SEG\\US'},
    {'ModalitiesInStudy': 'S?'},
    {'ModalitiesInStudy': ''},
    {'ModalitiesInStudy': 'PT'},
    {'ModalitiesInStudy': '[CM]*'},
    {'NumberOfStudyRelatedSeries': '2'},
    {'NumberOfStudyRelatedSeries': '02'},
    {'NumberOfStudyRelatedSeries': '0'},
    {'NumberOfStudyRelatedSeries': '1*'},
    {'PatientName': 'DOE*', 'StudyDate': '20260101-', 'ModalitiesInStudy': '*CT*'},
    {'PatientID': 'P*', 'StudyDescription': '*a*', 'NumberOfStudyRelatedSeries': '1'},
]
# The filters of FILTERS the database leaves to Python; it matches every other one itself.
IN_PYTHON = [{'StudyDescription': '[ab]*'}, {'StudyDate': '2026-2027'}, {'StudyDate': '202601*'}, {'ModalitiesInStudy': '[CM]*'}, {'NumberOfStudyRelatedSeries': '1*'}]


class ScopeStudiesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Project')
        cls.album = Album.objects.create(name='Album', project=project)
        other_album = Album.objects.create(name='Other', project=project)
        for uid, date, time, patient_id, patient_name, accession_number, description, modalities in STUDIES:
            study = Study.objects.create(
                orthanc_id=f'orthanc-{uid}',
                uid=uid,
                date=date,
                time=time,
                patient_id=patient_id,
                patient_name=patient_name,
                accession_number=accession_number,
                description=description,
            )
            for index, modality in enumerate(modalities):
                cls.album.series.add(Series.objects.create(orthanc_id=f'orthanc-{uid}.{index}', uid=f'{uid}.{index}', modality=modality, study=study))
            # A series of another album: neither its study's aggregates nor its matches count.
            other_album.series.add(Series.objects.create(orthanc_id=f'orthanc-{uid}.other', uid=f'{uid}.99', modality='PT', study=study))
        lone = Study.objects.create(orthanc_id='orthanc-lone', uid='1.2.99', date=D(2026, 1, 5), patient_name='DOE^JOHN')
        other_album.series.add(Series.objects.create(orthanc_id='orthanc-lone.0', uid='1.2.99.0', modality='CT', study=lone))

    def scope(self):
        return self.album.series.all()

    def expected(self, filters) -> list[str]:
        """Every study of the scope matched and sorted in Python, as the search did before the database paged it."""
        studies = async_to_sync(scope_studies.all_scope_studies)(self.scope())
        matching = [scope_study for scope_study in studies if qido._matches(qido._local_study_tags(scope_study), filters)]

        def key(scope_study: ScopeStudy):
            study = scope_study.study
            return (study.date.strftime('%Y%m%d') if study.date else '', study.time.strftime('%H%M%S.%f') if study.time else '', study.uid)

        return [scope_study.study.uid for scope_study in sorted(matching, key=key, reverse=True)]

    def candidates(self, filters, offset=0, limit=100) -> list[str]:
        async def read():
            candidates = qido._local_candidates(self.scope(), filters, offset, limit)
            return [scope_study.study.uid async for scope_study in candidates]

        return async_to_sync(read)()

    def test_the_database_matches_and_orders_as_python_did(self):
        for filters in FILTERS:
            with self.subTest(filters=filters):
                self.assertEqual(self.candidates(filters), self.expected(filters))

    def test_every_offset_starts_at_the_same_study_as_python(self):
        for filters in ({}, {'PatientName': 'DOE*'}, {'ModalitiesInStudy': 'CT'}, {'ModalitiesInStudy': '[CM]*'}):
            expected = self.expected(filters)
            for offset in range(len(expected) + 1):
                with self.subTest(filters=filters, offset=offset):
                    self.assertEqual(self.candidates(filters, offset=offset), expected[offset:])

    def test_filters_matched_in_python_are_read_a_slice_at_a_time(self):
        with patch.object(qido, 'LOCAL_SCAN_SLICE', 1), patch.object(qido, 'LOCAL_SCAN_MAX_SLICE', 3):
            for filters in ({'ModalitiesInStudy': '[CM]*'}, {'NumberOfStudyRelatedSeries': '1*'}):
                expected = self.expected(filters)
                with self.subTest(filters=filters):
                    self.assertEqual(self.candidates(filters, offset=1, limit=1), expected[1:])

    def test_what_the_database_matches_itself(self):
        for filters in FILTERS:
            with self.subTest(filters=filters):
                _, in_python = scope_studies.database_condition(self.scope(), filters)
                self.assertEqual(in_python, filters if filters in IN_PYTHON else {})

    def test_a_modality_of_the_study_matches(self):
        """ModalitiesInStudy=CT: the studies with a CT series in the album, whatever their other modalities (PS3.4 C.2.2.2)."""
        self.assertEqual(self.candidates({'ModalitiesInStudy': 'CT'}), ['1.2.4', '1.2.9', '1.2.10', '1.2.2', '1.2.7'])
        self.assertEqual(self.candidates({'ModalitiesInStudy': 'SEG\\US'}), ['1.2.10', '1.2.3'])
        # The PT series of the other album: not the album's.
        self.assertEqual(self.candidates({'ModalitiesInStudy': 'PT'}), [])

    def test_the_aggregates_count_the_series_of_the_scope_only(self):
        studies = async_to_sync(scope_studies.all_scope_studies)(self.scope())
        aggregates = {scope_study.study.uid: qido._album_aggregates(scope_study) for scope_study in studies}

        self.assertEqual(aggregates['1.2.9'], {'ModalitiesInStudy': ['CT'], 'NumberOfStudyRelatedSeries': 2})
        self.assertEqual(aggregates['1.2.10'], {'ModalitiesInStudy': ['CT', 'SEG'], 'NumberOfStudyRelatedSeries': 2})
        self.assertNotIn('1.2.99', aggregates)


RAW_TOKEN = 'test-qido-scope-studies'


class StudySearchQueriesTests(TestCase):
    """A page of the search reads the rows of its studies, however many studies the album holds."""

    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='reader', password='x')
        cls.album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))
        cls.album.stewards.add(user)
        Token.objects.create(hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(), description='read', created_by=user, album=cls.album, can_read=True)
        cls.add_studies(0, 10)

    @classmethod
    def add_studies(cls, start, stop):
        studies = Study.objects.bulk_create(
            [Study(orthanc_id=f'orthanc-{index}', uid=f'1.2.{index}', date=D(2026, 1, 1) + datetime.timedelta(days=index)) for index in range(start, stop)]
        )
        series = Series.objects.bulk_create(
            [Series(orthanc_id=f'{study.orthanc_id}.{k}', uid=f'{study.uid}.{k}', modality='CT', study=study) for study in studies for k in range(3)]
        )
        cls.album.series.add(*series)

    def search(self, **params):
        tags_of = studies_found(lambda orthanc_id: {'MainDicomTags': {'StudyInstanceUID': '1.2.' + orthanc_id.removeprefix('orthanc-')}})
        with (
            patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(side_effect=tags_of)) as studies_tags,
            CaptureQueriesContext(connection) as queries,
        ):
            response = self.client.get(reverse('dicomweb-studies'), params, HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}', HTTP_ACCEPT='application/dicom+json')
        self.assertEqual(response.status_code, 200)
        uids = [item['0020000D']['Value'][0] for item in json.loads(response.content)]
        # The token's own queries (its last use, written once a while) are not the search's.
        study_queries = [query['sql'] for query in queries.captured_queries if query['sql'].startswith(('SELECT "core_study"', 'SELECT "core_series"'))]
        return uids, study_queries, studies_asked(studies_tags)

    def test_a_page_costs_the_same_queries_whatever_the_size_of_the_album(self):
        uids, small_album_queries, asked = self.search(limit=3, offset=2)
        self.assertEqual(uids, ['1.2.7', '1.2.6', '1.2.5'])
        self.assertEqual(asked, ['orthanc-7', 'orthanc-6', 'orthanc-5'])

        self.add_studies(10, 1000)
        uids, large_album_queries, asked = self.search(limit=3, offset=2)

        self.assertEqual(uids, ['1.2.997', '1.2.996', '1.2.995'])
        self.assertEqual(asked, ['orthanc-997', 'orthanc-996', 'orthanc-995'])
        # The studies of the page, then their series: never every series of the album.
        self.assertEqual(len(small_album_queries), 2)
        self.assertEqual(len(large_album_queries), 2)

    def test_the_aggregates_of_a_page_are_those_of_the_album(self):
        tags_of = studies_found(lambda orthanc_id: {'MainDicomTags': {}})
        with patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(side_effect=tags_of)):
            response = self.client.get(reverse('dicomweb-studies'), {'limit': 1}, HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}', HTTP_ACCEPT='application/dicom+json')

        (study,) = json.loads(response.content)
        self.assertEqual(study['00201206']['Value'], [3])
        self.assertEqual(study['00080061']['Value'], ['CT'])
