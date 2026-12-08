"""Favorite albums: starred on the album page, listed at the top of the projects page while the user sees them."""

import re
from http import HTTPStatus

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, FavoriteAlbum, Project, ProjectMembership
from apps.albums.services.favorites import favorite_albums


class FavoritesTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='user', password='x')
        cls.other_user = User.objects.create_user(username='other', password='x')
        cls.project = Project.objects.create(name='Lung')
        cls.archive = Project.objects.create(name='archive')
        for project in (cls.project, cls.archive):
            ProjectMembership.objects.create(project=project, user=cls.user)
        cls.album = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.cohort = Album.objects.create(name='Cohort', category='human', project=cls.project)
        cls.old = Album.objects.create(name='Old CT', category='acquisition', project=cls.archive)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=cls.project)
        for album in (cls.album, cls.cohort, cls.old):
            AlbumMembership.objects.create(album=album, user=cls.user)

    def setUp(self):
        self.client.force_login(self.user)

    def star(self, album: Album, favorite: str = '1', **headers):
        return self.client.post(reverse('favorite_album', args=[album.album_id]), {'favorite': favorite}, **headers)


class TestStarAlbum(FavoritesTestCase):
    def test_starring_without_js_goes_back_to_the_album(self):
        response = self.star(self.album)

        self.assertRedirects(response, reverse('album_studies', args=[self.album.album_id]), fetch_redirect_response=False)
        self.assertTrue(FavoriteAlbum.objects.filter(user=self.user, album=self.album).exists())

    def test_starring_twice_keeps_one_favorite(self):
        self.star(self.album)
        self.star(self.album)

        self.assertEqual(FavoriteAlbum.objects.filter(user=self.user).count(), 1)

    def test_unstarring(self):
        self.star(self.album)

        self.star(self.album, favorite='0')

        self.assertFalse(FavoriteAlbum.objects.exists())

    def test_htmx_swaps_the_star_with_its_new_state(self):
        response = self.star(self.album, HTTP_HX_REQUEST='true')

        self.assertTemplateUsed(response, 'partials/favorite_button.html')
        self.assertContains(response, 'aria-pressed="true"')
        self.assertContains(response, 'name="favorite" value="0"')
        self.assertContains(response, 'Remove from favorites')

    def test_an_album_the_user_does_not_see_answers_404(self):
        self.assertEqual(self.star(self.hidden).status_code, HTTPStatus.NOT_FOUND)
        self.assertFalse(FavoriteAlbum.objects.exists())

    def test_get_is_not_allowed(self):
        response = self.client.get(reverse('favorite_album', args=[self.album.album_id]))

        self.assertEqual(response.status_code, HTTPStatus.METHOD_NOT_ALLOWED)

    def test_the_album_page_shows_the_state_of_the_star(self):
        url = reverse('album_studies', args=[self.album.album_id])
        self.assertContains(self.client.get(url), 'aria-pressed="false"')

        self.star(self.album)

        self.assertContains(self.client.get(url), 'aria-pressed="true"')

    def test_favorites_are_per_user(self):
        FavoriteAlbum.objects.create(user=self.other_user, album=self.album)

        self.assertContains(self.client.get(reverse('album_studies', args=[self.album.album_id])), 'aria-pressed="false"')

    def test_deleting_the_album_deletes_its_favorites(self):
        self.star(self.album)

        self.album.delete()

        self.assertFalse(FavoriteAlbum.objects.exists())


class TestFavoriteList(FavoritesTestCase):
    def test_lists_the_starred_albums_by_project_then_name_whatever_the_case(self):
        for album in (self.cohort, self.album, self.old):
            FavoriteAlbum.objects.create(user=self.user, album=album)

        albums = async_to_sync(favorite_albums)(self.user)

        # "archive" before "Lung".
        self.assertEqual([album.name for album in albums], ['Old CT', 'Cohort', 'Source'])

    def test_an_album_the_user_no_longer_sees_is_left_out_until_they_see_it_again(self):
        FavoriteAlbum.objects.create(user=self.user, album=self.cohort)
        membership = AlbumMembership.objects.get(album=self.cohort, user=self.user)
        membership.delete()

        self.assertEqual(async_to_sync(favorite_albums)(self.user), [])

        AlbumMembership.objects.create(album=self.cohort, user=self.user)
        self.assertEqual(async_to_sync(favorite_albums)(self.user), [self.cohort])

    def test_one_query(self):
        FavoriteAlbum.objects.create(user=self.user, album=self.album)

        with self.assertNumQueries(1):
            async_to_sync(favorite_albums)(self.user)

    def test_the_projects_page_links_the_favorites(self):
        FavoriteAlbum.objects.create(user=self.user, album=self.cohort)

        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, 'Favorite albums')
        self.assertContains(response, f'href="{reverse("album_studies", args=[self.cohort.album_id])}"')

    def test_no_section_without_favorite(self):
        self.assertNotContains(self.client.get(reverse('list_projects')), 'Favorite albums')

    def test_the_filtered_table_does_not_repeat_the_section(self):
        FavoriteAlbum.objects.create(user=self.user, album=self.cohort)

        response = self.client.get(reverse('list_projects'), {'search': 'lung'}, HTTP_HX_REQUEST='true')

        self.assertNotContains(response, 'Favorite albums')

    def test_translated(self):
        FavoriteAlbum.objects.create(user=self.user, album=self.cohort)

        response = self.client.get(reverse('list_projects'), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'Albums favoris')


class TestStarInAlbumTable(FavoritesTestCase):
    def test_each_album_row_of_a_project_has_its_star(self):
        FavoriteAlbum.objects.create(user=self.user, album=self.cohort)

        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        albums = {album.name: album.is_favorite for album in response.context['albums']}
        self.assertEqual(albums, {'Source': False, 'Cohort': True})
        self.assertContains(response, 'aria-pressed="true"', count=1)
        self.assertContains(response, 'aria-pressed="false"', count=1)

    def test_the_row_star_stops_the_click_that_would_open_the_album(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        stars = re.findall(r'<button[^>]*favorite/"[^>]*>', response.content.decode())
        self.assertEqual(len(stars), 2)
        # The row opens its album on a click that lands outside of its links and buttons (one listener, albums.html).
        self.assertContains(response, "if (row && !event.target.closest('a, button, input, label')) window.location.href = row.dataset.href;")
        self.assertNotContains(response, 'onclick="window.location.href')

    def test_the_row_star_posts_through_the_page_form(self):
        """HTMX sends the token of <body hx-headers>; without JS, the star submits the page's #post-form with its own value.
        The rows hold no token (test_budgets)."""
        page = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        self.assertContains(page, 'form="post-form" formaction="{}" name="favorite" value="1"'.format(reverse('favorite_album', args=[self.album.album_id])), html=False)
        self.assertContains(page, '<form id="post-form" method="post" class="hidden"><input type="hidden" name="csrfmiddlewaretoken"', count=1, html=False)
        self.assertContains(page, 'hx-headers=\'{"X-CSRFToken": "', count=1, html=False)

    def test_the_star_renders_no_template_comment(self):
        for url in (reverse('list_project_albums', args=[self.project.id]), reverse('album_studies', args=[self.album.album_id])):
            with self.subTest(url=url):
                self.assertNotContains(self.client.get(url), 'Star of an album')

    def test_the_compact_star_stays_compact_once_swapped(self):
        response = self.client.post(reverse('favorite_album', args=[self.album.album_id]), {'favorite': '1', 'compact': '1'}, HTTP_HX_REQUEST='true')

        self.assertContains(response, 'class="h-4 w-4"')
        self.assertContains(response, 'hx-vals=\'{"compact": "1"}\'')
