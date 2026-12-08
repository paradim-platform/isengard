from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

from django.contrib.auth.models import User
from django.template import Context, Template
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, Project, Token
from apps.albums.services.sorting import Sort
from apps.core.models import Series, Study


class TestSort(SimpleTestCase):
    def test_reads_the_key_and_the_direction(self):
        self.assertEqual(Sort.from_query('name', {'name'}, Sort('name')), Sort('name'))
        self.assertEqual(Sort.from_query('-name', {'name'}, Sort('name')), Sort('name', descending=True))

    def test_unknown_or_missing_key_falls_back_to_the_default(self):
        default = Sort('created', descending=True)

        self.assertEqual(Sort.from_query('bogus', {'name', 'created'}, default), default)
        self.assertEqual(Sort.from_query(None, {'name', 'created'}, default), default)

    def test_str_is_the_query_value(self):
        self.assertEqual(str(Sort('name')), 'name')
        self.assertEqual(str(Sort('name', descending=True)), '-name')

    def test_a_click_on_the_current_column_reverses_it_and_another_column_starts_ascending(self):
        sort = Sort('name')

        self.assertEqual(sort.toggled_for('name'), Sort('name', descending=True))
        self.assertEqual(sort.toggled_for('name').toggled_for('name'), Sort('name'))
        self.assertEqual(Sort('name', descending=True).toggled_for('date'), Sort('date'))

    def test_sorted_is_stable(self):
        items = [('b', 1), ('a', 2), ('c', 1)]

        self.assertEqual(Sort('n').sorted(items, {'n': lambda item: item[1]}), [('b', 1), ('c', 1), ('a', 2)])
        self.assertEqual(Sort('n', descending=True).sorted(items, {'n': lambda item: item[1]}), [('a', 2), ('b', 1), ('c', 1)])


class TestSortableTh(SimpleTestCase):
    def _render(self, query, sort):
        request = RequestFactory().get('/page/', query)
        template = Template('{% load sorting %}{% sortable_th "Name" "name" sort %}')
        return template.render(Context({'request': request, 'sort': sort}))

    def _href(self, html):
        return urlparse(html.split('href="', 1)[1].split('"', 1)[0].replace('&amp;', '&'))

    def test_link_keeps_the_other_parameters_and_toggles_the_sort(self):
        html = self._render({'search': 'brain', 'sort': 'name'}, Sort('name'))

        href = self._href(html)
        self.assertEqual(href.path, '/page/')
        self.assertEqual(parse_qs(href.query), {'search': ['brain'], 'sort': ['-name']})
        self.assertIn('aria-sort="ascending"', html)

    def test_inactive_column_has_no_aria_sort_and_sorts_ascending(self):
        html = self._render({}, Sort('date', descending=True))

        self.assertNotIn('aria-sort', html)
        self.assertEqual(parse_qs(self._href(html).query), {'sort': ['name']})


class TestProjectSorting(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.alpha = Project.objects.create(name='alpha', description='Zebra', public=True)
        cls.beta = Project.objects.create(name='Beta', description='apple', public=False)
        for project in (cls.alpha, cls.beta):
            project.stewards.add(cls.steward)

    def setUp(self):
        self.client.force_login(self.steward)

    def _names(self, **params):
        response = self.client.get(reverse('list_projects'), params)
        return [project.name for project in response.context['projects']]

    def test_default_is_name_ascending_ignoring_case(self):
        self.assertEqual(self._names(), ['alpha', 'Beta'])

    def test_each_column_sorts_both_ways(self):
        self.assertEqual(self._names(sort='-name'), ['Beta', 'alpha'])
        self.assertEqual(self._names(sort='description'), ['Beta', 'alpha'])
        self.assertEqual(self._names(sort='-description'), ['alpha', 'Beta'])
        # Private (False) before public (True).
        self.assertEqual(self._names(sort='visibility'), ['Beta', 'alpha'])
        self.assertEqual(self._names(sort='-visibility'), ['alpha', 'Beta'])

    def test_htmx_request_gets_the_whole_table_with_its_headers(self):
        response = self.client.get(reverse('list_projects'), {'sort': '-name'}, HTTP_HX_REQUEST='true')

        self.assertTemplateUsed(response, 'partials/project_table.html')
        self.assertContains(response, 'aria-sort="descending"')
        self.assertContains(response, '<input type="hidden" name="sort" value="-name" form="project-filters">', html=True)


class TestAlbumSorting(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)

        cls.parent_a = Album.objects.create(name='A parent', category=Album.Category.HUMAN, project=cls.project)
        cls.parent_b = Album.objects.create(name='B parent', category=Album.Category.ACQUISITION, project=cls.project)
        Album.objects.create(name='A child', parent=cls.parent_a, category=Album.Category.HUMAN, project=cls.project)
        Album.objects.create(name='B child', parent=cls.parent_a, category=Album.Category.HUMAN, project=cls.project)

        study = Study.objects.create(orthanc_id='s1', uid='study1', date=date.today(), time='12:00:00', patient_id='P1')
        series = Series.objects.create(orthanc_id='o1', uid='series1', date=date.today(), time='12:00:00', modality='MR', study=study)
        cls.parent_a.series.add(series)

    def setUp(self):
        self.client.force_login(self.steward)

    def _get(self, **params):
        return self.client.get(reverse('list_project_albums', kwargs={'project_id': self.project.id}), params)

    def _names(self, **params):
        return [album.name for album in self._get(**params).context['albums']]

    def test_default_is_the_category_order(self):
        self.assertEqual(self._names(), ['B parent', 'A parent', 'A child', 'B child'])

    def test_siblings_are_sorted_and_sub_albums_stay_under_their_parent(self):
        self.assertEqual(self._names(sort='name'), ['A parent', 'A child', 'B child', 'B parent'])
        self.assertEqual(self._names(sort='-name'), ['B parent', 'A parent', 'B child', 'A child'])

    def test_counts_sort_numerically(self):
        self.assertEqual(self._names(sort='-series'), ['A parent', 'A child', 'B child', 'B parent'])
        self.assertEqual(self._names(sort='-sub_albums')[0], 'A parent')

    def test_category_filter_keeps_the_sort(self):
        response = self._get(sort='-name', category=Album.Category.ALGO)

        self.assertContains(response, '<input type="hidden" name="sort" value="-name">', html=True)
        # And the header links keep the category.
        self.assertContains(response, f'?sort=name&amp;category={Album.Category.ALGO}')


class TestStudySorting(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', project=cls.project)

        studies = [
            ('s1', 'P2', 'DOE^JOHN', date(2024, 1, 1), 'Brain', ['MR']),
            ('s2', 'p1', 'SMITH^ANN', date(2025, 6, 1), 'Abdomen', ['CT', 'MR']),
            ('s3', 'P3', 'ADAMS^BOB', None, 'Chest', ['CT']),
        ]
        for orthanc_id, patient_id, patient_name, study_date, description, modalities in studies:
            study = Study.objects.create(
                orthanc_id=orthanc_id, uid=orthanc_id, date=study_date, time='12:00:00', patient_id=patient_id, patient_name=patient_name, description=description
            )
            for index, modality in enumerate(modalities):
                series = Series.objects.create(orthanc_id=f'{orthanc_id}-{index}', uid=f'{orthanc_id}-{index}', time='12:00:00', modality=modality, study=study)
                cls.album.series.add(series)

    def setUp(self):
        self.client.force_login(self.steward)

    def _get(self, **params):
        return self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}), params)

    def _patient_ids(self, **params):
        return [row['study'].patient_id for row in self._get(**params).context['content']]

    def test_default_is_patient_id_ignoring_case(self):
        self.assertEqual(self._patient_ids(), ['p1', 'P2', 'P3'])

    def test_each_column_sorts_both_ways(self):
        self.assertEqual(self._patient_ids(sort='-patient_id'), ['P3', 'P2', 'p1'])
        self.assertEqual(self._patient_ids(sort='patient_name'), ['P3', 'P2', 'p1'])
        # The study without a date comes first in the ascending order.
        self.assertEqual(self._patient_ids(sort='date'), ['P3', 'P2', 'p1'])
        self.assertEqual(self._patient_ids(sort='-date'), ['p1', 'P2', 'P3'])
        self.assertEqual(self._patient_ids(sort='description'), ['p1', 'P2', 'P3'])
        self.assertEqual(self._patient_ids(sort='modalities'), ['P3', 'p1', 'P2'])
        self.assertEqual(self._patient_ids(sort='-series')[0], 'p1')

    def test_sort_combines_with_the_filters(self):
        response = self._get(sort='-patient_id', modality='CT')

        self.assertEqual([row['study'].patient_id for row in response.context['content']], ['P3', 'p1'])
        # The header links keep the filters, and the filter form keeps the sort.
        self.assertContains(response, '?sort=patient_id&amp;modality=CT')
        self.assertContains(response, '<input type="hidden" name="sort" value="-patient_id" form="study-filters">', html=True)


class TestTokenSorting(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', project=cls.project)

        now = timezone.now()
        tokens = [
            ('h1', 'beta', now + timedelta(days=10), None, True, False),
            ('h2', 'Alpha', now + timedelta(days=30), now, True, True),
            ('h3', 'gamma', now - timedelta(days=1), now - timedelta(days=2), False, True),
        ]
        for hash_token, description, expiration_date, last_used, can_read, can_write in tokens:
            Token.objects.create(
                hash_token=hash_token,
                description=description,
                created_by=cls.steward,
                album=cls.album,
                expiration_date=expiration_date,
                last_used=last_used,
                can_read=can_read,
                can_write=can_write,
            )

    def setUp(self):
        self.client.force_login(self.steward)

    def _get(self, **params):
        return self.client.get(reverse('album_tokens', kwargs={'album_id': self.album.album_id}), {'show_inactive': 'true', **params})

    def _descriptions(self, **params):
        return [token.description for token in self._get(**params).context['tokens']]

    def test_default_is_the_newest_first(self):
        self.assertEqual(self._descriptions(), ['gamma', 'Alpha', 'beta'])

    def test_each_column_sorts_both_ways(self):
        self.assertEqual(self._descriptions(sort='description'), ['Alpha', 'beta', 'gamma'])
        self.assertEqual(self._descriptions(sort='-description'), ['gamma', 'beta', 'Alpha'])
        # Active before expired.
        self.assertEqual(self._descriptions(sort='status')[-1], 'gamma')
        self.assertEqual(self._descriptions(sort='expiration'), ['gamma', 'beta', 'Alpha'])
        # Never used first.
        self.assertEqual(self._descriptions(sort='last_used'), ['beta', 'gamma', 'Alpha'])
        # Read, then write, then both.
        self.assertEqual(self._descriptions(sort='permission'), ['beta', 'gamma', 'Alpha'])

    def test_htmx_rows_carry_the_sort_for_the_invalid_tokens_switch(self):
        url = reverse('album_tokens', kwargs={'album_id': self.album.album_id})
        response = self.client.get(url, {'show_inactive': 'true', 'sort': '-description'}, HTTP_HX_REQUEST='true')

        self.assertTemplateUsed(response, 'partials/token_rows.html')
        self.assertContains(response, '<input type="hidden" id="token-sort" name="sort" value="-description">', html=True)
        self.assertContains(response, 'show_inactive=true&amp;sort=description')

    def test_full_page_keeps_the_invalid_tokens_switch_checked(self):
        self.assertTrue(self._get().context['show_inactive'])
