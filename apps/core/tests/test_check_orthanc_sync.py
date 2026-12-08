"""``manage.py check_orthanc_sync``: the studies and series of Isengard that Orthanc no longer holds, reported read-only."""

from io import StringIO
from unittest.mock import AsyncMock, patch

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from apps.albums.models import Album, Project
from apps.core.models import Series, Study

ALL_SERIES = 'apps.core.services.orthanc.all_series_ids'
ALL_STUDIES = 'apps.core.services.orthanc.all_study_ids'


class TestCheckOrthancSync(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Project')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        cls.cohort = Album.objects.create(name='Cohort', category='human', project=project)
        cls.study = Study.objects.create(orthanc_id='study-a', uid='1.1', patient_id='SECRET-ID', patient_name='DOE^JOHN')
        cls.kept = Series.objects.create(orthanc_id='series-a', uid='1.1.1', modality='CT', study=cls.study)
        cls.lost = Series.objects.create(orthanc_id='series-b', uid='1.1.2', modality='SEG', study=cls.study)
        cls.album.series.add(cls.kept, cls.lost)
        cls.cohort.series.add(cls.lost)

    def run_command(self, series: list[str], studies: list[str], *args) -> str:
        out = StringIO()
        with patch(ALL_SERIES, new_callable=AsyncMock, return_value=series), patch(ALL_STUDIES, new_callable=AsyncMock, return_value=studies):
            call_command('check_orthanc_sync', *args, stdout=out)
        return out.getvalue()

    def test_everything_in_orthanc(self):
        output = self.run_command(['series-a', 'series-b', 'series-other'], ['study-a'])

        self.assertIn('Orthanc: 1 studies, 3 series. Isengard: 1 studies, 2 series.', output)
        self.assertIn('Series missing from Orthanc: 0.', output)
        self.assertIn('Series of Orthanc that Isengard does not list: 1.', output)
        self.assertIn('Every study and series of Isengard is in Orthanc.', output)

    def test_a_series_missing_from_orthanc_is_listed_with_its_albums_and_fails_the_command(self):
        out = StringIO()
        with (
            patch(ALL_SERIES, new_callable=AsyncMock, return_value=['series-a']),
            patch(ALL_STUDIES, new_callable=AsyncMock, return_value=['study-a']),
            self.assertRaisesMessage(CommandError, '1 series and 0 studies of Isengard are missing from Orthanc.'),
        ):
            call_command('check_orthanc_sync', stdout=out)

        output = out.getvalue()
        self.assertIn('Series missing from Orthanc: 1.', output)
        albums = ', '.join(sorted([self.album.album_id, self.cohort.album_id]))
        self.assertIn(f'  1.1.2 (Orthanc series-b), albums: {albums}', output)

    def test_a_missing_study_is_listed(self):
        with self.assertRaises(CommandError):
            self.run_command(['series-a', 'series-b'], [])

    def test_never_prints_patient_data(self):
        out = StringIO()
        with patch(ALL_SERIES, new_callable=AsyncMock, return_value=[]), patch(ALL_STUDIES, new_callable=AsyncMock, return_value=[]), self.assertRaises(CommandError):
            call_command('check_orthanc_sync', stdout=out)

        self.assertNotIn('SECRET-ID', out.getvalue())
        self.assertNotIn('DOE', out.getvalue())

    def test_limit_caps_the_listed_series_not_the_counts(self):
        out = StringIO()
        with patch(ALL_SERIES, new_callable=AsyncMock, return_value=[]), patch(ALL_STUDIES, new_callable=AsyncMock, return_value=['study-a']), self.assertRaises(CommandError):
            call_command('check_orthanc_sync', '--limit', '1', stdout=out)

        output = out.getvalue()
        self.assertIn('Series missing from Orthanc: 2.', output)
        self.assertIn('1.1.1 (Orthanc series-a)', output)
        self.assertNotIn('1.1.2 (Orthanc series-b)', output)
        self.assertIn('… and 1 more (--limit).', output)

    def test_series_held_by_no_album_are_counted(self):
        self.album.series.remove(self.kept)

        output = self.run_command(['series-a', 'series-b'], ['study-a'])

        self.assertIn('Series of Isengard held by no album: 1.', output)

    def test_changes_nothing(self):
        with self.assertRaises(CommandError):
            self.run_command([], [])

        self.assertEqual(Series.objects.count(), 2)
        self.assertEqual(set(self.album.series.all()), {self.kept, self.lost})

    @override_settings(ORTHANC={'ORTHANC_URL': 'http://127.0.0.1:9', 'ORTHANC_USERNAME': '', 'ORTHANC_PASSWORD': ''})
    def test_orthanc_unreachable_fails_with_a_message(self):
        with self.assertRaisesMessage(CommandError, 'Orthanc could not be read'):
            call_command('check_orthanc_sync', stdout=StringIO())


STATISTICS = 'apps.core.services.orthanc.series_statistics'


class TestReconcileCounters(TestCase):
    """DB-03: ``--reconcile`` sets the series' counters to what Orthanc says. Local writes only."""

    @classmethod
    def setUpTestData(cls):
        study = Study.objects.create(orthanc_id='rs', uid='2.1')
        cls.series = [Series.objects.create(orthanc_id=f'rs-{i}', uid=f'2.1.{i}', modality='CT', study=study) for i in range(5)]

    def run_command(self, *args, statistics=None) -> str:
        out = StringIO()

        async def series_statistics(orthanc_id):
            if statistics is not None:
                return await statistics(orthanc_id)
            return {'CountInstances': int(orthanc_id[-1]) + 1, 'DicomDiskSize': str(1000 * (int(orthanc_id[-1]) + 1))}

        with (
            patch(ALL_SERIES, new_callable=AsyncMock, return_value=[s.orthanc_id for s in self.series]),
            patch(ALL_STUDIES, new_callable=AsyncMock, return_value=['rs']),
            patch(STATISTICS, new=series_statistics),
        ):
            call_command('check_orthanc_sync', '--reconcile', *args, stdout=out)
        return out.getvalue()

    def test_reconciles_one_batch_of_the_series_never_checked(self):
        output = self.run_command('--batch', '3')

        self.assertIn('Counters reconciled with Orthanc: 3 series, 0 that Orthanc could not describe.', output)
        checked = Series.objects.filter(counters_synced_at__isnull=False)
        self.assertEqual(checked.count(), 3)
        self.assertEqual({(s.instance_count, s.size_bytes) for s in checked}, {(1, 1000), (2, 2000), (3, 3000)})

    def test_all_reconciles_every_series_batch_after_batch(self):
        Series.objects.filter(pk=self.series[0].pk).update(instance_count=99, counters_synced_at='2026-11-08T00:00:00Z')

        output = self.run_command('--all', '--batch', '2')

        self.assertIn('Counters reconciled with Orthanc: 5 series', output)
        self.assertEqual(Series.objects.get(pk=self.series[0].pk).instance_count, 1)

    def test_recently_checked_series_are_left_alone(self):
        from django.utils import timezone

        Series.objects.update(instance_count=7, counters_synced_at=timezone.now())

        self.assertIn('Counters reconciled with Orthanc: 0 series', self.run_command())
        self.assertEqual(set(Series.objects.values_list('instance_count', flat=True)), {7})

    def test_a_series_orthanc_cannot_describe_keeps_its_counters(self):
        from apps.core.services.orthanc import OrthancNotFound

        async def statistics(orthanc_id):
            if orthanc_id == 'rs-0':
                raise OrthancNotFound(orthanc_id)
            return {'CountInstances': 4, 'DicomDiskSize': '4'}

        output = self.run_command('--all', statistics=statistics)

        self.assertIn('Counters reconciled with Orthanc: 4 series, 1 that Orthanc could not describe.', output)
        self.assertIsNone(Series.objects.get(pk=self.series[0].pk).counters_synced_at)
