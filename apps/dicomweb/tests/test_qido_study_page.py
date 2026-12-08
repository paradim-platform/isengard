"""QIDO-RS study search: Orthanc is read for the studies of the page only, when the filters match on the local Study rows.

Each study's local fields are what ingestion copied from the instance Orthanc indexed; the fake Orthanc answers the same
tags, plus ReferringPhysicianName, which Isengard doesn't keep.
"""

import datetime
import hashlib
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Token
from apps.albums.models.project import Project
from apps.core.models import Series, Study
from apps.core.services.orthanc import OrthancNotFound

RAW_TOKEN = 'test-qido-study-page'
# (uid, date, time, patient name, modality, referring physician): the studies of the album.
STUDIES = [
    ('1.2.3.1', datetime.date(2026, 1, 1), datetime.time(9, 0), 'DOE^JOHN', 'CT', 'HOUSE^GREGORY'),
    ('1.2.3.2', datetime.date(2026, 1, 2), datetime.time(9, 0), 'DOE^JANE', 'MR', 'WILSON^JAMES'),
    ('1.2.3.3', datetime.date(2026, 1, 3), datetime.time(9, 0), 'ROE^RICHARD', 'CT', 'HOUSE^GREGORY'),
    ('1.2.3.4', datetime.date(2026, 1, 4), datetime.time(9, 0), 'DOE^BABY', 'MR', 'CUDDY^LISA'),
    ('1.2.3.5', datetime.date(2026, 1, 5), datetime.time(9, 0), 'POE^EDGAR', 'CT', 'HOUSE^GREGORY'),
]


class QidoStudyPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='reader', password='x')
        cls.album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))
        cls.album.stewards.add(user)
        for uid, date, time, patient_name, modality, _ in STUDIES:
            cls.add_study(uid, date, time, patient_name, modality)
        Token.objects.create(hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(), description='read', created_by=user, album=cls.album, can_read=True)

    @classmethod
    def add_study(cls, uid, date, time, patient_name, modality):
        study = Study.objects.create(orthanc_id=f'orthanc-{uid}', uid=uid, date=date, time=time, patient_id=f'ID-{uid}', patient_name=patient_name)
        cls.album.series.add(Series.objects.create(orthanc_id=f'orthanc-series-{uid}', uid=f'{uid}.1', modality=modality, study=study))

    def setUp(self):
        self.finds = []
        self.read_from_orthanc = []
        self.orthanc_tags = {
            f'orthanc-{uid}': {
                'MainDicomTags': {
                    'StudyInstanceUID': uid,
                    'StudyDate': date.strftime('%Y%m%d'),
                    'StudyTime': time.strftime('%H%M%S'),
                    'ReferringPhysicianName': physician,
                },
                'PatientMainDicomTags': {'PatientID': f'ID-{uid}', 'PatientName': patient_name},
            }
            for uid, date, time, patient_name, _, physician in STUDIES
        }
        self.read_alone = []
        self.lost = set()
        for name in ('studies_tags', 'study_tags'):
            patcher = patch(f'apps.core.services.orthanc.{name}', new=getattr(self, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    async def studies_tags(self, studies):
        """Orthanc's find: the studies it holds."""
        self.finds.append([orthanc_id for orthanc_id, _ in studies])
        self.read_from_orthanc.extend(orthanc_id for orthanc_id, _ in studies)
        return {orthanc_id: self.orthanc_tags[orthanc_id] for orthanc_id, _ in studies if orthanc_id not in self.lost}

    async def study_tags(self, orthanc_id):
        """GET /studies/{id}, for a study the find left out."""
        self.read_alone.append(orthanc_id)
        if orthanc_id in self.lost:
            raise OrthancNotFound(f'GET /studies/{orthanc_id}: not found in Orthanc')
        return self.orthanc_tags[orthanc_id]

    def search(self, **params) -> list[str]:
        response = self.client.get(reverse('dicomweb-studies'), params, HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}', HTTP_ACCEPT='application/dicom+json')
        if response.status_code == 204:
            return []
        self.assertEqual(response.status_code, 200)
        return [item['0020000D']['Value'][0] for item in json.loads(response.content)]

    def assertReadFromOrthanc(self, uids, alone=()):
        """Orthanc was asked for the studies of ``uids``, with its find; then for those of ``alone`` one by one."""
        self.assertCountEqual(self.read_from_orthanc, [f'orthanc-{uid}' for uid in uids])
        self.assertCountEqual(self.read_alone, [f'orthanc-{uid}' for uid in alone])

    def test_unfiltered_page_reads_orthanc_for_its_studies_only(self):
        self.assertEqual(self.search(limit=2, offset=1), ['1.2.3.4', '1.2.3.3'])
        self.assertReadFromOrthanc(['1.2.3.4', '1.2.3.3'])

    def test_the_studies_of_a_page_are_read_in_one_call(self):
        self.assertEqual(self.search(limit=3), ['1.2.3.5', '1.2.3.4', '1.2.3.3'])
        self.assertEqual(self.finds, [['orthanc-1.2.3.5', 'orthanc-1.2.3.4', 'orthanc-1.2.3.3']])
        self.assertEqual(self.read_alone, [])

    def test_filter_on_a_local_attribute_reads_orthanc_for_the_page_only(self):
        self.assertEqual(self.search(PatientName='doe*', limit=2), ['1.2.3.4', '1.2.3.2'])
        self.assertReadFromOrthanc(['1.2.3.4', '1.2.3.2'])

    def test_date_range_is_matched_on_the_local_study(self):
        self.assertEqual(self.search(StudyDate='20260102-20260103'), ['1.2.3.3', '1.2.3.2'])
        self.assertReadFromOrthanc(['1.2.3.3', '1.2.3.2'])

    def test_tag_given_in_hexadecimal_is_matched_on_the_local_study(self):
        self.assertEqual(self.search(**{'00100020': 'ID-1.2.3.2'}), ['1.2.3.2'])
        self.assertReadFromOrthanc(['1.2.3.2'])

    def test_modalities_of_the_album_are_matched_locally(self):
        self.assertEqual(self.search(ModalitiesInStudy='*MR*'), ['1.2.3.4', '1.2.3.2'])
        self.assertReadFromOrthanc(['1.2.3.4', '1.2.3.2'])

    def test_a_modality_matches_the_studies_holding_it(self):
        """ModalitiesInStudy=MR, as a viewer filters its worklist: it matched no study while the list was compared as text."""
        self.assertEqual(self.search(ModalitiesInStudy='MR'), ['1.2.3.4', '1.2.3.2'])
        self.assertEqual(self.search(ModalitiesInStudy='MR\\CT', limit=3), ['1.2.3.5', '1.2.3.4', '1.2.3.3'])
        self.assertReadFromOrthanc(['1.2.3.4', '1.2.3.2', '1.2.3.5', '1.2.3.4', '1.2.3.3'])

    def test_filter_on_an_attribute_isengard_does_not_keep_still_reads_every_study(self):
        self.assertEqual(self.search(ReferringPhysicianName='HOUSE*', limit=2), ['1.2.3.5', '1.2.3.3'])
        self.assertReadFromOrthanc([uid for uid, *_ in STUDIES])

    def test_studies_of_one_day_are_latest_first(self):
        self.add_study('1.2.3.6', datetime.date(2026, 1, 5), datetime.time(18, 30), 'DOE^EVENING', 'CT')
        self.orthanc_tags['orthanc-1.2.3.6'] = {
            'MainDicomTags': {'StudyInstanceUID': '1.2.3.6', 'StudyDate': '20260105', 'StudyTime': '183000', 'ReferringPhysicianName': 'HOUSE^GREGORY'},
        }

        for filters in ({}, {'ReferringPhysicianName': 'HOUSE*'}):
            with self.subTest(filters=filters):
                self.assertEqual(self.search(limit=2, **filters), ['1.2.3.6', '1.2.3.5'])

    def test_study_orthanc_no_longer_has_gives_its_place_on_the_page_to_the_next(self):
        self.lost = {'orthanc-1.2.3.5'}

        with self.assertLogs('apps.dicomweb.api.qido', 'WARNING'):
            self.assertEqual(self.search(limit=2), ['1.2.3.4', '1.2.3.3'])
        self.assertReadFromOrthanc(['1.2.3.5', '1.2.3.4', '1.2.3.3'], alone=['1.2.3.5'])

    def test_study_whose_orthanc_tags_no_longer_match_is_left_out(self):
        # Changed in Orthanc after its ingestion: the answer only holds studies Orthanc's tags match.
        self.orthanc_tags['orthanc-1.2.3.2']['PatientMainDicomTags']['PatientName'] = 'SMITH^JANE'

        self.assertEqual(self.search(PatientName='DOE*'), ['1.2.3.4', '1.2.3.1'])
