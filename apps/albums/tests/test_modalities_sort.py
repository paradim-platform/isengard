"""PERF-07: the sort by modalities is made by the database, in the order Python's sort of the joined modalities gave."""

import random

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.albums.models import Album, Project
from apps.albums.services.access import series_scope
from apps.albums.services.sorting import Sort
from apps.albums.services.study_filters import STUDY_PAGE_SIZE, StudyFilters, album_study_rows
from apps.core.models import Series, Study

MODALITIES = ['CT', 'MR', 'PT', 'SEG', 'SR', 'CR', 'RTSTRUCT', '']


class TestSortByModalities(TestCase):
    @classmethod
    def setUpTestData(cls):
        rng = random.Random(7)  # noqa: S311 (test data, not a secret)
        cls.user = get_user_model().objects.create_superuser('root', 'root@example.com', 'pw')
        project = Project.objects.create(name='Sort')
        cls.album = Album.objects.create(name='Parent', category='acquisition', project=project)
        cls.sub_album = Album.objects.create(name='Child', category='algorithm', project=project, parent=cls.album)
        other = Album.objects.create(name='Other', category='acquisition', project=project)
        for i in range(130):
            # Patient IDs with ties, so that the order of the ties matters too.
            study = Study.objects.create(orthanc_id=f'ms{i}', uid=f'8.{i}', patient_id=f'P{i % 17:02d}', date=f'2020-01-{1 + i % 28:02d}')
            for k in range(rng.randint(0, 4)):
                series = Series.objects.create(orthanc_id=f'ms{i}-{k}', uid=f'8.{i}.{k}', modality=rng.choice(MODALITIES), study=study)
                rng.choice([cls.album, cls.album, cls.sub_album, other]).series.add(series)

    def _oracle(self, scope, descending):
        """The order the Python sort gave: joined sorted distinct modalities, ties in the default order (patient, latest first, pk)."""
        studies = sorted(Study.objects.filter(pk__in=scope.values('study_id')), key=lambda s: (s.patient_id, -(s.date.toordinal() if s.date else 0), s.pk))
        modalities = {}
        for study_id, modality in scope.exclude(modality='').values_list('study_id', 'modality'):
            modalities.setdefault(study_id, set()).add(modality)
        return [s.pk for s in sorted(studies, key=lambda s: ','.join(sorted(modalities.get(s.pk, ()))), reverse=descending)]

    def _sorted(self, album, descending, inherited=True):
        scope = async_to_sync(series_scope)(self.user, album, inherited=inherited)
        pks, page = [], 1
        while True:
            result = async_to_sync(album_study_rows)(scope, StudyFilters(own_only=not inherited), Sort(key='modalities', descending=descending), page)
            pks += [row['study'].pk for row in result.rows]
            if not result.has_next:
                return scope, pks
            page += 1

    def test_same_order_as_python_on_every_page(self):
        self.assertGreater(Study.objects.filter(series__album=self.album).distinct().count(), STUDY_PAGE_SIZE)
        for album, inherited in ((self.album, True), (self.sub_album, True), (self.sub_album, False)):
            for descending in (False, True):
                with self.subTest(album=album.name, inherited=inherited, descending=descending):
                    scope, pks = self._sorted(album, descending, inherited)
                    self.assertGreater(len(pks), STUDY_PAGE_SIZE) if album == self.album else None
                    self.assertEqual(pks, self._oracle(scope, descending))

    def test_same_order_with_the_python_sort_of_old_sqlite(self):
        from unittest.mock import patch

        with patch('apps.albums.services.study_filters.sorted_aggregates_supported', return_value=False):
            for descending in (False, True):
                with self.subTest(descending=descending):
                    scope, pks = self._sorted(self.album, descending)
                    self.assertEqual(pks, self._oracle(scope, descending))

    def test_two_queries_per_page(self):
        from unittest import SkipTest

        from apps.albums.services.study_filters import sorted_aggregates_supported

        if not sorted_aggregates_supported():
            raise SkipTest('no ordered aggregate on this SQLite: the sort is made in Python')
        scope = async_to_sync(series_scope)(self.user, self.album)
        with self.assertNumQueries(2):
            async_to_sync(album_study_rows)(scope, StudyFilters(), Sort(key='modalities'), 2)
