"""Each study row of an album page opens the study in the viewer, without expanding it first, when a viewer is configured."""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.core.models import Series, Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_OFF, EXTERNAL_VIEWER_ON


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class TestStudyRowViewer(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(username='admin', password='x')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=Project.objects.create(name='Project'))
        cls.study = Study.objects.create(orthanc_id='study-row', uid='1.1', patient_id='P1')
        cls.album.series.add(Series.objects.create(orthanc_id='se-row', uid='1.1.1', modality='CT', study=cls.study))

    def setUp(self):
        self.client.force_login(self.user)

    def viewer_url(self) -> str:
        return reverse('open_viewer', kwargs={'album_id': self.album.album_id, 'study_id': self.study.orthanc_id})

    def test_the_row_links_the_viewer_of_the_study_in_this_album(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertContains(response, f'<a href="{self.viewer_url()}" target="_blank" rel="noopener"\nonclick="event.stopPropagation()"')

    def test_translated(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), HTTP_ACCEPT_LANGUAGE='de')

        self.assertContains(response, 'Die Studie im Viewer öffnen')

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_study_rows_hide_viewer_link_without_external_viewer(self):
        pages = (
            reverse('album_studies', args=[self.album.album_id]),
            reverse('study_series', args=[self.album.album_id, self.study.orthanc_id]),
            f'{reverse("search_studies")}?q=P1',
        )
        for url in pages:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, self.viewer_url())

    def test_series_cards_and_search_results_link_the_viewer(self):
        for url in (reverse('study_series', args=[self.album.album_id, self.study.orthanc_id]), f'{reverse("search_studies")}?q=P1'):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), self.viewer_url())
