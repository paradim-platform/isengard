"""The icon of each album category, before the album's name: in the album tree of the project page and on the album page."""

from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from apps.albums.models import Album, Project
from apps.albums.templatetags.categories import CATEGORY_ICONS
from apps.core.templatetags.icons import ICONS

User = get_user_model()

ICON_OF = {'acquisition': 'photo', 'human': 'user', 'algorithm': 'cpu-chip', 'folder': 'folder', 'snapshot': 'camera'}


def render(album: Album) -> str:
    return Template('{% load categories %}{% category_icon album "h-4 w-4" %}').render(Context({'album': album}))


class TestCategoryIconTag(TestCase):
    def test_every_category_has_an_icon_of_the_sprite(self):
        self.assertEqual(set(CATEGORY_ICONS), set(Album.Category.values))
        self.assertLessEqual(set(CATEGORY_ICONS.values()), ICONS)

    def test_the_icon_is_titled_with_the_translated_category(self):
        album = Album(category='human')

        with override('fr'):
            html = render(album)

        self.assertEqual(html, '<span title="Humain"><svg class="h-4 w-4" aria-hidden="true"><use href="#icon-user"></use></svg></span>')

    def test_no_icon_without_a_category(self):
        self.assertEqual(render(Album(category='')), '')


class TestCategoryIconsOnPages(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(username='admin', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.albums = {
            category: Album.objects.create(name=f'{category} album', category=category, project=cls.project, frozen_at=timezone.now() if category == 'snapshot' else None)
            for category in ICON_OF
        }

    def setUp(self):
        self.client.force_login(self.superuser)

    def test_project_page_marks_each_album_with_its_category(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        for icon in ICON_OF.values():
            with self.subTest(icon=icon):
                self.assertContains(response, f'href="#icon-{icon}"', count=1)

    def test_album_page_marks_the_album_with_its_category(self):
        for category, album in self.albums.items():
            with self.subTest(category=category):
                response = self.client.get(reverse('album_studies', args=[album.album_id]))

                icon = f'<svg class="h-5 w-5 text-sky-300" aria-hidden="true"><use href="#icon-{ICON_OF[category]}">'
                self.assertContains(response, f'<span title="{album.get_category_display()}">{icon}')
                for other in set(ICON_OF.values()) - {ICON_OF[category]}:
                    self.assertNotContains(response, f'href="#icon-{other}"')
