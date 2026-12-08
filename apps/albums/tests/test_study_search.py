"""Search of the studies of every visible album (apps/albums/services/study_search.py, page /search/)."""

from datetime import date

from asgiref.sync import async_to_sync
from django.contrib.auth.models import Group, User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.study_search import SEARCH_LIMIT, search_studies
from apps.albums.templatetags.search import highlight
from apps.core.models import Series, Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON

MARK_CLASS = ' class="rounded bg-sky-400/25 px-0.5 text-inherit"'


def make_study(key: str, **fields) -> Study:
    return Study.objects.create(orthanc_id=f'study-{key}', uid=f'1.2.{key}', **fields)


def make_series(study: Study, key: str, modality: str = 'CT') -> Series:
    return Series.objects.create(orthanc_id=f'series-{key}', uid=f'1.2.{key}.1', modality=modality, study=study)


class SearchTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='reader', password='x')
        cls.project = Project.objects.create(name='Neuro')
        cls.album = Album.objects.create(name='Brain MRI', category='acquisition', project=cls.project)
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        AlbumMembership.objects.create(album=cls.album, user=cls.user)

        cls.study = make_study('1', patient_id='PAT-001', patient_name='DOE^JOHN', description='MR brain', accession_number='ACC-42', date=date(2024, 5, 1))
        cls.series = make_series(cls.study, '1', 'MR')
        cls.album.series.add(cls.series)

        # A study held only by an album the user does not see.
        cls.hidden_project = Project.objects.create(name='Cardio')
        cls.hidden_album = Album.objects.create(name='Hidden', category='acquisition', project=cls.hidden_project)
        cls.hidden_study = make_study('2', patient_id='PAT-002', patient_name='DOE^JANE', description='CT heart')
        cls.hidden_album.series.add(make_series(cls.hidden_study, '2'))

    async def search(self, query: str, user=None, **kwargs):
        return await search_studies(user or self.user, query, **kwargs)


class TestSearchStudies(SearchTestCase):
    async def test_finds_a_study_by_each_searched_field(self):
        for query in ('PAT-001', 'pat-001', 'doe', 'brain', 'ACC-42'):
            with self.subTest(query=query):
                hits, has_more = await self.search(query)

                self.assertEqual([hit.study for hit in hits], [self.study])
                self.assertFalse(has_more)

    async def test_every_word_must_match_in_any_order_and_any_field(self):
        for query in ('john doe', 'DOE^JOHN', 'doe brain', 'pat-001 mr'):
            with self.subTest(query=query):
                hits, _ = await self.search(query)

                self.assertEqual([hit.study for hit in hits], [self.study])

        hits, _ = await self.search('doe heart')
        self.assertEqual(hits, [])

    async def test_studies_of_albums_the_user_does_not_see_are_not_found(self):
        hits, _ = await self.search('PAT-002')

        self.assertEqual(hits, [])

    async def test_a_superuser_finds_every_study(self):
        admin = await User.objects.acreate_superuser(username='admin', password='x')

        hits, _ = await self.search('doe', user=admin)

        self.assertEqual({hit.study for hit in hits}, {self.study, self.hidden_study})

    async def test_studies_of_public_albums_are_found(self):
        self.hidden_album.public = True
        await self.hidden_album.asave()

        hits, _ = await self.search('PAT-002')

        self.assertEqual([hit.study for hit in hits], [self.hidden_study])

    async def test_studies_of_albums_granted_to_a_group_are_found(self):
        team = await Group.objects.acreate(name='team')
        await self.user.groups.aadd(team)
        await AlbumMembership.objects.acreate(album=self.hidden_album, group=team)

        hits, _ = await self.search('PAT-002')

        self.assertEqual([hit.study for hit in hits], [self.hidden_study])

    async def test_a_hit_lists_only_the_visible_albums_holding_the_study(self):
        other_visible = await Album.objects.acreate(name='Another', category='human', project=self.project, public=True)
        await other_visible.series.aadd(self.series)
        await self.hidden_album.series.aadd(self.series)

        hits, _ = await self.search('PAT-001')

        self.assertEqual([album.name for album in hits[0].albums], ['Another', 'Brain MRI'])

    async def test_a_hit_lists_the_modalities_of_its_series(self):
        await self.album.series.aadd(await Series.objects.acreate(orthanc_id='series-1b', uid='1.2.1.2', modality='SEG', study=self.study))

        hits, _ = await self.search('PAT-001')

        self.assertEqual(hits[0].modalities, ['MR', 'SEG'])

    async def test_too_short_or_blank_queries_find_nothing(self):
        for query in ('', ' ', 'P', ' ^ '):
            with self.subTest(query=query):
                self.assertEqual(await self.search(query), ([], False))

    async def test_the_hits_are_capped(self):
        for index in range(3):
            study = await Study.objects.acreate(orthanc_id=f'study-cap-{index}', uid=f'1.3.{index}', patient_id=f'CAP-{index}')
            await self.album.series.aadd(await Series.objects.acreate(orthanc_id=f'series-cap-{index}', uid=f'1.3.{index}.1', study=study))

        hits, has_more = await self.search('CAP', limit=2)

        self.assertEqual([hit.study.patient_id for hit in hits], ['CAP-0', 'CAP-1'])
        self.assertTrue(has_more)

    def test_query_count_does_not_grow_with_the_hits(self):
        for index in range(5):
            study = Study.objects.create(orthanc_id=f'study-n-{index}', uid=f'1.4.{index}', patient_id=f'N-{index}')
            self.album.series.add(Series.objects.create(orthanc_id=f'series-n-{index}', uid=f'1.4.{index}.1', study=study))

        # The visible albums are a subquery: studies, album/modality rows, albums.
        with self.assertNumQueries(3):
            hits, _ = async_to_sync(search_studies)(self.user, 'N-')
        self.assertEqual(len(hits), 5)


class TestSearchPage(SearchTestCase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_the_empty_page_explains_what_is_searched(self):
        response = self.client.get(reverse('search_studies'))

        self.assertTemplateUsed(response, 'search.html')
        self.assertContains(response, 'by patient ID, patient name, study description or accession number')
        self.assertNotContains(response, '<table')

    def test_lists_the_hits_with_a_link_to_their_album_filtered_on_the_patient(self):
        response = self.client.get(reverse('search_studies'), {'q': 'john'})

        self.assertContains(response, '1 study found.')
        self.assertContains(response, 'DOE^<mark class="rounded bg-sky-400/25 px-0.5 text-inherit">JOHN</mark>', html=False)
        self.assertContains(response, f'href="{reverse("album_studies", args=[self.album.album_id])}?patient_id=PAT-001"', html=False)
        self.assertContains(response, 'Neuro ›')
        self.assertNotContains(response, 'Hidden')

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    def test_each_album_opens_the_study_in_the_viewer(self):
        response = self.client.get(reverse('search_studies'), {'q': 'john'})

        self.assertContains(response, f'href="{reverse("open_viewer", kwargs={"album_id": self.album.album_id, "study_id": self.study.orthanc_id})}"', html=False)

    def test_an_htmx_request_gets_the_results_only(self):
        response = self.client.get(reverse('search_studies'), {'q': 'john'}, headers={'HX-Request': 'true'})

        self.assertTemplateUsed(response, 'partials/search_results.html')
        self.assertTemplateNotUsed(response, 'search.html')
        self.assertContains(response, 'id="search-results"')

    def test_says_when_nothing_matches(self):
        response = self.client.get(reverse('search_studies'), {'q': 'PAT-002'})

        self.assertContains(response, 'No matching studies')

    def test_asks_for_a_longer_query(self):
        response = self.client.get(reverse('search_studies'), {'q': 'P'})

        self.assertContains(response, 'Type at least 2 characters.')

    def test_says_when_the_hits_are_capped(self):
        for index in range(SEARCH_LIMIT + 1):
            study = Study.objects.create(orthanc_id=f'study-many-{index}', uid=f'1.5.{index}', patient_id=f'MANY-{index:03}')
            self.album.series.add(Series.objects.create(orthanc_id=f'series-many-{index}', uid=f'1.5.{index}.1', study=study))

        response = self.client.get(reverse('search_studies'), {'q': 'MANY'})

        self.assertContains(response, f'The first {SEARCH_LIMIT} studies are shown')

    def test_the_header_links_to_the_search(self):
        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, f'href="{reverse("search_studies")}"', html=False)


class TestHighlight(TestCase):
    def test_every_word_is_marked_whatever_its_case(self):
        self.assertEqual(highlight('DOE^JOHN', 'john doe'), f'<mark{MARK_CLASS}>DOE</mark>^<mark{MARK_CLASS}>JOHN</mark>')

    def test_the_text_is_escaped(self):
        self.assertEqual(highlight('<b>Doe</b> & co', 'doe'), f'&lt;b&gt;<mark{MARK_CLASS}>Doe</mark>&lt;/b&gt; &amp; co')

    def test_a_term_never_matches_inside_an_escaped_entity(self):
        self.assertEqual(highlight('A & B', 'amp'), 'A &amp; B')

    def test_the_longest_term_wins(self):
        self.assertEqual(highlight('johnson', 'jo johnson'), f'<mark{MARK_CLASS}>johnson</mark>')

    def test_terms_are_literal_text(self):
        self.assertEqual(highlight('a.b', '.*'), 'a.b')
        self.assertEqual(highlight('CT (thorax)', '(thorax)'), f'CT <mark{MARK_CLASS}>(thorax)</mark>')

    def test_nothing_to_mark(self):
        self.assertEqual(highlight('Doe', ''), 'Doe')
        self.assertEqual(highlight(None, 'doe'), '')


class TestSearchableModalitiesCache(TestCase):
    """PERF-08: the modality choices of the search are cached by set of visible albums, until a write to an album's series."""

    @classmethod
    def setUpTestData(cls):
        cls.reader = User.objects.create_user('modality-reader')
        cls.other_reader = User.objects.create_user('other-reader')
        project = Project.objects.create(name='Modalities', public=True)
        cls.album = Album.objects.create(name='Seen', category='acquisition', project=project)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=project)
        AlbumMembership.objects.create(album=cls.album, user=cls.reader)
        study = Study.objects.create(orthanc_id='mod-st', uid='6.1')
        cls.album.series.add(Series.objects.create(orthanc_id='mod-ct', uid='6.1.1', modality='CT', study=study))
        cls.hidden.series.add(Series.objects.create(orthanc_id='mod-pt', uid='6.1.2', modality='PT', study=study))
        cls.mr = Series.objects.create(orthanc_id='mod-mr', uid='6.1.3', modality='MR', study=study)

    def _modalities(self, user):
        from apps.albums.services.study_search import searchable_modalities

        return async_to_sync(searchable_modalities)(user)

    def test_read_once_then_from_the_cache(self):
        self.assertEqual(self._modalities(self.reader), ['CT'])
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self._modalities(self.reader), ['CT'])
        self.assertFalse([query for query in queries.captured_queries if 'core_series' in query['sql']])

    def test_each_set_of_visible_albums_has_its_own(self):
        self.assertEqual(self._modalities(self.reader), ['CT'])
        self.assertEqual(self._modalities(self.other_reader), [])

    def test_a_write_gives_a_new_version(self):
        from apps.albums.services.activity import touch_album

        self.assertEqual(self._modalities(self.reader), ['CT'])
        self.album.series.add(self.mr)
        async_to_sync(touch_album)(self.album)
        self.assertEqual(self._modalities(self.reader), ['CT', 'MR'])
