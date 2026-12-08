"""The album page links the direct sub-albums the user sees, next to its parent: the way from a source to its results."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership


class TestSubAlbumLinks(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='user', password='x')
        project = Project.objects.create(name='Project')
        ProjectMembership.objects.create(project=project, user=cls.user)
        cls.album = Album.objects.create(name='Source', category='acquisition', project=project)
        cls.masks = Album.objects.create(name='masks', category='algorithm', project=project, parent=cls.album)
        cls.review = Album.objects.create(name='Review', category='human', project=project, parent=cls.album)
        cls.hidden = Album.objects.create(name='Hidden child', category='human', project=project, parent=cls.album)
        cls.grandchild = Album.objects.create(name='Grandchild', category='human', project=project, parent=cls.masks)
        for album in (cls.album, cls.masks, cls.review, cls.grandchild):
            AlbumMembership.objects.create(album=album, user=cls.user)

    def setUp(self):
        self.client.force_login(self.user)

    def test_links_the_visible_direct_sub_albums_by_name(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertEqual(response.context['sub_albums'], [self.masks, self.review])
        self.assertContains(response, 'Sub-albums:')
        self.assertContains(response, f'href="{reverse("album_studies", args=[self.masks.album_id])}"')
        self.assertNotContains(response, 'Hidden child')
        self.assertNotContains(response, 'Grandchild')

    def test_nothing_shown_without_sub_album(self):
        response = self.client.get(reverse('album_studies', args=[self.review.album_id]))

        self.assertNotContains(response, 'Sub-albums:')

    def test_translated(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]), HTTP_ACCEPT_LANGUAGE='de')

        self.assertContains(response, 'Unteralben:')
