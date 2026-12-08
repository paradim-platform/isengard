from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.core.models import Series, Study


class StudyAdminSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = get_user_model().objects.create_superuser('root', 'root@example.com', 'pw')
        cls.first = Study.objects.create(orthanc_id='aaaa1111-bbbb2222', uid='1.2.840.111')
        cls.second = Study.objects.create(orthanc_id='cccc3333-dddd4444', uid='1.2.840.222')

    def setUp(self):
        self.client.force_login(self.superuser)

    def search(self, query):
        response = self.client.get(reverse('admin:core_study_changelist'), {'q': query})
        self.assertEqual(response.status_code, 200)
        return list(response.context['cl'].result_list)

    def test_search_by_uid(self):
        self.assertEqual(self.search('1.2.840.222'), [self.second])

    def test_search_by_orthanc_id(self):
        self.assertEqual(self.search('aaaa1111-bbbb2222'), [self.first])

    def test_search_by_partial_uid(self):
        self.assertEqual(self.search('840.111'), [self.first])


class SeriesAdminSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = get_user_model().objects.create_superuser('root', 'root@example.com', 'pw')
        study = Study.objects.create(orthanc_id='study-orthanc', uid='1.2.840.1')
        cls.first = Series.objects.create(orthanc_id='aaaa1111-bbbb2222', uid='1.2.840.1.111', modality='CT', study=study, description='Thorax CT 1mm')
        cls.second = Series.objects.create(orthanc_id='cccc3333-dddd4444', uid='1.2.840.1.222', modality='MR', study=study, description='T1 axial')
        cls.third = Series.objects.create(orthanc_id='eeee5555-ffff6666', uid='1.2.840.1.333', modality='CT', study=study)

    def setUp(self):
        self.client.force_login(self.superuser)

    def search(self, query):
        response = self.client.get(reverse('admin:core_series_changelist'), {'q': query})
        self.assertEqual(response.status_code, 200)
        return list(response.context['cl'].result_list)

    def test_search_by_uid(self):
        self.assertEqual(self.search('1.2.840.1.222'), [self.second])

    def test_search_by_orthanc_id(self):
        self.assertEqual(self.search('aaaa1111-bbbb2222'), [self.first])

    def test_search_by_partial_uid(self):
        self.assertEqual(self.search('1.111'), [self.first])

    def test_search_by_description(self):
        self.assertEqual(self.search('T1 axial'), [self.second])

    def test_search_by_part_of_the_description_ignores_case(self):
        self.assertEqual(self.search('thorax'), [self.first])

    def test_every_word_must_be_found_in_any_order(self):
        self.assertEqual(self.search('ct THORAX'), [self.first])
        self.assertEqual(self.search('thorax axial'), [])

    def test_a_quoted_phrase_is_searched_as_a_whole(self):
        self.assertEqual(self.search('"CT 1mm"'), [self.first])
        self.assertEqual(self.search('"1mm CT"'), [])

    def test_a_series_without_description_is_not_found_by_an_unrelated_word(self):
        self.assertNotIn(self.third, self.search('axial'))

    def test_the_list_shows_the_description_and_how_to_search(self):
        response = self.client.get(reverse('admin:core_series_changelist'), {'q': 'thorax'})

        self.assertContains(response, '<td class="field-description">Thorax CT 1mm</td>', html=True)
        self.assertContains(response, 'Search by series UID, Orthanc ID or description.')

    def test_the_help_text_is_translated(self):
        response = self.client.get(reverse('admin:core_series_changelist'), headers={'accept-language': 'fr'})

        self.assertContains(response, 'Rechercher par UID de série, identifiant Orthanc ou description.')


class PatientSearchTests(TestCase):
    """ADM-01: a superuser finds a study by patient ID; a staff member with the view permission does not."""

    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth.models import Permission

        cls.superuser = get_user_model().objects.create_superuser('root', 'root@example.com', 'pw')
        cls.staff = get_user_model().objects.create_user('staff', 'staff@example.com', 'pw', is_staff=True)
        cls.staff.user_permissions.add(Permission.objects.get(codename='view_study'))
        cls.study = Study.objects.create(orthanc_id='patient-search', uid='1.2.840.9', patient_id='SECRET-PATIENT')

    def search(self, user, query):
        self.client.force_login(user)
        return list(self.client.get(reverse('admin:core_study_changelist'), {'q': query}).context['cl'].result_list)

    def test_superuser_searches_by_patient_id(self):
        self.assertEqual(self.search(self.superuser, 'SECRET-PATIENT'), [self.study])

    def test_staff_does_not(self):
        self.assertEqual(self.search(self.staff, 'SECRET-PATIENT'), [])


class SeriesFormTests(TestCase):
    def test_the_study_is_a_raw_id_not_a_select_of_every_study(self):
        superuser = get_user_model().objects.create_superuser('root', 'root@example.com', 'pw')
        study = Study.objects.create(orthanc_id='form-study', uid='1.2.840.7')
        other = Study.objects.create(orthanc_id='form-other', uid='1.2.840.8')
        series = Series.objects.create(orthanc_id='form-series', uid='1.2.840.7.1', modality='CT', study=study)
        self.client.force_login(superuser)

        response = self.client.get(reverse('admin:core_series_change', args=[series.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f'<option value="{other.pk}"')
        self.assertContains(response, 'vForeignKeyRawIdAdminField')
