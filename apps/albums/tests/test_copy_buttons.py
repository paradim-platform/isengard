"""One-click copy of album names, patient IDs and names, and descriptions (the copy_button tag of apps/albums/templatetags/buttons.py, handler in base.html)."""

from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.core.models import Series, Study

User = get_user_model()


class TestCopyButtons(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Copy Project')
        cls.album = Album.objects.create(name='Lung "nodules"', description='Thorax CT & follow-up', category='acquisition', project=cls.project)
        cls.study = Study.objects.create(orthanc_id='study-1', uid='1.1', patient_id='PAT-001', patient_name='DOE^JOHN', description='CT THORAX')
        cls.album.series.add(Series.objects.create(orthanc_id='series-1', uid='1.1.1', modality='CT', description='AX 1.25mm LUNG <portal venous> phase', study=cls.study))
        cls.user = User.objects.create_user(username='reader', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        AlbumMembership.objects.create(album=cls.album, user=cls.user)

    def setUp(self):
        self.client.force_login(self.user)

    def assertCopies(self, response, value: str, count: int = 1):
        self.assertContains(response, f'data-copy-text="{value}"', count=count, html=False)

    def test_the_album_page(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        # Escaped in the attribute, read back unescaped by the handler.
        self.assertCopies(response, 'Lung &quot;nodules&quot;')
        self.assertCopies(response, 'Thorax CT &amp; follow-up')
        self.assertCopies(response, 'PAT-001')
        # Twice: the table cell, and its copy folded under the patient ID on phones.
        self.assertCopies(response, 'DOE^JOHN', count=2)
        self.assertCopies(response, 'CT THORAX', count=2)
        # The handler, in base.html.
        self.assertContains(response, "closest('[data-copy-text]')")

    def test_no_button_for_a_missing_value(self):
        Study.objects.filter(pk=self.study.pk).update(patient_name='', description='')

        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertNotContains(response, 'data-copy-text=""', html=False)

    def test_the_album_list(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.pk]))

        self.assertCopies(response, 'Lung &quot;nodules&quot;')
        self.assertCopies(response, 'Thorax CT &amp; follow-up')

    def test_the_study_search(self):
        response = self.client.get(reverse('search_studies'), {'q': 'john'})

        self.assertCopies(response, 'PAT-001')
        self.assertCopies(response, 'DOE^JOHN')
        self.assertCopies(response, 'CT THORAX')

    @patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 0})
    def test_the_series_of_a_study_show_and_copy_their_whole_description(self, _instances):
        response = self.client.get(reverse('study_series', args=[self.album.album_id, self.study.orthanc_id]))

        self.assertCopies(response, 'AX 1.25mm LUNG &lt;portal venous&gt; phase')
        # Wrapped, not cut with an ellipsis.
        self.assertNotContains(response, 'truncate text-sm font-medium')

    def test_the_button_is_translated(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), headers={'accept-language': 'fr'})

        self.assertContains(response, 'aria-label="Copier dans le presse-papiers"', html=False)
