"""FEAT-07: the patient view of the album page, its rows grouped by patient ID and their studies loaded on expansion."""

import html
import json
import random
import re
from datetime import date
from unittest import SkipTest
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.albums.services.access import series_scope
from apps.albums.services.sorting import Sort
from apps.albums.services.study_filters import (
    PATIENT_PAGE_SIZE,
    PATIENT_SORT_KEYS,
    STUDY_PAGE_SIZE,
    StudyFilters,
    album_patient_rows,
    album_study_totals,
    sorted_aggregates_supported,
)
from apps.core.models import Series, Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_OFF, EXTERNAL_VIEWER_ON


class TestExactPatientFilter(TestCase):
    """``patient`` keeps the studies of one patient ID exactly, unlike the substring filter ``patient_id`` of the form."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        for uid, patient_id in (('s1', 'PAT-1'), ('s10', 'PAT-10'), ('s-none', '')):
            study = Study.objects.create(orthanc_id=uid, uid=uid, date=date(2024, 1, 1), patient_id=patient_id)
            cls.album.series.add(Series.objects.create(orthanc_id=f'r{uid}', uid=f'series-{uid}', modality='CT', study=study))

    def setUp(self):
        self.client.force_login(self.steward)

    def _listed_uids(self, **query):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), query)
        self.assertEqual(response.status_code, 200)
        return sorted(row['study'].uid for row in response.context['content'])

    def test_keeps_the_patient_id_exactly(self):
        self.assertEqual(self._listed_uids(patient='PAT-1'), ['s1'])
        self.assertEqual(self._listed_uids(patient_id='PAT-1'), ['s1', 's10'])

    def test_is_case_sensitive(self):
        self.assertEqual(self._listed_uids(patient='pat-1'), [])

    def test_an_empty_patient_keeps_the_studies_without_patient_id(self):
        self.assertEqual(self._listed_uids(patient=''), ['s-none'])

    def test_without_the_parameter_every_study_is_listed(self):
        self.assertEqual(self._listed_uids(), ['s-none', 's1', 's10'])
        self.assertIsNone(StudyFilters.from_query(self.client.get(reverse('album_studies', args=[self.album.album_id])).wsgi_request.GET).exact_patient_id)

    def test_keeps_the_spaces_of_the_patient_id(self):
        """The URL of a patient's studies carries its ID as stored: an ID with a leading or trailing space still finds them."""
        study = Study.objects.create(orthanc_id='spaced', uid='spaced', patient_id=' PAT-1 ')
        self.album.series.add(Series.objects.create(orthanc_id='rspaced', uid='series-spaced', modality='CT', study=study))

        self.assertEqual(self._listed_uids(patient=' PAT-1 '), ['spaced'])

    def test_is_an_active_filter(self):
        self.assertTrue(StudyFilters(exact_patient_id='').active)

    def test_the_rows_of_the_patient_view_count_the_studies_without_patient_id_as_one_patient(self):
        series = async_to_sync(series_scope)(self.steward, self.album)

        totals = async_to_sync(album_study_totals)(series, StudyFilters())

        self.assertEqual((totals.patient_count, totals.patient_row_count), (2, 3))
        self.assertEqual(async_to_sync(album_study_totals)(series, StudyFilters(patient_id='PAT')).patient_row_count, 2)


class PatientData:
    """Patient P1 followed over three studies (one named differently), P2 once, ABC and abc (two patients), one study without ID."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        cls.sub_album = Album.objects.create(name='Results', category='algorithm', project=cls.project, parent=cls.album)
        cls.other_album = Album.objects.create(name='Other', category='acquisition', project=cls.project)

        def study(uid, patient_id, day, name='', modalities=('CT',), album=None):
            created = Study.objects.create(orthanc_id=f'o-{uid}', uid=uid, date=day, patient_id=patient_id, patient_name=name, description=f'Study {uid}')
            for index, modality in enumerate(modalities):
                series = Series.objects.create(orthanc_id=f'o-{uid}-{index}', uid=f'{uid}.{index}', modality=modality, study=created)
                (album or cls.album).series.add(series)
            return created

        cls.p1_first = study('p1a', 'P1', date(2023, 3, 2), 'DOE^JOHN', ('MR', 'SEG'))
        cls.p1_second = study('p1b', 'P1', date(2024, 1, 12), 'DOE^JOHN')
        cls.p1_last = study('p1c', 'P1', date(2025, 6, 5), 'DOE^J')
        study('p2', 'P2', date(2024, 5, 1), 'ROE^JANE', ('PT',))
        study('upper', 'ABC', None)
        study('lower', 'abc', date(2020, 1, 1))
        study('none', '', date(2021, 1, 1))
        # A PT series of P1 held by another album only, and a segmentation of the sub-album only.
        cls.other_album.series.add(Series.objects.create(orthanc_id='o-foreign', uid='foreign', modality='PT', study=cls.p1_last))
        cls.sub_album.series.add(Series.objects.create(orthanc_id='o-seg', uid='seg', modality='SEG', study=cls.p1_second))

    def rows(self, album=None, filters=None, sort=None, page=1):
        series = async_to_sync(series_scope)(self.steward, album or self.album, inherited=not (filters and filters.own_only))
        return async_to_sync(album_patient_rows)(series, filters or StudyFilters(), sort or Sort(key='patient_id'), page)

    def row(self, patient_id, **kwargs):
        return next(row for row in self.rows(**kwargs).rows if row.patient_id == patient_id)


class TestPatientRows(PatientData, TestCase):
    def test_one_row_per_patient_id_in_the_order_of_the_ids(self):
        page = self.rows()

        # ABC and abc are two patients; the studies without ID are one more row, first.
        self.assertEqual([row.patient_id for row in page.rows], ['', 'ABC', 'abc', 'P1', 'P2'])
        self.assertFalse(page.has_next)

    def test_a_row_sums_up_the_studies_of_the_patient(self):
        row = self.row('P1')

        self.assertEqual((row.study_count, row.series_count), (3, 4))
        self.assertEqual((row.first_date, row.last_date), (date(2023, 3, 2), date(2025, 6, 5)))
        # The PT series of P1 is held by another album: it counts nowhere.
        self.assertEqual(row.modalities, ['CT', 'MR', 'SEG'])

    def test_every_name_of_the_patient_id_is_kept(self):
        self.assertEqual(self.row('P1').names, ['DOE^J', 'DOE^JOHN'])
        self.assertEqual(self.row('ABC').names, [])

    def test_a_row_carries_its_studies_and_their_series_for_the_selection(self):
        row = self.row('P1')

        studies = json.loads(row.selection_json)
        # Latest first, as their rows once the patient is expanded.
        self.assertEqual([study['orthanc_id'] for study in studies], ['o-p1c', 'o-p1b', 'o-p1a'])
        self.assertEqual(studies[2], {'orthanc_id': 'o-p1a', 'series': [['p1a.0', 'o-p1a-0'], ['p1a.1', 'o-p1a-1']]})

    def test_the_filters_select_studies_then_patients_are_grouped(self):
        """Choice A: a patient shows only its listed studies, and one without any is not listed."""
        page = self.rows(filters=StudyFilters(modalities=('CT',)))

        self.assertEqual([row.patient_id for row in page.rows], ['', 'ABC', 'abc', 'P1'])
        row = self.row('P1', filters=StudyFilters(modalities=('CT',)))
        self.assertEqual((row.study_count, row.series_count, row.modalities), (2, 2, ['CT']))
        self.assertEqual([study['orthanc_id'] for study in json.loads(row.selection_json)], ['o-p1c', 'o-p1b'])

    def test_a_sub_album_counts_its_inherited_series_unless_only_its_own_are_listed(self):
        self.assertEqual(self.row('P1', album=self.sub_album).series_count, 5)

        page = self.rows(album=self.sub_album, filters=StudyFilters(own_only=True))

        [row] = page.rows
        self.assertEqual((row.patient_id, row.study_count, row.series_count, row.modalities), ('P1', 1, 1, ['SEG']))

    def test_a_page_carries_the_series_of_its_patients_up_to_a_budget(self):
        """Past PATIENT_PAGE_INLINE_SERIES series on the page, a patient's row no longer carries them: the page would grow without
        bound with one patient of thousands of studies. Its summary stays whole."""
        with patch('apps.albums.services.study_filters.PATIENT_PAGE_INLINE_SERIES', 3):
            rows = {row.patient_id: row for row in self.rows().rows}

        # In the order of the page: '', ABC and abc (one series each) fill the budget; P1 (4) and P2 (1) come past it.
        self.assertEqual([patient_id for patient_id, row in rows.items() if row.studies is None], ['P1', 'P2'])
        self.assertIsNone(rows['P1'].selection_json)
        self.assertEqual(json.loads(rows['abc'].selection_json), [{'orthanc_id': 'o-lower', 'series': [['lower.0', 'o-lower-0']]}])
        p1 = rows['P1']
        self.assertEqual((p1.study_count, p1.series_count, p1.first_date, p1.last_date), (3, 4, date(2023, 3, 2), date(2025, 6, 5)))
        self.assertEqual((p1.names, p1.modalities), (['DOE^J', 'DOE^JOHN'], ['CT', 'MR', 'SEG']))

    def test_a_patient_past_the_budget_counts_only_its_listed_studies(self):
        with patch('apps.albums.services.study_filters.PATIENT_PAGE_INLINE_SERIES', 0):
            row = self.row('P1', filters=StudyFilters(modalities=('CT',)))

        self.assertEqual((row.study_count, row.series_count, row.modalities, row.names), (2, 2, ['CT'], ['DOE^J', 'DOE^JOHN']))

    def test_the_exact_patient_filter_keeps_one_row(self):
        self.assertEqual([row.patient_id for row in self.rows(filters=StudyFilters(exact_patient_id='abc')).rows], ['abc'])


class TestPatientSort(TestCase):
    """Every column sorts the patients on the database, across pages, ties kept in patient ID order."""

    @classmethod
    def setUpTestData(cls):
        rng = random.Random(11)  # noqa: S311 (test data, not a secret)
        cls.user = User.objects.create_superuser('root', 'root@example.com', 'pw')
        project = Project.objects.create(name='Sort')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        other = Album.objects.create(name='Other', category='acquisition', project=project)
        # Lower case twins (P007 and p007) tie on the patient ID sort; few names and dates, so that every column has ties.
        patient_ids = [f'P{index:03d}' for index in range(PATIENT_PAGE_SIZE + 20)] + [f'p{index:03d}' for index in range(0, 30, 3)] + ['']
        for index, patient_id in enumerate(patient_ids):
            for k in range(rng.randint(1, 3)):
                day = rng.choice([None, date(2024, 1, 1), date(2024, 1, 2), date(2025, 1, 1)])
                study = Study.objects.create(
                    orthanc_id=f'o{index}-{k}', uid=f'9.{index}.{k}', patient_id=patient_id, patient_name=rng.choice(['', 'DOE^JOHN', 'ROE^JANE', 'roe^ann']), date=day
                )
                for m in range(rng.randint(1, 3)):
                    series = Series.objects.create(orthanc_id=f'o{index}-{k}-{m}', uid=f'9.{index}.{k}.{m}', modality=rng.choice(['CT', 'MR', 'PT', 'SEG', '']), study=study)
                    rng.choice([cls.album, cls.album, cls.album, other]).series.add(series)

    def _expected(self, scope):
        """Each patient's sort values, computed from the rows of the database without the service."""
        patients = {}
        for study in Study.objects.filter(pk__in=scope.values('study_id')):
            patient = patients.setdefault(study.patient_id, {'studies': 0, 'series': 0, 'dates': [], 'names': [], 'modalities': set()})
            patient['studies'] += 1
            patient['dates'] += [study.date] if study.date else []
            patient['names'] += [study.patient_name.lower()] if study.patient_name else []
            for modality in scope.filter(study=study).values_list('modality', flat=True):
                patient['series'] += 1
                patient['modalities'] |= {modality} - {''}
        return patients

    def _oracle(self, scope, sort):
        patients = self._expected(scope)

        def nullable(value):
            return (0, '') if value is None else (1, value)

        keys = {
            'patient_id': lambda pid: pid.lower(),
            'patient_name': lambda pid: nullable(min(patients[pid]['names'], default=None)),
            'studies': lambda pid: patients[pid]['studies'],
            'series': lambda pid: patients[pid]['series'],
            'first_date': lambda pid: nullable(min(patients[pid]['dates'], default=None)),
            'last_date': lambda pid: nullable(max(patients[pid]['dates'], default=None)),
            'modalities': lambda pid: ','.join(sorted(patients[pid]['modalities'])),
        }
        return sorted(sorted(patients), key=keys[sort.key], reverse=sort.descending)

    def _paged(self, scope, sort):
        patient_ids, page = [], 1
        while True:
            result = async_to_sync(album_patient_rows)(scope, StudyFilters(), sort, page)
            patient_ids += [row.patient_id for row in result.rows]
            if not result.has_next:
                return patient_ids
            self.assertEqual(len(result.rows), PATIENT_PAGE_SIZE)
            page += 1

    def test_every_column_in_both_directions_across_pages(self):
        scope = async_to_sync(series_scope)(self.user, self.album)
        self.assertEqual(set(PATIENT_SORT_KEYS), {'patient_id', 'patient_name', 'studies', 'series', 'first_date', 'last_date', 'modalities'})
        for key in PATIENT_SORT_KEYS:
            for descending in (False, True):
                with self.subTest(key=key, descending=descending):
                    sort = Sort(key=key, descending=descending)
                    self.assertEqual(self._paged(scope, sort), self._oracle(scope, sort))

    def test_the_modalities_sort_of_old_sqlite_gives_the_same_order(self):
        scope = async_to_sync(series_scope)(self.user, self.album)
        with patch('apps.albums.services.study_filters.sorted_aggregates_supported', return_value=False):
            for descending in (False, True):
                with self.subTest(descending=descending):
                    sort = Sort(key='modalities', descending=descending)
                    self.assertEqual(self._paged(scope, sort), self._oracle(scope, sort))

    def test_three_queries_per_page(self):
        """The patient IDs of the page, their summaries, the series they carry; one more for the patients past the budget."""
        scope = async_to_sync(series_scope)(self.user, self.album)
        keys = [key for key in PATIENT_SORT_KEYS if key != 'modalities' or sorted_aggregates_supported()]
        if not keys:
            raise SkipTest('unreachable')
        for key in keys:
            with self.subTest(key=key), self.assertNumQueries(3):
                async_to_sync(album_patient_rows)(scope, StudyFilters(), Sort(key=key), 1)
        with patch('apps.albums.services.study_filters.PATIENT_PAGE_INLINE_SERIES', 20), self.assertNumQueries(4):
            page = async_to_sync(album_patient_rows)(scope, StudyFilters(), Sort(key='patient_id'), 1)
        self.assertTrue(any(row.studies is None for row in page.rows))


class TestPatientViewPage(PatientData, TestCase):
    def setUp(self):
        self.client.force_login(self.steward)
        self.url = reverse('album_studies', args=[self.album.album_id])
        self.studies_url = reverse('album_patient_studies', args=[self.album.album_id])

    def test_lists_one_row_per_patient(self):
        response = self.client.get(self.url, {'view': 'patients'})

        self.assertTemplateUsed(response, 'partials/patient_rows.html')
        self.assertTemplateNotUsed(response, 'partials/study_rows.html')
        self.assertTrue(response.context['patient_view'])
        self.assertEqual([row.patient_id for row in response.context['content']], ['', 'ABC', 'abc', 'P1', 'P2'])
        self.assertContains(response, 'No patient ID')
        # The totals are those of the study view: the filters select studies.
        self.assertEqual((response.context['study_count'], response.context['patient_row_count']), (7, 5))

    def test_the_study_view_stays_the_default(self):
        response = self.client.get(self.url)

        self.assertFalse(response.context['patient_view'])
        self.assertTemplateUsed(response, 'partials/study_rows.html')
        self.assertNotContains(response, 'name="view"')

    def test_a_patient_id_with_several_names_says_so(self):
        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, 'title="Names of this patient ID in its studies: DOE^J, DOE^JOHN"')
        self.assertContains(response, '>+1</span>')

    def test_the_switch_keeps_the_filters_and_the_sorts_both_views_share(self):
        response = self.client.get(self.url, {'modality': 'CT', 'sort': '-series', 'page': '3'})

        self.assertEqual(response.context['view_links'], {'studies': f'{self.url}?modality=CT&sort=-series', 'patients': f'{self.url}?modality=CT&sort=-series&view=patients'})
        self.assertContains(response, f'href="{self.url}?modality=CT&amp;sort=-series&amp;view=patients"')

        # The sort by date is not one of the patient view: it goes.
        response = self.client.get(self.url, {'sort': 'date'})
        self.assertEqual(response.context['view_links']['patients'], f'{self.url}?view=patients')
        response = self.client.get(self.url, {'view': 'patients', 'sort': '-last_date'})
        self.assertEqual(response.context['view_links']['studies'], self.url)

    def test_the_filters_and_the_refresh_keep_the_view(self):
        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, '<input type="hidden" name="view" value="patients" form="study-filters">')
        self.assertContains(response, f'href="{self.url}?view=patients" data-clear-filters')

    def test_a_patient_checkbox_carries_its_listed_studies_and_their_series(self):
        response = self.client.get(self.url, {'view': 'patients', 'modality': 'CT'})

        carried = {
            match.group(1): json.loads(html.unescape(match.group(2)))
            for match in re.finditer(r'data-patient-id="([^"]*)"\s+data-patient-studies="([^"]*)"', response.content.decode())
        }
        self.assertEqual(carried['P1'], [{'orthanc_id': 'o-p1c', 'series': [['p1c.0', 'o-p1c-0']]}, {'orthanc_id': 'o-p1b', 'series': [['p1b.0', 'o-p1b-0']]}])
        self.assertEqual(set(carried), {'', 'ABC', 'abc', 'P1'})

    def test_a_patient_past_the_budget_gets_the_url_of_its_selection(self):
        with patch('apps.albums.services.study_filters.PATIENT_PAGE_INLINE_SERIES', 3):
            response = self.client.get(self.url, {'view': 'patients', 'own': '1', 'sort': '-studies'})

        selection_url = reverse('album_study_selection', args=[self.album.album_id])
        self.assertRegex(response.content.decode(), rf'data-patient-id="P1"\s+data-patient-selection-url="{re.escape(selection_url)}\?own=1&amp;patient=P1"')
        self.assertContains(response, 'data-patient-studies=', count=3)
        self.assertEqual(len(re.findall(r'data-patient-row\s+data-patient-id=', response.content.decode())), 5)

    def test_the_selection_of_a_patient_follows_the_filters_of_the_page(self):
        response = self.client.get(reverse('album_study_selection', args=[self.album.album_id]), {'patient': 'P1', 'modality': 'CT'})

        self.assertEqual([study['orthanc_id'] for study in response.json()['studies']], ['o-p1c', 'o-p1b'])

    def test_an_unknown_sort_falls_back_to_the_patient_id(self):
        response = self.client.get(self.url, {'view': 'patients', 'sort': 'date'})

        self.assertEqual(response.context['sort'], Sort(key='patient_id'))

    def test_a_patient_row_loads_its_studies_with_the_filters_of_the_page(self):
        response = self.client.get(self.url, {'view': 'patients', 'modality': 'CT', 'sort': '-studies'})

        self.assertContains(response, f'hx-get="{self.studies_url}?modality=CT&amp;patient=P1"')
        self.assertContains(response, f'hx-get="{self.studies_url}?modality=CT&amp;patient="')
        self.assertContains(response, 'hx-trigger="expandPatient"')

    def test_a_patient_id_is_carried_intact_by_the_url_of_its_studies(self):
        study = Study.objects.create(orthanc_id='o-odd', uid='odd', patient_id='A&B #1+/"x"')
        self.album.series.add(Series.objects.create(orthanc_id='o-odd-0', uid='odd.0', modality='CT', study=study))

        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, f'hx-get="{self.studies_url}?patient=A%26B%20%231%2B%2F%22x%22"')
        studies = self.client.get(self.studies_url, {'patient': 'A&B #1+/"x"'})
        self.assertEqual([row['study'].uid for row in studies.context['content']], ['odd'])

    def test_the_studies_of_a_patient_latest_first_without_the_patient_columns(self):
        response = self.client.get(self.studies_url, {'patient': 'P1'})

        self.assertTemplateUsed(response, 'partials/patient_studies.html')
        self.assertEqual([row['study'].uid for row in response.context['content']], ['p1c', 'p1b', 'p1a'])
        self.assertContains(response, 'data-study-orthanc-id="o-p1a"')
        self.assertNotContains(response, 'DOE^JOHN')
        self.assertContains(response, 'colspan="6"', count=3)

    def test_the_studies_of_a_patient_follow_the_filters(self):
        self.assertEqual([row['study'].uid for row in self.client.get(self.studies_url, {'patient': 'P1', 'modality': 'CT'}).context['content']], ['p1c', 'p1b'])
        self.assertEqual([row['study'].uid for row in self.client.get(self.studies_url, {'patient': ''}).context['content']], ['none'])

    def test_the_studies_of_a_patient_of_a_sub_album_keep_the_own_series_filter(self):
        url = reverse('album_patient_studies', args=[self.sub_album.album_id])

        response = self.client.get(url, {'patient': 'P1', 'own': '1'})

        self.assertEqual([row['study'].uid for row in response.context['content']], ['p1b'])
        self.assertContains(response, '/?own=1" hx-trigger="expand"')
        self.assertEqual(len(self.client.get(url, {'patient': 'P1'}).context['content']), 3)

    def test_the_studies_of_a_patient_require_the_patient(self):
        self.assertEqual(self.client.get(self.studies_url).status_code, 404)

    def test_the_studies_of_a_patient_require_seeing_the_album(self):
        self.client.force_login(User.objects.create_user(username='outsider', password='x'))

        self.assertEqual(self.client.get(self.studies_url, {'patient': 'P1'}).status_code, 404)


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class TestPatientViewerLink(PatientData, TestCase):
    """The eye icon of a patient row: their listed studies together in the external viewer (open_patient_viewer)."""

    def setUp(self):
        self.client.force_login(self.steward)
        self.url = reverse('album_studies', args=[self.album.album_id])
        self.viewer_url = reverse('open_patient_viewer', args=[self.album.album_id])

    def test_every_patient_with_an_id_has_one_with_the_filters_of_the_page(self):
        response = self.client.get(self.url, {'view': 'patients', 'modality': 'CT', 'sort': '-studies'})

        self.assertContains(response, f'href="{self.viewer_url}?modality=CT&amp;patient=P1"')
        # ABC, abc, P1: the studies without patient ID are not one patient, and P2 has no CT.
        self.assertContains(response, 'class="patient-viewer', count=3)
        self.assertNotContains(response, f'href="{self.viewer_url}?modality=CT&amp;patient="')

    def test_it_says_how_many_studies_it_opens(self):
        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, 'title="Open the 3 studies of the patient in the viewer"')
        self.assertContains(response, 'title="Open the study of the patient in the viewer"', count=3)

    @override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, 'MAX_STUDIES': 2})
    def test_past_the_maximum_it_says_it_opens_the_latest(self):
        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, 'title="Open the 2 latest studies of the patient in the viewer"')

    def test_a_patient_id_is_carried_intact_by_its_url(self):
        study = Study.objects.create(orthanc_id='o-odd', uid='odd', patient_id='A&B #1+/"x"')
        self.album.series.add(Series.objects.create(orthanc_id='o-odd-0', uid='odd.0', modality='CT', study=study))

        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, f'href="{self.viewer_url}?patient=A%26B%20%231%2B%2F%22x%22"')

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_OFF)
    def test_none_without_an_external_viewer(self):
        self.assertNotContains(self.client.get(self.url, {'view': 'patients'}), 'patient-viewer')


class TestPatientViewScroll(TestCase):
    """The patient view lists PATIENT_PAGE_SIZE patients; its last row loads the next ones, a patient's last study row its next studies."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        # A patient followed over more than a page of studies, then many patients with one study each.
        patients = ['FOLLOWED'] * (STUDY_PAGE_SIZE + 3) + [f'P{index:03d}' for index in range(PATIENT_PAGE_SIZE + 5)]
        studies = Study.objects.bulk_create(
            Study(orthanc_id=f'o{index}', uid=f'u{index}', patient_id=patient_id, date=date(2024, 1, 1)) for index, patient_id in enumerate(patients)
        )
        cls.album.series.add(*Series.objects.bulk_create(Series(orthanc_id=f'r{study.uid}', uid=f's{study.uid}', modality='CT', study=study) for study in studies))
        cls.patient_count = PATIENT_PAGE_SIZE + 6

    def setUp(self):
        self.client.force_login(self.steward)
        self.url = reverse('album_studies', args=[self.album.album_id])

    def test_the_next_page_of_patients_returns_only_their_rows(self):
        first = self.client.get(self.url, {'view': 'patients', 'modality': 'CT'})
        second = self.client.get(self.url, {'view': 'patients', 'modality': 'CT', 'page': '2'}, headers={'HX-Request': 'true'})

        self.assertEqual(len(first.context['content']), PATIENT_PAGE_SIZE)
        self.assertEqual(first.context['next_page_url'], f'{self.url}?view=patients&modality=CT&page=2')
        self.assertTemplateUsed(second, 'partials/patient_page_rows.html')
        self.assertTemplateNotUsed(second, 'album_studies.html')
        patient_ids = [row.patient_id for row in first.context['content'] + second.context['content']]
        self.assertEqual(len(set(patient_ids)), self.patient_count)
        # The rows of each page get their own IDs.
        self.assertContains(second, 'id="patient-studies-2-1"')

    def test_the_banner_offers_every_patient_of_the_list(self):
        response = self.client.get(self.url, {'view': 'patients'})

        self.assertContains(response, f'Select all {self.patient_count} patients of the album')
        self.assertContains(response, 'aria-label="Select the listed patients"')

    def test_the_studies_of_a_patient_past_a_page(self):
        url = reverse('album_patient_studies', args=[self.album.album_id])

        first = self.client.get(url, {'patient': 'FOLLOWED'})
        second = self.client.get(url, {'patient': 'FOLLOWED', 'page': '2'}, headers={'HX-Request': 'true'})

        self.assertEqual(len(first.context['content']), STUDY_PAGE_SIZE)
        self.assertEqual(first.context['next_page_url'], f'{url}?patient=FOLLOWED&page=2')
        self.assertTemplateUsed(second, 'partials/study_page_rows.html')
        self.assertTemplateNotUsed(second, 'partials/patient_studies.html')
        self.assertEqual(len(second.context['content']), 3)
        self.assertContains(first, '<td colspan="6" class="px-4 py-4 text-center text-sm text-slate-400">')
