from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.core.models import Series, Study


class TestProjectStatistics(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x', email='steward@example.com')
        cls.algo_admin = User.objects.create_user(username='algo_admin', password='x', email='algo.admin@example.com')

        cls.project = Project.objects.create(name='Stats Project')
        cls.project.stewards.add(cls.steward)

        # --- Source data: 2 studies, 3 series, modalities MR x2 / CT x1 ---
        # study1 and study2 belong to the same patient P1; study3 (algo) to patient P2.
        cls.study1 = Study.objects.create(orthanc_id='s1', uid='study1', date=date.today(), time='12:00:00', patient_id='P1')
        cls.study2 = Study.objects.create(orthanc_id='s2', uid='study2', date=date.today(), time='12:00:00', patient_id='P1')

        source_series = [
            Series.objects.create(orthanc_id='o1', uid='series1', date=date.today(), time='12:00:00', modality='MR', study=cls.study1),
            Series.objects.create(orthanc_id='o2', uid='series2', date=date.today(), time='12:00:00', modality='MR', study=cls.study1),
            Series.objects.create(orthanc_id='o3', uid='series3', date=date.today(), time='12:00:00', modality='CT', study=cls.study2),
        ]
        cls.acquisition = Album.objects.create(name='Acquisition', category=Album.Category.ACQUISITION, project=cls.project)
        cls.acquisition.series.set(source_series)

        # --- Algorithm-results album, with its own steward and one series ---
        cls.algo_study = Study.objects.create(orthanc_id='s3', uid='study3', date=date.today(), time='12:00:00', patient_id='P2')
        cls.algo_series = Series.objects.create(orthanc_id='o4', uid='series4', date=date.today(), time='12:00:00', modality='SEG', study=cls.algo_study)
        cls.algo = Album.objects.create(name='Algo A', category=Album.Category.ALGO, project=cls.project)
        cls.algo.stewards.add(cls.algo_admin)
        cls.algo.series.add(cls.algo_series)

    def setUp(self):
        self.client.force_login(self.steward)

    def _get_statistics(self, category=Album.Category.ACQUISITION):
        url = reverse('list_project_albums', kwargs={'project_id': self.project.id})
        response = self.client.get(url, {'category': category})
        self.assertEqual(response.status_code, 200)
        return response.context['statistics']

    def test_default_category_is_all(self):
        url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

        response = self.client.get(url)
        stats = response.context['statistics']

        self.assertEqual(response.context['selected_category'], 'all')
        self.assertEqual(response.context['category_choices'][0][0], 'all')
        # Acquisition (P1, 2 studies, 3 series) + algo (P2, 1 study, 1 series).
        self.assertEqual(stats.patient_count, 2)
        self.assertEqual(stats.study_count, 3)
        self.assertEqual(stats.series_count, 4)
        self.assertEqual({m['modality']: m['count'] for m in stats.modalities}, {'MR': 2, 'CT': 1, 'SEG': 1})

    def test_all_counts_a_series_shared_by_two_albums_once(self):
        self.algo.series.add(*self.acquisition.series.all())

        stats = self._get_statistics('all')

        self.assertEqual(stats.study_count, 3)
        self.assertEqual(stats.series_count, 4)

    def test_source_counts_only_cover_acquisition_albums(self):
        stats = self._get_statistics()

        # The algo album's SEG series (patient P2) must not inflate the source counters.
        self.assertEqual(stats.study_count, 2)
        self.assertEqual(stats.series_count, 3)

    def test_category_dropdown_targets_selected_category(self):
        url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

        response = self.client.get(url, {'category': Album.Category.ALGO})
        stats = response.context['statistics']

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['selected_category'], Album.Category.ALGO)

        self.assertEqual(stats.series_count, 1)
        self.assertEqual({m['modality']: m['count'] for m in stats.modalities}, {'SEG': 1})

    def test_invalid_category_falls_back_to_all(self):
        url = reverse('list_project_albums', kwargs={'project_id': self.project.id})

        response = self.client.get(url, {'category': 'bogus'})

        self.assertEqual(response.context['selected_category'], 'all')
        self.assertEqual(response.context['statistics'].series_count, 4)

    def test_patient_count_deduplicates_and_ignores_algo_and_blank(self):
        # study1 + study2 = same patient P1 -> 1 distinct patient on the source side.
        blank = Study.objects.create(orthanc_id='s9', uid='study9', date=date.today(), time='12:00:00', patient_id='')
        blank_series = Series.objects.create(orthanc_id='o9', uid='series9', date=date.today(), time='12:00:00', modality='MR', study=blank)
        self.acquisition.series.add(blank_series)

        stats = self._get_statistics()

        self.assertEqual(stats.patient_count, 1)

    def test_modalities_breakdown(self):
        stats = self._get_statistics()

        breakdown = {modality['modality']: modality['count'] for modality in stats.modalities}
        self.assertEqual(breakdown, {'MR': 2, 'CT': 1})

    def test_hidden_albums_are_not_counted(self):
        """A non-admin member does not see the series of private albums.

        The project is made public so the user can reach the page, but the albums
        stay private: they must therefore not be counted.
        """
        self.project.public = True
        self.project.save()

        member = User.objects.create_user(username='member', password='x', email='member@example.com')
        self.client.force_login(member)

        stats = self._get_statistics('all')

        self.assertEqual(stats.patient_count, 0)
        self.assertEqual(stats.study_count, 0)
        self.assertEqual(stats.series_count, 0)
        self.assertEqual(stats.modalities, [])


class TestProjectStatisticsCache(TestCase):
    """PERF-03: the statistics are cached in the shared cache by set of albums seen, and a write to the series of an album
    of the project gives them a new version."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='cache-steward', password='x')
        cls.project = Project.objects.create(name='Cached Project')
        cls.project.stewards.add(cls.steward)
        cls.study = Study.objects.create(orthanc_id='cs1', uid='cache-study1', patient_id='SECRET-PATIENT')
        cls.series = [Series.objects.create(orthanc_id=f'co{i}', uid=f'cache-series{i}', modality='CT', study=cls.study) for i in range(3)]
        cls.album = Album.objects.create(name='Cached album', category=Album.Category.ACQUISITION, project=cls.project)
        cls.album.series.set(cls.series[:2])
        cls.other = Album.objects.create(name='Other album', category=Album.Category.ACQUISITION, project=cls.project)

    def _statistics(self):
        from asgiref.sync import async_to_sync

        from apps.albums.services.project_stats import get_project_statistics

        return async_to_sync(get_project_statistics)(self.project, self.steward)

    def _touch(self, album):
        from asgiref.sync import async_to_sync

        from apps.albums.services import activity

        async_to_sync(activity.touch_album)(album)

    def test_second_call_reads_the_cache(self):
        self.assertEqual(self._statistics().series_count, 2)
        self.album.series.add(self.series[2])  # not through a service: the cached statistics are not told
        self.assertEqual(self._statistics().series_count, 2)

    def test_touch_album_gives_a_new_version(self):
        self._statistics()
        self.album.series.add(self.series[2])
        self._touch(self.album)
        self.assertEqual(self._statistics().series_count, 3)

    def test_removal_service_gives_a_new_version(self):
        from asgiref.sync import async_to_sync

        from apps.albums.services.removal import remove_series

        self.assertEqual(self._statistics().series_count, 2)
        async_to_sync(remove_series)(self.album, [self.series[0]])
        self.assertEqual(self._statistics().series_count, 1)

    def test_copy_view_gives_a_new_version(self):
        self.assertEqual(self._statistics().series_count, 2)
        self.client.force_login(self.steward)
        response = self.client.post(
            reverse('copy_data_to_album', kwargs={'album_id': self.album.album_id}),
            {'album_transfer': self.other.album_id, 'selected_series': ','.join(s.uid for s in self.series[:2])},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.other.series.count(), 2)
        # Same series, held by two albums: counted once, but recomputed (the album set is the same, the version changed).
        self.assertEqual(self._statistics().series_count, 2)

    def test_ingestion_gives_a_new_version_when_it_links_a_series(self):
        import io
        from unittest.mock import patch

        from asgiref.sync import async_to_sync

        from apps.core.services.ingestion import ingest_instance
        from apps.core.tests.test_ingestion import STORE_IN_ORTHANC, _dicom_bytes, _stored

        def ingest(series_uid, series_orthanc_id, status='Success'):
            dicom = io.BytesIO(_dicom_bytes(self.study.uid, series_uid, f'{series_uid}.1'))
            with patch(STORE_IN_ORTHANC, return_value={**_stored(self.study.orthanc_id, series_orthanc_id), 'Status': status}):
                return async_to_sync(ingest_instance)(dicom, album=self.album, actor=self.steward)

        self.assertEqual(self._statistics().series_count, 2)
        self.assertTrue(ingest('cache-new-series', 'co-new').ok)
        self.assertEqual(self._statistics().series_count, 3)
        # A new instance of a series the album holds changes no statistics: no new version.
        with patch('apps.albums.services.activity.touch_projects') as touch_projects:
            self.assertTrue(ingest('cache-new-series', 'co-new').ok)
        touch_projects.assert_not_called()

    def test_cache_keys_hold_no_patient_data(self):
        from django.db import connection

        self._statistics()
        with connection.cursor() as cursor:
            cursor.execute('SELECT cache_key FROM isengard_shared_cache')
            keys = [row[0] for row in cursor.fetchall()]
        self.assertTrue(any('project-stats:' in key for key in keys))
        self.assertFalse([key for key in keys if 'SECRET' in key or 'cache-study' in key])
