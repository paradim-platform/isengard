"""The "/" shortcut of base.html: each page with a search or filter field marks exactly one with data-shortcut-focus."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project


class TestFocusShortcut(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(username='admin', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)

    def setUp(self):
        self.client.force_login(self.user)

    def test_one_field_per_page(self):
        for url, field in (
            (reverse('list_projects'), 'name="search"'),
            (reverse('list_project_albums', args=[self.project.id]), 'name="search"'),
            (reverse('album_studies', args=[self.album.album_id]), 'name="patient_id"'),
            (reverse('search_studies'), 'name="q"'),
        ):
            with self.subTest(url=url):
                content = self.client.get(url).content.decode()
                marked = [tag for tag in content.split('<input')[1:] if 'data-shortcut-focus' in tag.split('>')[0]]
                self.assertEqual(len(marked), 1)
                self.assertIn(field, marked[0])
                self.assertIn('aria-keyshortcuts="/"', marked[0])

    def test_the_handler_is_on_every_page(self):
        self.assertContains(self.client.get(reverse('list_projects')), "document.querySelector('[data-shortcut-focus]')")
