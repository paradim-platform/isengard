import re
from datetime import date

from django.contrib.auth.models import User
from django.db.models.signals import post_init
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.albums.services.study_filters import STUDY_PAGE_SIZE
from apps.core.models import Series, Study


class TestListStudies(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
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
        cls.series = Series.objects.create(orthanc_id='1', uid='series1', date=date.today(), time='12:00:00', modality='CT', study=cls.study)
        cls.album = Album.objects.create(
            name='Test1',
            description='Test1',
            public=True,
            category='acquisition',
            project=cls.project,
        )
        cls.album.series.add(cls.series)

    def setUp(self):
        self.client.force_login(self.steward)

    def test_uses_correct_template(self):
        url = reverse('album_studies', kwargs={'album_id': self.album.album_id})

        response = self.client.get(url)

        self.assertTemplateUsed(response, 'album_studies.html')

    def test_displays_correct_album_in_template(self):
        url = reverse('album_studies', kwargs={'album_id': self.album.album_id})

        response = self.client.get(url)

        self.assertTemplateUsed(response, 'album_studies.html')
        self.assertEqual(response.context['album'].album_id, self.album.album_id)

    def test_studies_info_are_correct(self):
        url = reverse('album_studies', kwargs={'album_id': self.album.album_id})
        expected_study = Study(
            orthanc_id='1',
            uid='study1',
            date=date.today(),
            time='12:00:00',
            description='IRM cérébrale, neuro-crâne',
            patient_id='5Yp0E',
            patient_name='BRAINIX',
        )

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)

        studies = response.context['content']
        self.assertEqual(studies[0]['study'], expected_study)
        self.assertEqual(studies[0]['study'].nb_of_series, 1)


class TestStudyFilters(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Test Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', public=True, category='acquisition', project=cls.project)
        cls.other_album = Album.objects.create(name='Other', public=True, category='acquisition', project=cls.project)

        cls.brain = Study.objects.create(orthanc_id='s1', uid='study1', date=date(2024, 3, 1), description='IRM cérébrale', patient_id='5Yp0E', patient_name='BRAINIX')
        cls.chest = Study.objects.create(orthanc_id='s2', uid='study2', date=date(2025, 6, 15), description='CT Thorax', patient_id='PAT-002', patient_name='DOE^JOHN')
        brain_mr = Series.objects.create(orthanc_id='r1', uid='series1', modality='MR', study=cls.brain)
        brain_seg = Series.objects.create(orthanc_id='r2', uid='series2', modality='SEG', study=cls.brain)
        chest_ct = Series.objects.create(orthanc_id='r3', uid='series3', modality='CT', study=cls.chest)
        # A PT series of the chest study held by another album only.
        chest_pt = Series.objects.create(orthanc_id='r4', uid='series4', modality='PT', study=cls.chest)

        cls.album.series.add(brain_mr, brain_seg, chest_ct)
        cls.other_album.series.add(chest_pt)

    def setUp(self):
        self.client.force_login(self.steward)

    def _listed_uids(self, **query):
        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}), query)
        self.assertEqual(response.status_code, 200)
        return [row['study'].uid for row in response.context['content']]

    def test_no_filter_lists_every_study(self):
        self.assertEqual(self._listed_uids(), ['study1', 'study2'])

    def test_filter_by_patient_id_is_a_case_insensitive_substring(self):
        self.assertEqual(self._listed_uids(patient_id='pat-0'), ['study2'])

    def test_filter_by_patient_name_matches_every_word_in_any_order(self):
        self.assertEqual(self._listed_uids(patient_name='john doe'), ['study2'])
        self.assertEqual(self._listed_uids(patient_name='brain'), ['study1'])
        self.assertEqual(self._listed_uids(patient_name='john brain'), [])

    def test_filter_by_date_range(self):
        self.assertEqual(self._listed_uids(date_from='2025-01-01'), ['study2'])
        self.assertEqual(self._listed_uids(date_to='2024-12-31'), ['study1'])
        self.assertEqual(self._listed_uids(date_from='2024-03-01', date_to='2024-03-01'), ['study1'])

    def test_invalid_date_is_ignored(self):
        self.assertEqual(self._listed_uids(date_from='not-a-date'), ['study1', 'study2'])

    def test_filter_by_description(self):
        self.assertEqual(self._listed_uids(description='thorax'), ['study2'])

    def test_filter_by_modalities_matches_any_of_them(self):
        self.assertEqual(self._listed_uids(modality='SEG'), ['study1'])
        self.assertEqual(self._listed_uids(modality=['SEG', 'CT']), ['study1', 'study2'])

    def test_filter_by_modality_ignores_series_of_other_albums(self):
        self.assertEqual(self._listed_uids(modality='PT'), [])

    def test_filters_combine(self):
        self.assertEqual(self._listed_uids(patient_name='doe', modality='MR'), [])

    def test_row_shows_modalities_and_all_series_of_the_album(self):
        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}), {'modality': 'SEG'})

        [row] = response.context['content']
        self.assertEqual(row['modalities'], ['MR', 'SEG'])
        self.assertEqual(sorted(row['series_uids']), ['series1', 'series2'])
        self.assertEqual(row['study'].nb_of_series, 2)
        self.assertContains(response, 'MR, SEG')

    def test_modality_choices_are_the_modalities_of_the_album(self):
        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}))

        self.assertEqual(list(response.context['album_modalities']), ['CT', 'MR', 'SEG'])

    def test_each_modality_choice_counts_its_series_in_the_album(self):
        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}), {'modality': 'CT'})

        # The PT series of the chest study is held by another album: it is not a choice. The filters do not change the counts.
        self.assertEqual(response.context['album_modalities'], {'CT': 1, 'MR': 1, 'SEG': 1})
        self.assertContains(response, 'title="1 series">1</span>', count=3)

    def test_totals_count_the_filtered_studies_and_their_series_in_the_album(self):
        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}))

        # The PT series of the chest study is held by another album: it does not count.
        self.assertEqual((response.context['study_count'], response.context['series_count']), (2, 3))
        self.assertContains(response, '2 studies')
        self.assertContains(response, '3 series')

        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}), {'modality': 'CT'})

        self.assertEqual((response.context['study_count'], response.context['series_count']), (1, 1))
        self.assertContains(response, '1 study')

    def test_no_match_shows_filtered_empty_state(self):
        response = self.client.get(reverse('album_studies', kwargs={'album_id': self.album.album_id}), {'patient_id': 'nobody'})

        self.assertContains(response, 'No matching studies')


class TestStudyInfiniteScroll(TestCase):
    """The album page lists the first STUDY_PAGE_SIZE studies; its last row loads the next page with HTMX."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Test Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', public=True, category='acquisition', project=cls.project)

        # One page and a half, with the same patient and date everywhere: only the pk tells the studies apart.
        cls.study_count = STUDY_PAGE_SIZE + STUDY_PAGE_SIZE // 2
        studies = Study.objects.bulk_create(
            Study(orthanc_id=f's{index}', uid=f'study{index}', date=date(2024, 1, 1), patient_id='P', patient_name='DOE^JOHN') for index in range(cls.study_count)
        )
        series = Series.objects.bulk_create(
            Series(orthanc_id=f'r{index}', uid=f'series{index}', modality='CT' if index % 2 else 'MR', study=study) for index, study in enumerate(studies)
        )
        cls.album.series.add(*series)

    def setUp(self):
        self.client.force_login(self.steward)
        self.url = reverse('album_studies', kwargs={'album_id': self.album.album_id})

    def _uids(self, response):
        return [row['study'].uid for row in response.context['content']]

    def test_first_page_lists_a_page_of_studies_and_links_the_next_one(self):
        response = self.client.get(self.url, {'sort': '-date', 'modality': ['CT', 'MR']})

        self.assertTemplateUsed(response, 'album_studies.html')
        self.assertEqual(len(response.context['content']), STUDY_PAGE_SIZE)
        # The next page keeps the filters and the sort.
        self.assertEqual(response.context['next_page_url'], f'{self.url}?sort=-date&modality=CT&modality=MR&page=2')
        self.assertContains(response, 'hx-trigger="intersect once, click"')

    def test_next_page_returns_only_the_remaining_rows(self):
        first = self.client.get(self.url)
        second = self.client.get(self.url, {'page': '2'}, headers={'HX-Request': 'true'})

        self.assertTemplateNotUsed(second, 'album_studies.html')
        self.assertTemplateUsed(second, 'partials/study_page_rows.html')
        self.assertEqual(len(second.context['content']), self.study_count - STUDY_PAGE_SIZE)
        self.assertIsNone(second.context['next_page_url'])
        self.assertNotContains(second, 'intersect once')
        # The pages neither overlap nor leave a study out, and the rows carry their series.
        self.assertEqual(sorted(self._uids(first) + self._uids(second)), sorted(f'study{index}' for index in range(self.study_count)))
        self.assertTrue(all(row['series_uids'] for row in second.context['content']))

    def test_pages_follow_the_sort(self):
        first = self.client.get(self.url, {'sort': 'modalities'})
        second = self.client.get(self.url, {'sort': 'modalities', 'page': '2'}, headers={'HX-Request': 'true'})

        modalities = [row['modalities'] for row in first.context['content'] + second.context['content']]
        self.assertEqual(modalities, sorted(modalities))

    def test_a_page_builds_its_own_studies_only(self):
        """The database sorts and cuts the list: a page, the first one with its totals included, does not load every study of the album."""
        loaded = []

        def record(sender, instance, **kwargs):
            loaded.append(instance)

        post_init.connect(record, sender=Study)
        self.addCleanup(post_init.disconnect, record, sender=Study)
        for sort in ('patient_id', '-patient_name', 'date', '-description', 'series', '-modalities'):
            for params, headers in (({'sort': sort}, {}), ({'sort': sort, 'page': '2'}, {'HX-Request': 'true'})):
                with self.subTest(**params):
                    loaded.clear()
                    self.client.get(self.url, params, headers=headers)

                    self.assertLessEqual(len(loaded), STUDY_PAGE_SIZE + 1)

    def test_page_past_the_end_is_empty(self):
        response = self.client.get(self.url, {'page': '99'}, headers={'HX-Request': 'true'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['content'], [])

    def test_full_page_always_starts_at_the_first_page(self):
        for page in ('2', 'abc', '-1'):
            with self.subTest(page=page):
                response = self.client.get(self.url, {'page': page})

                self.assertTemplateUsed(response, 'album_studies.html')
                self.assertEqual(len(response.context['content']), STUDY_PAGE_SIZE)

    def test_totals_cover_every_page(self):
        response = self.client.get(self.url)

        self.assertEqual(len(response.context['content']), STUDY_PAGE_SIZE)
        self.assertEqual((response.context['study_count'], response.context['series_count']), (self.study_count, self.study_count))
        self.assertContains(response, f'{self.study_count} studies')

    def test_each_study_has_a_keyboard_toggle_for_its_series(self):
        response = self.client.get(self.url)
        study = response.context['content'][0]['study']

        self.assertContains(response, 'class="study-toggle', count=STUDY_PAGE_SIZE)
        # The row (clicked with the mouse) and its button both control the series of the study.
        self.assertContains(response, f'aria-controls="study-series-{study.pk}"', count=2)

    def test_on_phones_the_columns_fold_into_the_patient_cell(self):
        response = self.client.get(self.url)

        # Five headers and five cells per row are hidden below sm; the patient cell repeats them, shown below sm only.
        self.assertContains(response, 'hidden sm:table-cell"', count=5)
        self.assertContains(response, 'class="study-cell"', count=5 * STUDY_PAGE_SIZE)
        self.assertContains(response, 'class="mt-1 space-y-0.5 text-xs text-slate-400 sm:hidden"', count=STUDY_PAGE_SIZE)
        self.assertRegex(re.sub(r'\s+', ' ', response.content.decode()), r'1 January 2024 · (CT|MR) · 1 series')

    def test_the_select_all_checkbox_heads_the_table(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'id="select-all-studies" data-select-all')
        self.assertContains(response, 'id="selection-count"')

    def test_sort_links_go_back_to_the_first_page(self):
        response = self.client.get(self.url, {'page': '2'})

        self.assertContains(response, f'href="{self.url}?sort=-patient_id"')
