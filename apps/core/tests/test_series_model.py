"""BUG-6 (#114): Series.save() forwards its arguments to Django and accepts a series without a modality."""

from asgiref.sync import async_to_sync
from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from pydicom.dataset import Dataset

from apps.albums.models import Album, Project
from apps.core.models import Series, Study
from apps.core.services.ingestion import link_stored_instance


class TestSeriesSave(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.study = Study.objects.create(orthanc_id='orthanc-study', uid='1.2.826.0.2.1', patient_id='PAT')

    def _series(self, **kwargs) -> Series:
        fields = {'orthanc_id': 'orthanc-series', 'uid': '1.2.826.0.2.1.1', 'modality': 'CT', 'study': self.study}
        return Series(**(fields | kwargs))

    def _update_queries(self, captured: CaptureQueriesContext) -> list[str]:
        return [query['sql'] for query in captured.captured_queries if query['sql'].startswith('UPDATE')]

    def test_update_fields_only_updates_those_columns(self):
        series = self._series()
        series.save()
        series.description = 'New description'

        with CaptureQueriesContext(connection) as captured:
            series.save(update_fields=['description'])

        [update] = self._update_queries(captured)
        set_clause = update.split(' SET ', 1)[1].split(' WHERE ', 1)[0]
        self.assertIn('"description"', set_clause)
        self.assertNotIn('"modality"', set_clause)
        self.assertNotIn('"uid"', set_clause)
        self.assertEqual(Series.objects.get(pk=series.pk).description, 'New description')

    def test_asave_update_fields_only_updates_those_columns(self):
        series = self._series()
        series.save()
        series.description = 'New description'

        with CaptureQueriesContext(connection) as captured:
            async_to_sync(series.asave)(update_fields=['description'])

        [update] = self._update_queries(captured)
        self.assertNotIn('"modality"', update.split(' WHERE ', 1)[0])

    def test_force_insert_is_forwarded(self):
        series = self._series()
        series.save()

        with self.assertRaises(IntegrityError):
            series.save(force_insert=True)

    def test_missing_modality_is_stored_empty(self):
        series = self._series(modality=None)
        series.save()

        self.assertEqual(Series.objects.get(pk=series.pk).modality, '')

    def test_modality_is_stripped(self):
        series = self._series(modality=' MR ')
        series.save()

        self.assertEqual(Series.objects.get(pk=series.pk).modality, 'MR')


class TestIngestionWithoutModality(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Modality Project')
        cls.album = Album.objects.create(name='Target', category='acquisition', project=project)

    async def test_instance_without_modality_tag_is_linked_with_an_empty_modality(self):
        dataset = Dataset()
        dataset.PatientID = 'PAT-no-modality'
        dataset.StudyInstanceUID = '1.2.826.0.2.2'
        dataset.SeriesInstanceUID = '1.2.826.0.2.2.1'
        dataset.SOPInstanceUID = '1.2.826.0.2.2.1.1'
        stored = {
            'ID': 'orthanc-instance',
            'ParentPatient': 'orthanc-patient',
            'ParentStudy': 'orthanc-study-no-modality',
            'ParentSeries': 'orthanc-series-no-modality',
            'Path': '/instances/orthanc-instance',
            'Status': 'Success',
        }

        series, _ = await link_stored_instance(dataset, stored, self.album)

        self.assertEqual((await Series.objects.aget(pk=series.pk)).modality, '')
        self.assertTrue(await self.album.series.filter(pk=series.pk).aexists())
