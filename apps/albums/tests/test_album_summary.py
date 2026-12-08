"""The summary above the study list of an album page: patients, studies, series and the period the listed studies cover."""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.core.models import Series, Study


class TestAlbumSummary(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Project')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        studies = [
            # Two studies of the same patient.
            Study.objects.create(orthanc_id='s1', uid='1.1', patient_id='P1', date=date(2019, 3, 4)),
            Study.objects.create(orthanc_id='s2', uid='1.2', patient_id='P1', date=date(2021, 6, 1)),
            Study.objects.create(orthanc_id='s3', uid='1.3', patient_id='P2', date=date(2024, 6, 14)),
            # Without patient ID nor date: counted as a study, not as a patient, and out of the period.
            Study.objects.create(orthanc_id='s4', uid='1.4'),
        ]
        for index, study in enumerate(studies):
            cls.album.series.add(Series.objects.create(orthanc_id=f'series-{index}', uid=f'{study.uid}.1', modality='CT' if index else 'MR', study=study))

    def setUp(self):
        self.client.force_login(self.steward)

    def get(self, **params):
        return self.client.get(reverse('album_studies', args=[self.album.album_id]), params)

    def test_counts_the_distinct_patients_with_an_id(self):
        response = self.get()

        self.assertEqual(response.context['patient_count'], 2)
        self.assertContains(response, '2 patients')

    def test_lists_patients_then_studies_then_series(self):
        content = ' '.join(self.get().content.decode().split())

        self.assertIn('2 patients · 4 studies · 4 series', content)

    def test_shows_the_period_of_the_listed_studies(self):
        response = self.get()

        self.assertEqual((response.context['first_date'], response.context['last_date']), (date(2019, 3, 4), date(2024, 6, 14)))
        self.assertContains(response, '4 March 2019 to 14 June 2024')

    def test_follows_the_filters(self):
        response = self.get(modality='MR')

        self.assertEqual(response.context['patient_count'], 1)
        self.assertContains(response, '1 patient')
        # A single date when the first and last studies are on the same day.
        self.assertContains(response, '>4 March 2019</span>')

    def test_no_period_when_no_listed_study_has_a_date(self):
        Study.objects.exclude(uid='1.4').update(date=None)

        response = self.get()

        self.assertIsNone(response.context['first_date'])
        self.assertNotContains(response, 'Dates of the earliest and latest listed studies')

    def test_translated(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, '2 patients')
        self.assertContains(response, '4 mars 2019 au 14 juin 2024')
