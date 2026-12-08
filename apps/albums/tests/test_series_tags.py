"""The tags explorer of a study and its series (apps.albums.views.series.tags), and its buttons on the album page.

Orthanc is replaced by mocks of its service functions; the header itself is tested in apps.core.tests.test_dicom_header.
"""

import json
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.core.models import Series, Study

SERIES_INSTANCES = 'apps.core.services.orthanc.series_instances'
READ_INSTANCE_HEADER = 'apps.core.services.dicom_header.read_instance_header'

INSTANCES = [
    {'ID': 'instance-10', 'MainDicomTags': {'InstanceNumber': '10'}},
    {'ID': 'instance-2', 'MainDicomTags': {'InstanceNumber': '2'}},
    {'ID': 'instance-none', 'MainDicomTags': {}},
]
HEADER = {'fileSize': 1234, 'transferSyntax': None, 'meta': [], 'dataset': [], 'warnings': [], 'error': None}


class TestSeriesTags(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        cls.study = Study.objects.create(orthanc_id='study-1', uid='1.2.3', patient_name='DOE^JOHN')
        cls.series = Series.objects.create(orthanc_id='series-1', uid='1.2.3.1', modality='CT', description='Axial', study=cls.study)
        cls.sibling = Series.objects.create(orthanc_id='series-3', uid='1.2.3.3', modality='CT', description='', study=cls.study)
        cls.scout = Series.objects.create(orthanc_id='series-0', uid='1.2.3.0', modality='OT', description='Scout', study=cls.study)
        cls.album.series.add(cls.series, cls.sibling, cls.scout)

        cls.other_study = Study.objects.create(orthanc_id='study-2', uid='1.2.4')
        cls.series_of_other_study = Series.objects.create(orthanc_id='series-4', uid='1.2.4.1', modality='MR', study=cls.other_study)
        cls.album.series.add(cls.series_of_other_study)

        other_album = Album.objects.create(name='Other album', category='acquisition', project=Project.objects.create(name='Other'))
        cls.foreign_series = Series.objects.create(orthanc_id='series-2', uid='1.2.3.2', modality='MR', study=cls.study)
        other_album.series.add(cls.foreign_series)

    def setUp(self):
        self.client.force_login(self.steward)

    def _page_url(self, study_id=None, series=()):
        url = reverse('study_tags', args=[self.album.album_id, study_id or self.study.orthanc_id])
        return url + ''.join(f'{"&" if n else "?"}series={series_id}' for n, series_id in enumerate(series))

    def _instances_url(self, series_id=None):
        return reverse('series_tag_instances', args=[self.album.album_id, series_id or self.series.orthanc_id])

    def _instance_url(self, instance_id='instance-2', series_id=None):
        return reverse('instance_tags', args=[self.album.album_id, series_id or self.series.orthanc_id, instance_id])

    def test_page_lists_the_series_of_the_study_in_the_album(self):
        with patch(SERIES_INSTANCES, new=AsyncMock(return_value=INSTANCES)) as series_instances:
            response = self.client.get(self._page_url())

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'series_tags.html')
        # The instances are listed by the script, one series at a time.
        series_instances.assert_not_awaited()
        explorer = response.context['explorer']
        # Neither the series of another album nor those of another study: by modality, then description.
        self.assertEqual(
            explorer['series'],
            [{'id': 'series-3', 'label': 'CT · No description'}, {'id': 'series-1', 'label': 'CT · Axial'}, {'id': 'series-0', 'label': 'OT · Scout'}],
        )
        self.assertEqual(explorer['instancesUrl'], self._instances_url(explorer['seriesPlaceholder']))
        self.assertEqual(explorer['instanceUrl'], self._instance_url(explorer['instancePlaceholder'], explorer['seriesPlaceholder']))
        self.assertContains(response, 'albums/series_tags.js')

    def test_page_shows_only_the_requested_series(self):
        response = self.client.get(self._page_url(series=[self.scout.orthanc_id, self.series.orthanc_id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual([s['id'] for s in response.context['explorer']['series']], ['series-1', 'series-0'])

    def test_page_with_a_series_of_another_study_is_not_found(self):
        response = self.client.get(self._page_url(series=[self.series.orthanc_id, self.series_of_other_study.orthanc_id]))

        self.assertEqual(response.status_code, 404)

    def test_page_with_a_series_of_another_album_is_not_found(self):
        response = self.client.get(self._page_url(series=[self.foreign_series.orthanc_id]))

        self.assertEqual(response.status_code, 404)

    def test_page_of_a_study_of_another_album_is_not_found(self):
        study = Study.objects.create(orthanc_id='study-3', uid='1.2.5')
        Album.objects.get(name='Other album').series.add(Series.objects.create(orthanc_id='series-5', uid='1.2.5.1', modality='CT', study=study))

        response = self.client.get(self._page_url(study.orthanc_id))

        self.assertEqual(response.status_code, 404)

    def test_page_of_an_album_not_visible_is_not_found(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self._page_url())

        self.assertEqual(response.status_code, 404)

    def test_page_and_script_texts_follow_the_language(self):
        response = self.client.get(self._page_url(), headers={'accept-language': 'fr'})

        self.assertContains(response, 'Tout déplier')
        explorer = response.context['explorer']
        self.assertEqual(explorer['series'][0]['label'], 'CT · Aucune description')
        strings = explorer['strings']
        self.assertEqual(strings['keyword'], 'Mot-clé')
        self.assertEqual(strings['hintSeries'], 'série précédente / suivante')
        self.assertEqual(strings['items'], {'one': '%(count)s item', 'other': '%(count)s items'})
        self.assertEqual(strings['matches'], {'one': '%(count)s résultat', 'other': '%(count)s résultats'})

    def test_series_page_redirects_to_its_study_restricted_to_it(self):
        response = self.client.get(reverse('series_tags', args=[self.album.album_id, self.series.orthanc_id]) + '?instance=instance-2')

        self.assertRedirects(response, self._page_url(series=[self.series.orthanc_id]) + '&instance=instance-2', fetch_redirect_response=False)

    def test_series_page_of_a_series_of_another_album_is_not_found(self):
        response = self.client.get(reverse('series_tags', args=[self.album.album_id, self.foreign_series.orthanc_id]))

        self.assertEqual(response.status_code, 404)

    def test_instances_are_listed_by_instance_number(self):
        with patch(SERIES_INSTANCES, new=AsyncMock(return_value=INSTANCES)) as series_instances:
            response = self.client.get(self._instances_url(), headers={'accept-language': 'fr'})

        self.assertEqual(response.status_code, 200)
        series_instances.assert_awaited_once_with(self.series.orthanc_id)
        self.assertEqual(
            json.loads(response.content),
            {'instances': [{'id': 'instance-2', 'label': 'Instance 2'}, {'id': 'instance-10', 'label': 'Instance 10'}, {'id': 'instance-none', 'label': '#3'}]},
        )
        self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_instances_of_a_series_of_another_album_are_not_listed(self):
        with patch(SERIES_INSTANCES, new=AsyncMock(return_value=INSTANCES)) as series_instances:
            response = self.client.get(self._instances_url(self.foreign_series.orthanc_id))

        self.assertEqual(response.status_code, 404)
        series_instances.assert_not_awaited()

    def test_instance_header_is_served_as_json(self):
        with patch(SERIES_INSTANCES, new=AsyncMock(return_value=INSTANCES)), patch(READ_INSTANCE_HEADER, new=AsyncMock(return_value=HEADER)) as read_header:
            response = self.client.get(self._instance_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), HEADER)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        read_header.assert_awaited_once_with('instance-2')

    def test_instance_of_another_series_is_not_read(self):
        series_instances = AsyncMock(return_value=INSTANCES)
        with patch(SERIES_INSTANCES, new=series_instances), patch(READ_INSTANCE_HEADER, new=AsyncMock(return_value=HEADER)) as read_header:
            response = self.client.get(self._instance_url('instance-of-another-series'))

        self.assertEqual(response.status_code, 404)
        read_header.assert_not_awaited()
        # The cached list of the series may predate the instance: it is listed again before refusing it.
        self.assertEqual(series_instances.await_args_list[-1].kwargs, {'fresh': True})

    def test_instance_of_a_series_of_another_album_is_not_read(self):
        with patch(SERIES_INSTANCES, new=AsyncMock(return_value=INSTANCES)), patch(READ_INSTANCE_HEADER, new=AsyncMock(return_value=HEADER)) as read_header:
            response = self.client.get(self._instance_url(series_id=self.foreign_series.orthanc_id))

        self.assertEqual(response.status_code, 404)
        read_header.assert_not_awaited()

    def test_album_page_has_the_tags_buttons(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertContains(response, 'id="series-tags-btn"')
        self.assertContains(response, reverse('study_tags', args=[self.album.album_id, '__study__']))
        self.assertContains(response, f'data-study-orthanc-id="{self.study.orthanc_id}"')
        # The whole study, from its row.
        self.assertContains(response, f'href="{self._page_url()}"')
