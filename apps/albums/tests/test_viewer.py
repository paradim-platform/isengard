"""The album pages' viewer (apps.albums.views.series.viewer) is the external viewer only.

With the external viewer configured, ``open_viewer`` redirects to its launch (apps.external_viewer.tests.test_views.OpenStudyTests
covers the launch itself). Without it, the album pages show no viewer link and ``open_viewer`` answers 404. No album token
is ever created to open a study.
"""

from http import HTTPStatus
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import NoReverseMatch, reverse

from apps.albums.models import Album, Project
from apps.albums.models.token import Token
from apps.core.models.series import Series
from apps.core.models.study import Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_OFF, EXTERNAL_VIEWER_ON, EXTERNAL_VIEWER_URL

PASSWORD = 'pw'


class OpenViewerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.steward = User.objects.create_user(username='steward', password=PASSWORD)
        cls.outsider = User.objects.create_user(username='outsider', password=PASSWORD)

        project = Project.objects.create(name='Viewer project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category=Album.Category.HUMAN, project=project)
        cls.study = Study.objects.create(orthanc_id='orthanc-study', uid='1.2.840.100000.1')
        cls.album.series.add(Series.objects.create(orthanc_id='orthanc-series', uid='1.2.840.100000.1.1', modality='CT', study=cls.study))

    def open_viewer(self, study_id: str | None = None):
        return self.client.get(reverse('open_viewer', kwargs={'album_id': self.album.album_id, 'study_id': study_id or self.study.orthanc_id}))

    def test_anonymous_is_redirected_to_login(self):
        response = self.open_viewer()

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertIn('login', response.url)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    def test_open_viewer_redirects_to_external_viewer(self):
        self.client.login(username='steward', password=PASSWORD)

        response = self.open_viewer()

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        url = urlsplit(response.url)
        self.assertEqual(f'{url.scheme}://{url.netloc}{url.path}', EXTERNAL_VIEWER_URL)
        self.assertFalse(Token.objects.exists())

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_open_viewer_404_without_external_viewer(self):
        self.client.login(username='steward', password=PASSWORD)

        self.assertEqual(self.open_viewer().status_code, HTTPStatus.NOT_FOUND)
        self.assertFalse(Token.objects.exists())

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    def test_outsider_gets_404(self):
        self.client.login(username='outsider', password=PASSWORD)

        self.assertEqual(self.open_viewer().status_code, HTTPStatus.NOT_FOUND)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    def test_unknown_study_gets_404(self):
        self.client.login(username='steward', password=PASSWORD)

        self.assertEqual(self.open_viewer('does-not-exist').status_code, HTTPStatus.NOT_FOUND)

    def test_viewer_assets_route_is_gone(self):
        with self.assertRaises(NoReverseMatch):
            reverse('viewer_assets', kwargs={'subpath': 'viewer'})

        self.client.login(username='steward', password=PASSWORD)
        self.assertEqual(self.client.get('/viewer/ohif/viewer').status_code, HTTPStatus.NOT_FOUND)
