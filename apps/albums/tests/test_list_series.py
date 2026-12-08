from datetime import date
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, Project
from apps.core.models import Series, Study
from apps.core.services.orthanc import OrthancUnavailable

SERIES_STATISTICS = 'apps.core.services.orthanc.series_statistics'
THUMBNAIL = 'apps.core.services.orthanc.render_thumbnail'


def _mock_orthanc(count=0, thumbnail=b'\xff\xd8\xff'):
    """Patch the Orthanc service: the series has ``count`` instances, its thumbnail is ``thumbnail``."""
    statistics = patch(SERIES_STATISTICS, new_callable=AsyncMock, return_value={'CountInstances': count, 'DicomDiskSize': str(count * 1000)})
    thumb = patch(THUMBNAIL, new_callable=AsyncMock, return_value=thumbnail)
    return statistics, thumb


class TestListSeries(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.project = Project.objects.create(name='Test Project')
        cls.project.stewards.add(cls.steward)
        cls.study = Study.objects.create(
            orthanc_id='1',
            uid='study1',
            date=date.today(),
            time='12:00:00',
            description='IRM cérébrale, neuro-crâne',
            patient_id='5Yp0E',
            patient_name='BRAINIX',
        )
        cls.series = Series.objects.create(
            orthanc_id='1',
            uid='series1',
            date=date.today(),
            time='12:00:00',
            modality='CT',
            description='Axial',
            study=cls.study,
        )
        cls.album = Album.objects.create(
            name='Test1',
            description='Test1',
            public=True,
            category='acquisition',
            project=cls.project,
        )
        cls.album.series.add(cls.series)

        cls.private_album = Album.objects.create(
            name='Private1',
            description='Private1',
            public=False,
            category='acquisition',
            project=cls.project,
        )
        cls.private_album.series.add(cls.series)

    def setUp(self):
        self.client.force_login(self.steward)

    def _study_url(self, album_id=None, study_id=None):
        return reverse(
            'study_series',
            kwargs={
                'album_id': album_id or self.album.album_id,
                'study_id': study_id or self.study.orthanc_id,
            },
        )

    def test_requires_login(self):
        self.client.logout()
        response = self.client.get(self._study_url())
        self.assertEqual(response.status_code, 302)

    def test_uses_correct_template(self):
        instances, thumb = _mock_orthanc()
        with instances, thumb:
            response = self.client.get(self._study_url())
        self.assertTemplateUsed(response, 'partials/study_series.html')

    def test_displays_series_of_study(self):
        instances, thumb = _mock_orthanc()
        with instances, thumb:
            response = self.client.get(self._study_url())
        self.assertEqual(response.status_code, 200)
        series = response.context['series']
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0].modality, 'CT')
        self.assertEqual(series[0].description, 'Axial')

    def test_instance_count_comes_from_orthanc_until_checked(self):
        # Never checked against Orthanc (the counters of an existing series after the migration): Orthanc tells, and the
        # counters are saved as checked.
        instances, thumb = _mock_orthanc(count=303)
        with instances as statistics, thumb:
            response = self.client.get(self._study_url())
        self.assertEqual(response.context['series'][0].instances_count, 303)
        statistics.assert_awaited_once_with(self.series.orthanc_id)
        self.series.refresh_from_db()
        self.assertEqual((self.series.instance_count, self.series.size_bytes), (303, 303000))
        self.assertIsNotNone(self.series.counters_synced_at)

    def test_checked_instance_count_needs_no_orthanc_call(self):
        Series.objects.filter(pk=self.series.pk).update(instance_count=42, counters_synced_at=timezone.now())
        instances, thumb = _mock_orthanc(count=303)
        with instances as statistics, thumb:
            response = self.client.get(self._study_url())
        self.assertEqual(response.context['series'][0].instances_count, 42)
        statistics.assert_not_awaited()

    def test_orthanc_unavailable_degrades_gracefully(self):
        with patch(SERIES_STATISTICS, new_callable=AsyncMock, side_effect=OrthancUnavailable('down')):
            response = self.client.get(self._study_url())
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context['series'][0].instances_count)
        # An outage resets nothing: still to be checked.
        self.series.refresh_from_db()
        self.assertIsNone(self.series.counters_synced_at)

    def test_album_not_visible_returns_404(self):
        self.client.force_login(self.outsider)
        instances, thumb = _mock_orthanc()
        with instances, thumb:
            response = self.client.get(self._study_url(album_id=self.private_album.album_id))
        self.assertEqual(response.status_code, 404)

    def test_thumbnail_is_served_by_the_url_of_the_page(self):
        instances, thumb = _mock_orthanc(thumbnail=b'IMG-BYTES')
        with instances, thumb as mock_thumbnail:
            url = self.client.get(self._study_url()).context['series'][0].thumbnail_url
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertEqual(response.content, b'IMG-BYTES')
        mock_thumbnail.assert_awaited_once_with(self.series.orthanc_id)
