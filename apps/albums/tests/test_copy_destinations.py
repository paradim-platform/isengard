"""SEC-5 (#85): the copy destination list only offers albums the user can upload to."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project

User = get_user_model()


class TestCopyDestinationAlbums(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Copy Project')
        other_project = Project.objects.create(name='Other Project')
        cls.source = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.uploadable = Album.objects.create(name='Uploadable', category='acquisition', project=cls.project)
        group_uploadable = Album.objects.create(name='Group Uploadable', category='acquisition', project=cls.project)
        stewarded = Album.objects.create(name='Stewarded', category='acquisition', project=cls.project)
        Album.objects.create(name='Other Project Album', category='acquisition', project=other_project)
        read_only = Album.objects.create(name='Read-only', category='acquisition', project=cls.project)
        Album.objects.create(name='Public', category='acquisition', project=cls.project, public=True)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=cls.project)

        # Can also upload to the source album, which must not open up every album of the platform.
        cls.copier = User.objects.create_user(username='copier', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.copier, can_copy_data=True, can_upload=True)
        AlbumMembership.objects.create(album=cls.uploadable, user=cls.copier, can_upload=True)
        AlbumMembership.objects.create(album=read_only, user=cls.copier, can_download=True)
        stewarded.stewards.add(cls.copier)
        other_project.stewards.add(cls.copier)
        uploaders = Group.objects.create(name='uploaders')
        cls.copier.groups.add(uploaders)
        AlbumMembership.objects.create(album=group_uploadable, group=uploaders, can_upload=True)
        AlbumMembership.objects.create(album=read_only, group=uploaders, can_download=True)
        # Granted both directly and through the group: the album must still be offered once.
        AlbumMembership.objects.create(album=cls.uploadable, group=uploaders, can_upload=True)

        # Cannot upload to the source album, but can upload elsewhere.
        cls.copier_without_upload = User.objects.create_user(username='copier_without_upload', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.copier_without_upload, can_copy_data=True)
        AlbumMembership.objects.create(album=cls.uploadable, user=cls.copier_without_upload, can_upload=True)

        # Can upload elsewhere, but not copy data out of the source album.
        cls.downloader = User.objects.create_user(username='downloader', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.downloader, can_download=True)
        AlbumMembership.objects.create(album=cls.uploadable, user=cls.downloader, can_upload=True)
        # Someone else's upload right on an album the copier is a member of must not count for the copier.
        AlbumMembership.objects.create(album=read_only, user=cls.downloader, can_upload=True)

        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.superuser = User.objects.create_superuser(username='admin', password='x')

    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False)
        self.url = reverse('get_copy_destination_albums', kwargs={'project_id': self.project.id, 'album_id': self.source.album_id})

    def _offered_album_names(self, response) -> list[str]:
        return [album.name for album in response.context['albums'] if album.is_destination]

    # Access to the source album is checked first.

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 404)

    def test_member_without_can_copy_data_is_offered_no_album(self):
        self.client.force_login(self.downloader)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._offered_album_names(response), [])

    # Only albums the user can upload to are offered, whatever their rights on the source album.

    def test_offers_only_the_albums_the_user_can_upload_to(self):
        self.client.force_login(self.copier)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        # By name, in the source's project only: the copier also stewards the other project.
        self.assertEqual(self._offered_album_names(response), ['Group Uploadable', 'Stewarded', 'Uploadable'])
        self.assertNotContains(response, 'Other Project Album')
        self.assertNotContains(response, self.hidden.album_id)

    def test_upload_right_on_the_source_album_is_not_required(self):
        self.client.force_login(self.copier_without_upload)

        response = self.client.get(self.url)

        self.assertEqual(self._offered_album_names(response), ['Uploadable'])

    def test_superuser_is_offered_every_other_album(self):
        self.client.force_login(self.superuser)

        response = self.client.get(self.url)

        self.assertEqual(
            self._offered_album_names(response),
            ['Group Uploadable', 'Hidden', 'Public', 'Read-only', 'Stewarded', 'Uploadable'],
        )

    def test_number_of_queries_does_not_grow_with_the_number_of_albums(self):
        self.client.force_login(self.copier)
        self.client.get(self.url)  # warm-up: one-off lookups cached by the first request must not skew the comparison
        with CaptureQueriesContext(connection) as before:
            self.client.get(self.url)

        for i in range(5):
            album = Album.objects.create(name=f'Extra {i}', category='acquisition', project=self.project)
            AlbumMembership.objects.create(album=album, user=self.copier, can_upload=True)
        with CaptureQueriesContext(connection) as after:
            response = self.client.get(self.url)

        self.assertEqual(len(after), len(before))
        self.assertEqual(len(self._offered_album_names(response)), 8)


class TestCopyDestinationTree(TestCase):
    """The destinations are shown in the tree of the source's project, under their parent albums."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='member', password='x')
        cls.project = Project.objects.create(name='Project A')
        other_project = Project.objects.create(name='Project B')
        cls.source = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.source_results = Album.objects.create(name='Results', category='algorithm', project=cls.project, parent=cls.source)
        # Seen, but not a destination: shown for its place in the tree only.
        cls.read_only_parent = Album.objects.create(name='Read-only Parent', category='acquisition', project=cls.project)
        cls.other_results = Album.objects.create(name='Corrections', category='algorithm', project=cls.project, parent=cls.read_only_parent)
        cls.hidden_parent = Album.objects.create(name='Hidden Parent', category='acquisition', project=cls.project)
        cls.orphan = Album.objects.create(name='Orphan', category='algorithm', project=cls.project, parent=cls.hidden_parent)
        # The user may upload to it, but a copy never leaves its project.
        cls.elsewhere = Album.objects.create(name='Elsewhere', category='acquisition', project=other_project)

        AlbumMembership.objects.create(album=cls.source, user=cls.user, can_copy_data=True)
        AlbumMembership.objects.create(album=cls.source_results, user=cls.user, can_upload=True)
        AlbumMembership.objects.create(album=cls.read_only_parent, user=cls.user, can_download=True)
        AlbumMembership.objects.create(album=cls.other_results, user=cls.user, can_upload=True)
        AlbumMembership.objects.create(album=cls.orphan, user=cls.user, can_upload=True)
        AlbumMembership.objects.create(album=cls.elsewhere, user=cls.user, can_upload=True)

    def setUp(self):
        self.client = Client(raise_request_exception=False)
        self.client.force_login(self.user)
        self.response = self.client.get(reverse('get_copy_destination_albums', kwargs={'project_id': self.project.id, 'album_id': self.source.album_id}))

    def _rows(self) -> list[tuple[str, int, bool]]:
        return [(album.name, album.level, album.is_destination) for album in self.response.context['albums']]

    def test_destinations_are_listed_under_their_parents(self):
        self.assertEqual(
            self._rows(),
            [
                ('Orphan', 0, True),
                ('Read-only Parent', 0, False),
                ('Corrections', 1, True),
                ('Source', 0, False),
                ('Results', 1, True),
            ],
        )

    def test_the_albums_of_another_project_are_not_offered(self):
        self.assertNotContains(self.response, 'Elsewhere')
        self.assertNotContains(self.response, self.elsewhere.album_id)
        self.assertNotContains(self.response, 'Project B')

    def test_only_the_destinations_can_be_clicked(self):
        for album in (self.source_results, self.other_results, self.orphan):
            self.assertContains(self.response, f'"album_transfer": "{album.album_id}"')
        for album in (self.source, self.read_only_parent):
            self.assertNotContains(self.response, f'"album_transfer": "{album.album_id}"')
        self.assertContains(self.response, '(this album)')

    def test_a_hidden_parent_is_not_revealed(self):
        self.assertNotContains(self.response, 'Hidden Parent')
