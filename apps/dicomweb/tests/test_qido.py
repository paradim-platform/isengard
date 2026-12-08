"""
Core tests of the QIDO-RS endpoints: authentication and album scoping.

  - Orthanc is mocked (the functions of apps.core.services.orthanc):
    the tests cover the views' logic, not the network.
  - Requests go through the URL (self.client.get), so routing, the auth
    decorator and the validations are tested too.
  - Responses are read back with pydicom.Dataset.from_json, exactly what
    dicomweb-client does, so each test also validates the DICOM+JSON
    format (Annex F).

Shared fixture: a study with 2 series in the DB (CT and MR), only one of
which (CT) is linked to the token's album. The MR series must stay
invisible everywhere: this is the leak that was reported.
"""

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
from apps.core.tests.orthanc_stubs import studies_found

RAW_TOKEN = 'test-qido-token'
STUDY_UID = '1.2.840.111111.1'
SERIES_UID_IN = '1.2.840.111111.1.1'  # CT series, in the album
SERIES_UID_OUT = '1.2.840.111111.1.2'  # MR series, outside the album

FAKE_ORTHANC_STUDY = {
    'MainDicomTags': {'StudyInstanceUID': STUDY_UID, 'StudyDate': '20260101'},
    'PatientMainDicomTags': {'PatientID': 'P001', 'PatientName': 'DOE^JOHN'},
}
FAKE_ORTHANC_SERIES = [
    {'ID': 'orthanc-series-in', 'MainDicomTags': {'SeriesInstanceUID': SERIES_UID_IN, 'Modality': 'CT'}, 'Instances': ['i1', 'i2']},
    {'ID': 'orthanc-series-out', 'MainDicomTags': {'SeriesInstanceUID': SERIES_UID_OUT, 'Modality': 'MR'}, 'Instances': ['i3']},
]


class QidoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        """Builds the fixture once for the whole class."""
        user = User.objects.create_user(username='testuser', password='x')
        project = Project.objects.create(name='Proj qido')
        cls.album = Album.objects.create(name='Album qido', project=project)
        cls.album.stewards.add(user)  # a token only works while its creator keeps access to its album

        cls.study = Study.objects.create(
            orthanc_id='orthanc-study-1',
            uid=STUDY_UID,
            date='2026-01-01',
            time='12:00:00',
        )
        series_in = Series.objects.create(
            orthanc_id='orthanc-series-in',
            uid=SERIES_UID_IN,
            study=cls.study,
            modality='CT',
            date='2026-01-01',
            time='12:00:00',
        )
        # Same study, but deliberately NOT added to the album:
        # it must stay invisible in every test.
        Series.objects.create(
            orthanc_id='orthanc-series-out',
            uid=SERIES_UID_OUT,
            study=cls.study,
            modality='MR',
            date='2026-01-01',
            time='12:00:00',
        )
        cls.album.series.add(series_in)

        Token.objects.create(
            hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(),
            description='token de test lecture',
            created_by=user,
            album=cls.album,
            can_read=True,
        )

    # ------------------------------------------------------------ helpers

    def _get(self, url, **params):
        """Authenticated GET with the test token."""
        return self.client.get(
            url,
            params,
            HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}',
            HTTP_ACCEPT='application/dicom+json',
        )

    @staticmethod
    def _datasets(response) -> list[Dataset]:
        """Parses the response the way dicomweb-client (pydicom) would.

        If the Annex F format is broken (PN as a string, missing vr...),
        Dataset.from_json raises and the test fails here.
        """
        return [Dataset.from_json(json.dumps(item)) for item in json.loads(response.content)]

    # --------------------------------------------------------------- auth

    def test_missing_token_returns_401(self):
        """Without an Authorization header, the API must refuse access."""
        response = self.client.get(reverse('dicomweb-studies'))
        self.assertEqual(response.status_code, 401)

    # ------------------------------------------------- GET /studies

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: FAKE_ORTHANC_STUDY))
    def test_studies_aggregates_are_album_scoped(self, _):
        """THE leak test: the study has 2 series in the DB, the album sees
        only one -> the aggregates must count 1 series and CT only."""
        datasets = self._datasets(self._get(reverse('dicomweb-studies')))

        self.assertEqual(len(datasets), 1)
        self.assertEqual(datasets[0].NumberOfStudyRelatedSeries, 1)
        self.assertEqual(datasets[0].ModalitiesInStudy, 'CT')

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: FAKE_ORTHANC_STUDY))
    def test_studies_filter_no_match_returns_204(self, _):
        """A filter that matches nothing -> 204 No Content (standard QIDO)."""
        response = self._get(reverse('dicomweb-studies'), PatientID='INCONNU')

        self.assertEqual(response.status_code, 204)

    def _add_study_orthanc_lost(self):
        """A second study of the album, which Orthanc no longer has (deleted outside Isengard)."""
        lost = Study.objects.create(orthanc_id='orthanc-study-lost', uid='1.2.840.111111.9')
        self.album.series.add(Series.objects.create(orthanc_id='orthanc-series-lost', uid='1.2.840.111111.9.1', study=lost, modality='MR'))

    @staticmethod
    def _orthanc_without(lost_orthanc_ids):
        """Orthanc holding every study but ``lost_orthanc_ids``: its find leaves them out, GET /studies/{id} answers 404."""
        find = patch(
            'apps.core.services.orthanc.studies_tags',
            new=AsyncMock(side_effect=studies_found(lambda orthanc_id: None if orthanc_id in lost_orthanc_ids else FAKE_ORTHANC_STUDY)),
        )
        get = patch('apps.core.services.orthanc.study_tags', new=AsyncMock(side_effect=OrthancNotFound('GET /studies/{id}: not found in Orthanc')))
        return find, get

    def test_studies_leave_out_a_study_orthanc_no_longer_has(self):
        """THE external viewer's 404: one study missing from Orthanc used to fail the whole search."""
        self._add_study_orthanc_lost()
        find, get = self._orthanc_without({'orthanc-study-lost'})

        with find, get as study_tags, self.assertLogs('apps.dicomweb.api.qido', 'WARNING') as logs:
            response = self._get(reverse('dicomweb-studies'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual([ds.StudyInstanceUID for ds in self._datasets(response)], [STUDY_UID])
        # Only the study the find left out is read alone, to tell a lost study from a find cut short.
        study_tags.assert_awaited_once_with('orthanc-study-lost')
        self.assertIn('orthanc-study-lost', logs.output[0])

    def test_studies_answer_204_when_orthanc_has_none_of_them(self):
        find, get = self._orthanc_without({'orthanc-study-1'})

        with find, get, self.assertLogs('apps.dicomweb.api.qido', 'WARNING'):
            self.assertEqual(self._get(reverse('dicomweb-studies')).status_code, 204)

    def test_studies_still_fail_when_orthanc_is_down_or_refuses(self):
        for error, status in ((OrthancUnavailable('down'), 503), (OrthancRejected('refused'), 502)):
            with self.subTest(status=status, call='find'), patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(side_effect=error)):
                self.assertEqual(self._get(reverse('dicomweb-studies')).status_code, status)
            # The find left the study out; reading it alone fails.
            with (
                self.subTest(status=status, call='alone'),
                patch('apps.core.services.orthanc.studies_tags', new=AsyncMock(return_value={})),
                patch('apps.core.services.orthanc.study_tags', new=AsyncMock(side_effect=error)),
            ):
                self.assertEqual(self._get(reverse('dicomweb-studies')).status_code, status)

    # ---------------------------------------- GET /studies/{uid}/series

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_series_outside_album_are_excluded(self, mock_series):
        """Orthanc returns 2 series; only the album's one must come out."""
        mock_series.return_value = FAKE_ORTHANC_SERIES

        url = reverse('qido-series', kwargs={'study_uid': STUDY_UID})
        datasets = self._datasets(self._get(url))

        self.assertEqual(len(datasets), 1)
        self.assertEqual(datasets[0].SeriesInstanceUID, SERIES_UID_IN)
        self.assertEqual(datasets[0].NumberOfSeriesRelatedInstances, 2)

    def test_unknown_study_returns_404(self):
        """Un StudyInstanceUID inconnu -> 404 propre, sans appeler Orthanc."""
        url = reverse('qido-series', kwargs={'study_uid': '9.9.9'})
        self.assertEqual(self._get(url).status_code, 404)

    # ------------------------------- GET /studies/.../series/.../instances

    def test_series_not_in_album_returns_404(self):
        """The MR series exists in the DB, in the right study, but NOT in
        the token's album -> 404. This is search_instances' only safeguard."""
        url = reverse('qido-instances', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID_OUT})
        self.assertEqual(self._get(url).status_code, 404)
