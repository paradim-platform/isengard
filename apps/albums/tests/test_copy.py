"""SEC-4 (#84): a copy only takes series of the source album, into another album of its project the user can see and upload to."""

from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project
from apps.core.models import Series, Study

User = get_user_model()


class TestCopySeriesToAlbum(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Copy Project')
        cls.source = Album.objects.create(name='Source', category='acquisition', project=project)
        cls.destination = Album.objects.create(name='Destination', category='acquisition', project=project)
        cls.read_only_destination = Album.objects.create(name='Read-only Destination', category='acquisition', project=project)
        cls.hidden_album = Album.objects.create(name='Hidden Album', category='acquisition', project=project)
        cls.other_project_album = Album.objects.create(name='Other Project Album', category='acquisition', project=Project.objects.create(name='Other Project'))

        study = Study.objects.create(orthanc_id='study-1', uid='1.2.3')
        cls.series_a = Series.objects.create(orthanc_id='series-a', uid='1.2.3.1', modality='CT', study=study)
        cls.series_b = Series.objects.create(orthanc_id='series-b', uid='1.2.3.2', modality='CT', study=study)
        cls.foreign_series = Series.objects.create(orthanc_id='series-foreign', uid='1.2.3.9', modality='MR', study=study)
        cls.source.series.add(cls.series_a, cls.series_b)
        cls.hidden_album.series.add(cls.foreign_series)

        cls.copier = User.objects.create_user(username='copier', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.copier, can_copy_data=True)
        AlbumMembership.objects.create(album=cls.destination, user=cls.copier, can_upload=True)
        AlbumMembership.objects.create(album=cls.read_only_destination, user=cls.copier, can_download=True)
        AlbumMembership.objects.create(album=cls.other_project_album, user=cls.copier, can_upload=True)

        cls.downloader = User.objects.create_user(username='downloader', password='x')
        AlbumMembership.objects.create(album=cls.source, user=cls.downloader, can_download=True)

        cls.outsider = User.objects.create_user(username='outsider', password='x')

        # Holds no membership of its own: both rights come from its group.
        cls.group_member = User.objects.create_user(username='group_member', password='x')
        copiers = Group.objects.create(name='copiers')
        cls.group_member.groups.add(copiers)
        AlbumMembership.objects.create(album=cls.source, group=copiers, can_copy_data=True)
        AlbumMembership.objects.create(album=cls.destination, group=copiers, can_upload=True)

    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False)
        self.url = reverse('copy_data_to_album', kwargs={'album_id': self.source.album_id})

    def _copy(self, *series, to=None):
        # HTMX posts the selection (an array of SeriesInstanceUIDs) as repeated values.
        destination = to or self.destination
        return self.client.post(self.url, {'album_transfer': destination.album_id, 'selected_series': [s.uid for s in series]})

    def _series_uids(self, album) -> set[str]:
        return set(album.series.values_list('uid', flat=True))

    # Access to the source album is checked first.

    def test_anonymous_is_redirected_to_login(self):
        response = self._copy(self.series_a)

        self.assertRedirects(response, f'{reverse("account_login")}?{urlencode({"next": self.url})}', fetch_redirect_response=False)
        self.assertEqual(self._series_uids(self.destination), set())

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)

        response = self._copy(self.series_a)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._series_uids(self.destination), set())

    def test_member_without_can_copy_data_gets_403(self):
        self.client.force_login(self.downloader)

        response = self._copy(self.series_a)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._series_uids(self.destination), set())

    # Series of the source album are linked to the destination.

    def test_copies_the_selected_series_to_the_destination(self):
        self.client.force_login(self.copier)

        response = self._copy(self.series_a, self.series_b)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._series_uids(self.destination), {'1.2.3.1', '1.2.3.2'})

    def test_permissions_granted_through_a_group_are_honoured(self):
        self.client.force_login(self.group_member)

        response = self._copy(self.series_a)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._series_uids(self.destination), {'1.2.3.1'})

    # Anything that is not a series of the source album rejects the whole request before anything is linked.

    def test_series_of_another_album_is_rejected(self):
        self.client.force_login(self.copier)

        response = self._copy(self.foreign_series)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._series_uids(self.destination), set())

    def test_mixing_album_and_foreign_series_is_rejected_as_a_whole(self):
        self.client.force_login(self.copier)

        response = self._copy(self.series_a, self.foreign_series)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._series_uids(self.destination), set())

    def test_empty_selection_is_rejected(self):
        self.client.force_login(self.copier)

        response = self._copy()

        self.assertEqual(response.status_code, 400)

    # The destination must be an album the user can see and upload to.

    def test_destination_hidden_from_the_user_is_rejected(self):
        self.client.force_login(self.copier)

        response = self._copy(self.series_a, to=self.hidden_album)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._series_uids(self.hidden_album), {'1.2.3.9'})

    def test_destination_without_can_upload_is_rejected(self):
        self.client.force_login(self.copier)

        response = self._copy(self.series_a, to=self.read_only_destination)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._series_uids(self.read_only_destination), set())

    def test_destination_of_another_project_is_rejected(self):
        self.client.force_login(self.copier)

        response = self._copy(self.series_a, to=self.other_project_album)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._series_uids(self.other_project_album), set())

    def test_the_source_album_is_not_a_destination(self):
        AlbumMembership.objects.filter(album=self.source, user=self.copier).update(can_upload=True)
        self.client.force_login(self.copier)

        self.assertEqual(self._copy(self.series_a, to=self.source).status_code, 400)

    def test_get_is_not_allowed(self):
        self.client.force_login(self.copier)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 405)
