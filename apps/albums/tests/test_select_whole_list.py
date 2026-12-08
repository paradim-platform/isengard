"""The "select all" of the album page past the loaded pages: every study of the list, and actions on a selection that large."""

from datetime import date
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.albums.services.study_filters import STUDY_PAGE_SIZE
from apps.core.models import Series, Study


class TestWholeListSelection(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        cls.sub_album = Album.objects.create(name='Sub-album', category='human', project=cls.project, parent=cls.album)
        cls.other_album = Album.objects.create(name='Other', category='acquisition', project=cls.project)

        # More than a page of studies: the select-all checkbox of the page only covers the first ones.
        cls.study_count = STUDY_PAGE_SIZE + 5
        cls.studies = Study.objects.bulk_create(
            Study(orthanc_id=f's{index:03}', uid=f'study{index:03}', date=date(2024, 1, 1), patient_id=f'P{index:03}') for index in range(cls.study_count)
        )
        series = Series.objects.bulk_create(Series(orthanc_id=f'r{index:03}', uid=f'series{index:03}', modality='CT', study=study) for index, study in enumerate(cls.studies))
        cls.album.series.add(*series)
        # A second series of the first study, held by another album only: not part of the selection.
        Series.objects.create(orthanc_id='foreign', uid='foreign', modality='PT', study=cls.studies[0])
        cls.other_album.series.add(Series.objects.get(uid='foreign'))
        # A series of the sub-album only, on a study of the parent album.
        cls.segmentation = Series.objects.create(orthanc_id='seg', uid='seg', modality='SEG', study=cls.studies[1])
        cls.sub_album.series.add(cls.segmentation)

    def setUp(self):
        self.client.force_login(self.steward)

    def _selection(self, album=None, **query):
        response = self.client.get(reverse('album_study_selection', args=[(album or self.album).album_id]), query)
        self.assertEqual(response.status_code, 200)
        return response.json()['studies']

    def test_lists_every_study_of_the_album_past_the_first_page(self):
        studies = self._selection()

        self.assertEqual(len(studies), self.study_count)
        self.assertEqual(studies[0], {'orthanc_id': 's000', 'patient_id': 'P000', 'series': [['series000', 'r000']]})

    def test_follows_the_filters_of_the_page(self):
        studies = self._selection(patient_id='P00')

        self.assertEqual([study['patient_id'] for study in studies], [f'P00{index}' for index in range(10)])

    def test_a_sub_album_selects_its_inherited_series_unless_only_its_own_are_listed(self):
        self.assertEqual(len(self._selection(self.sub_album)), self.study_count)
        self.assertEqual(self._selection(self.sub_album)[1]['series'], [['series001', 'r001'], ['seg', 'seg']])

        self.assertEqual(self._selection(self.sub_album, own='1'), [{'orthanc_id': 's001', 'patient_id': 'P001', 'series': [['seg', 'seg']]}])

    def test_an_album_the_user_does_not_see_is_not_found(self):
        self.client.force_login(self.outsider)

        response = self.client.get(reverse('album_study_selection', args=[self.album.album_id]))

        self.assertEqual(response.status_code, 404)

    def test_is_read_only(self):
        response = self.client.post(reverse('album_study_selection', args=[self.album.album_id]))

        self.assertEqual(response.status_code, 405)

    def test_the_page_offers_to_select_every_study_when_more_than_a_page_is_listed(self):
        url = reverse('album_studies', args=[self.album.album_id])

        response = self.client.get(url)

        self.assertContains(response, 'id="select-whole-list"')
        self.assertContains(response, f'Select all {self.study_count} studies of the album')
        self.assertContains(response, f'data-url="{reverse("album_study_selection", args=[self.album.album_id])}?"')

    def test_the_offer_carries_the_filters_of_the_list(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), {'patient_id': 'P0'})

        self.assertContains(response, 'Select all 55 studies matching the filters')
        self.assertContains(response, f'data-url="{reverse("album_study_selection", args=[self.album.album_id])}?patient_id=P0"')

    def test_no_offer_when_the_list_fits_in_a_page(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), {'patient_id': 'P00'})

        self.assertNotContains(response, 'id="select-whole-list"')


class TestLargeSelectionActions(TestCase):
    """A whole album is more series than a URL holds, and than the 1000 fields Django reads from a request."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        cls.destination = Album.objects.create(name='Destination', category='acquisition', project=project)
        study = Study.objects.create(orthanc_id='study', uid='1.2.3')
        cls.series = Series.objects.bulk_create(Series(orthanc_id=f'r{index}', uid=f'1.2.3.{index}', modality='CT', study=study) for index in range(1200))
        cls.album.series.add(*cls.series)

    def setUp(self):
        self.client.force_login(self.steward)
        self.uids = ','.join(series.uid for series in self.series)

    def test_removal_reads_the_selection_from_the_body(self):
        url = reverse('remove_series_from_album', args=[self.album.album_id])

        response = self.client.delete(url, urlencode({'selected_series': self.uids}), content_type='application/x-www-form-urlencoded')

        self.assertContains(response, '1200 series (1 study) removed from Album.')
        self.assertFalse(self.album.series.exists())

    def test_copy_takes_the_selection_as_a_single_field(self):
        url = reverse('copy_data_to_album', args=[self.album.album_id])

        response = self.client.post(url, {'album_transfer': self.destination.album_id, 'selected_series': self.uids})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.destination.series.count(), 1200)

    def test_the_actions_send_the_selection_as_a_single_field_and_the_removal_in_the_body(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertContains(response, '"selected_series": window.selectedSeries.join()')
        self.assertContains(response, 'hx-on::config-request="event.detail.useUrlParams = false"')
