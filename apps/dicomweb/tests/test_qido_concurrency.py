"""QIDO-RS study search: the tags of the studies are read from Orthanc with one find for many studies; those the find leaves
out (LimitFindResults of Orthanc, a lost study) are read alone, a few at a time, not one after the other."""

import asyncio
import datetime
import hashlib
import json
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Token
from apps.albums.models.project import Project
from apps.core.models import Series, Study
from apps.core.services.concurrency import ORTHANC_CONCURRENCY
from apps.core.services.orthanc import OrthancUnavailable
from apps.core.tests.orthanc_stubs import studies_asked, studies_found

RAW_TOKEN = 'test-qido-concurrency'
STUDY_COUNT = 20


def study_date(index: int) -> datetime.date:
    return datetime.date(2026, 1, 1) + datetime.timedelta(days=index)


class QidoConcurrencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='reader', password='x')
        album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))
        album.stewards.add(user)
        for index in range(STUDY_COUNT):
            study = Study.objects.create(orthanc_id=f'orthanc-study-{index}', uid=f'1.2.3.{index}', date=study_date(index))
            album.series.add(Series.objects.create(orthanc_id=f'orthanc-series-{index}', uid=f'1.2.3.{index}.1', modality='CT', study=study))
        Token.objects.create(hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(), description='read', created_by=user, album=album, can_read=True)

    def search(self, **params):
        return self.client.get(reverse('dicomweb-studies'), params, HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}', HTTP_ACCEPT='application/dicom+json')

    @staticmethod
    def tags_of(orthanc_id):
        index = int(orthanc_id.rsplit('-', 1)[1])
        return {'MainDicomTags': {'StudyInstanceUID': f'1.2.3.{index}', 'StudyDate': study_date(index).strftime('%Y%m%d')}}

    def uids(self, response) -> list[str]:
        return [item['0020000D']['Value'][0] for item in json.loads(response.content)]

    def test_reads_every_study_of_the_page_in_one_call(self):
        with (
            patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(side_effect=studies_found(self.tags_of))) as studies_tags,
            patch('apps.core.services.orthanc.study_tags', new=AsyncMock()) as study_tags,
        ):
            response = self.search()

        studies_tags.assert_awaited_once()
        self.assertCountEqual(studies_asked(studies_tags), [f'orthanc-study-{index}' for index in range(STUDY_COUNT)])
        study_tags.assert_not_awaited()
        # Every study, latest first, each with the tags of its own study.
        self.assertEqual(self.uids(response), [f'1.2.3.{index}' for index in reversed(range(STUDY_COUNT))])

    def test_studies_the_find_leaves_out_are_read_several_at_once_but_no_more_than_the_limit(self):
        """Orthanc cut its find short (LimitFindResults): the search is still whole, and says why it got slower."""
        in_flight = 0
        peak = 0

        async def study_tags(orthanc_id):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return self.tags_of(orthanc_id)

        with (
            patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(return_value={})),
            patch('apps.core.services.orthanc.study_tags', new=study_tags),
            self.assertLogs('apps.dicomweb.api.qido', 'WARNING') as logs,
        ):
            response = self.search()

        self.assertEqual(peak, ORTHANC_CONCURRENCY)
        self.assertEqual(self.uids(response), [f'1.2.3.{index}' for index in reversed(range(STUDY_COUNT))])
        self.assertIn(f'{STUDY_COUNT} of {STUDY_COUNT} studies read one by one', logs.output[0])

    def test_an_orthanc_failure_still_answers_503(self):
        async def study_tags(orthanc_id):
            if orthanc_id == 'orthanc-study-7':
                raise OrthancUnavailable('down')
            return {'MainDicomTags': {}}

        with patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(return_value={})), patch('apps.core.services.orthanc.study_tags', new=study_tags):
            response = self.search()

        self.assertEqual(response.status_code, 503)
