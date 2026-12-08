"""The "Patient IDs" button of the album page: copies the patient IDs of the selected studies, one per line."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project
from apps.core.models import Series, Study


class TestCopyPatientIds(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(username='admin', password='x')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=Project.objects.create(name='Project'))
        study = Study.objects.create(orthanc_id='s1', uid='1.1', patient_id='PAT "1"')
        cls.album.series.add(Series.objects.create(orthanc_id='se1', uid='1.1.1', modality='CT', study=study))

    def setUp(self):
        self.client.force_login(self.user)

    def test_the_button_starts_disabled_among_the_actions(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        # Without data-copy-text until a study is selected: no empty copy button (test_copy_buttons).
        self.assertContains(response, 'id="copy-patient-ids-btn" aria-disabled="true"')
        self.assertContains(response, 'class="btn-add-album disabled')

    def test_each_study_checkbox_carries_its_patient_id_escaped(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertContains(response, 'data-patient-id="PAT &quot;1&quot;"')

    def test_translated(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'ID patients')
