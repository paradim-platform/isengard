"""A frozen album's series never change: no new instance of them is ingested, through any album."""

import io
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, Project
from apps.core.models import Series, Study
from apps.core.services.ingestion import ingest_instance
from apps.core.tests.test_ingestion import DELETE_FROM_ORTHANC, STORE_IN_ORTHANC, _dicom_bytes, _stored

User = get_user_model()

STUDY_UID, SERIES_UID = '1.2.826.9.1', '1.2.826.9.1.1'


class FrozenSeriesIngestionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(username='admin', password='x')
        project = Project.objects.create(name='Frozen ingestion')
        cls.live = Album.objects.create(name='Live', project=project)
        cls.frozen = Album.objects.create(name='Frozen', category='snapshot', project=project, frozen_at=timezone.now())
        study = Study.objects.create(orthanc_id='orthanc-study-9', uid=STUDY_UID)
        cls.series = Series.objects.create(orthanc_id='orthanc-series-9', uid=SERIES_UID, study=study)
        cls.live.series.add(cls.series)
        cls.frozen.series.add(cls.series)

    async def _ingest(self, status: str):
        stored = _stored('orthanc-study-9', 'orthanc-series-9', 'i-new') | {'Status': status}
        content = _dicom_bytes(STUDY_UID, SERIES_UID, '1.2.826.9.1.1.7')
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=stored), patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock) as delete:
            result = await ingest_instance(io.BytesIO(content), album=self.live, actor=self.user)
        return result, delete

    async def test_new_instance_of_a_frozen_series_is_refused_through_a_live_album(self):
        with self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            result, delete = await self._ingest('Success')

        self.assertFalse(result.ok)
        self.assertIn('frozen', result.message)
        delete.assert_awaited_once()

    async def test_instance_already_stored_is_accepted(self):
        result, delete = await self._ingest('AlreadyStored')

        self.assertTrue(result.ok)
        delete.assert_not_awaited()
