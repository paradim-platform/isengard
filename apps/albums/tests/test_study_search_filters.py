"""The modality and date filters of the study search (/search/): alone or with words, within the albums the user sees."""

from datetime import date

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.study_search import SearchFilters, search_studies, searchable_modalities
from apps.core.models import Series, Study


class SearchFiltersTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='reader', password='x')
        project = Project.objects.create(name='Neuro')
        ProjectMembership.objects.create(project=project, user=cls.user)
        cls.album = Album.objects.create(name='Brain', category='acquisition', project=project)
        AlbumMembership.objects.create(album=cls.album, user=cls.user)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=project)

        cls.mr = Study.objects.create(orthanc_id='s-mr', uid='1.1', patient_id='PAT-1', date=date(2023, 3, 1))
        cls.pt = Study.objects.create(orthanc_id='s-pt', uid='1.2', patient_id='PAT-2', date=date(2024, 7, 1))
        cls.album.series.add(
            Series.objects.create(orthanc_id='se-mr', uid='1.1.1', modality='MR', study=cls.mr),
            Series.objects.create(orthanc_id='se-pt', uid='1.2.1', modality='PT', study=cls.pt),
        )
        # A CT series of the MR study, in an album the user does not see: it must not make the study a CT study.
        cls.hidden.series.add(Series.objects.create(orthanc_id='se-ct', uid='1.1.2', modality='CT', study=cls.mr))

    def uids(self, query: str = '', **filters) -> list[str]:
        hits, _ = async_to_sync(search_studies)(self.user, query, filters=SearchFilters(**filters))
        return [hit.study.uid for hit in hits]


class TestSearchFilters(SearchFiltersTestCase):
    def test_modalities_alone(self):
        self.assertEqual(self.uids(modalities=('PT',)), ['1.2'])
        self.assertEqual(self.uids(modalities=('MR', 'PT')), ['1.1', '1.2'])

    def test_a_modality_held_by_an_album_the_user_does_not_see_finds_nothing(self):
        self.assertEqual(self.uids(modalities=('CT',)), [])

    def test_dates_alone(self):
        self.assertEqual(self.uids(date_from=date(2024, 1, 1)), ['1.2'])
        self.assertEqual(self.uids(date_to=date(2024, 1, 1)), ['1.1'])
        self.assertEqual(self.uids(date_from=date(2023, 1, 1), date_to=date(2023, 12, 31)), ['1.1'])

    def test_filters_narrow_the_words(self):
        self.assertEqual(self.uids('pat', modalities=('MR',)), ['1.1'])

    def test_one_character_is_still_too_short_with_a_filter(self):
        self.assertEqual(self.uids('p', modalities=('MR',)), [])

    def test_no_word_and_no_filter_finds_nothing(self):
        self.assertEqual(self.uids(), [])

    def test_read_from_the_query_string(self):
        query = QueryDict('modality=PT&modality=MR&modality=%20&date_from=2024-01-01&date_to=nope')

        self.assertEqual(SearchFilters.from_query(query), SearchFilters(modalities=('MR', 'PT'), date_from=date(2024, 1, 1)))

    def test_the_modality_choices_are_those_of_the_visible_albums(self):
        self.assertEqual(async_to_sync(searchable_modalities)(self.user), ['MR', 'PT'])


class TestSearchPageFilters(SearchFiltersTestCase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_the_page_offers_the_modalities_and_keeps_the_ticked_ones(self):
        response = self.client.get(reverse('search_studies'), {'modality': 'PT'})

        self.assertContains(response, 'name="modality" value="MR"')
        self.assertContains(response, 'name="modality" value="PT" class="peer sr-only" checked')
        self.assertNotContains(response, 'value="CT"')
        self.assertEqual([hit.study.uid for hit in response.context['hits']], ['1.2'])

    def test_htmx_returns_the_results_only(self):
        response = self.client.get(reverse('search_studies'), {'date_from': '2024-01-01'}, HTTP_HX_REQUEST='true')

        self.assertTemplateUsed(response, 'partials/search_results.html')
        self.assertTemplateNotUsed(response, 'search.html')
        self.assertContains(response, '1 study found.')

    def test_no_match_without_words_names_the_filters(self):
        response = self.client.get(reverse('search_studies'), {'date_from': '2030-01-01'})

        self.assertContains(response, 'No study of the albums you can see matches these filters.')

    def test_translated(self):
        response = self.client.get(reverse('search_studies'), {'date_from': '2030-01-01'}, HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'Aucune étude de vos albums ne correspond à ces filtres.')
