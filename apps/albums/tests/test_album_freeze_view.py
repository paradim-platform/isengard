"""The freeze page of an album, and frozen albums in the pages and the REST API."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.core.models import Series, Study

User = get_user_model()

ALL_PERMISSIONS = dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True)


class FreezeViewTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Freeze view')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        cls.other = Album.objects.create(name='Taken', category='acquisition', project=cls.project)
        study = Study.objects.create(orthanc_id='study-fv', uid='1.2.3')
        cls.series = Series.objects.create(orthanc_id='series-fv', uid='1.2.3.1', study=study)
        cls.album.series.add(cls.series)

        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.album.stewards.add(cls.steward)
        ProjectMembership.objects.create(project=cls.project, user=cls.steward)
        cls.member = User.objects.create_user(username='member', password='x', first_name='Mia', last_name='Member')
        ProjectMembership.objects.create(project=cls.project, user=cls.member)
        AlbumMembership.objects.create(album=cls.album, user=cls.member, **ALL_PERMISSIONS)
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.superuser = User.objects.create_superuser(username='admin', password='x')

    def freeze_url(self, album=None):
        return reverse('freeze_album', args=[(album or self.album).album_id])

    def get(self, user, url):
        self.client.force_login(user)
        with override('en'):
            return self.client.get(url)

    def post(self, user, url, data):
        self.client.force_login(user)
        with override('en'):
            return self.client.post(url, data)

    def snapshot(self, **fields) -> Album:
        snapshot = Album.objects.create(name='Snapshot', category='snapshot', project=self.project, frozen_at=timezone.now(), **fields)
        snapshot.stewards.add(self.steward)
        snapshot.series.add(self.series)
        return snapshot


class FreezePageTests(FreezeViewTestCase):
    def test_get_shows_form(self):
        response = self.get(self.steward, self.freeze_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="name"')
        self.assertContains(response, 'name="members"')
        self.assertContains(response, 'Mia Member')
        self.assertNotContains(response, 'outsider')

    def test_post_creates_snapshot_and_redirects(self):
        response = self.post(self.steward, self.freeze_url(), {'name': 'v1', 'members': [self.member.pk]})

        snapshot = Album.objects.get(name='v1')
        self.assertRedirects(response, reverse('album_studies', args=[snapshot.album_id]), fetch_redirect_response=False)
        self.assertTrue(snapshot.is_frozen)
        self.assertEqual(set(snapshot.series.all()), {self.series})
        self.assertTrue(AlbumMembership.objects.filter(album=snapshot, user=self.member).exists())

    def test_duplicate_name_is_a_form_error(self):
        response = self.post(self.steward, self.freeze_url(), {'name': 'Taken'})

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'An album with this name already exists in this project.', status_code=400)
        self.assertEqual(Album.objects.filter(project=self.project).count(), 2)

    def test_the_frozen_album_may_take_the_name_of_a_sub_album(self):
        # A frozen album is a root album: only the root albums of the project hold names it cannot take.
        Album.objects.create(name='Results', category='algorithm', project=self.project, parent=self.other)

        response = self.post(self.steward, self.freeze_url(), {'name': 'Results'})

        self.assertEqual(response.status_code, 302)
        self.assertTrue(Album.objects.filter(name='Results', parent__isnull=True, frozen_at__isnull=False).exists())

    def test_member_outside_project_is_refused(self):
        response = self.post(self.steward, self.freeze_url(), {'name': 'v1', 'members': [self.outsider.pk]})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Album.objects.filter(name='v1').exists())

    def test_member_who_is_not_admin_gets_403(self):
        self.assertEqual(self.get(self.member, self.freeze_url()).status_code, 403)

    def test_frozen_album_answers_403(self):
        snapshot = self.snapshot()

        self.assertEqual(self.get(self.superuser, self.freeze_url(snapshot)).status_code, 403)
        self.assertEqual(self.post(self.superuser, self.freeze_url(snapshot), {'name': 'v2'}).status_code, 403)


class FrozenAlbumPagesTests(FreezeViewTestCase):
    def test_album_page_shows_freeze_button_to_admins_only(self):
        self.assertContains(self.get(self.steward, reverse('album_studies', args=[self.album.album_id])), f'href="{self.freeze_url()}"')
        self.assertNotContains(self.get(self.member, reverse('album_studies', args=[self.album.album_id])), f'href="{self.freeze_url()}"')

    def test_snapshot_page_shows_badge_and_no_write_actions(self):
        snapshot = self.snapshot()

        response = self.get(self.steward, reverse('album_studies', args=[snapshot.album_id]))

        self.assertContains(response, 'Frozen on')
        self.assertNotContains(response, self.freeze_url(snapshot))
        self.assertNotContains(response, 'id="upload-dropdown-list-btn"')
        self.assertNotContains(response, 'id="remove-series-btn"')
        # Sub-albums stay possible.
        self.assertContains(response, reverse('create_sub_album', args=[snapshot.album_id]))

    def test_live_album_page_has_no_badge(self):
        response = self.get(self.steward, reverse('album_studies', args=[self.album.album_id]))

        self.assertNotContains(response, 'Frozen on')
        self.assertContains(response, 'id="upload-dropdown-list-btn"')

    def test_project_page_shows_badge(self):
        self.snapshot()

        self.assertContains(self.get(self.steward, reverse('list_project_albums', args=[self.project.id])), 'Frozen on', count=1)

    def test_settings_of_frozen_album_have_no_upload_or_remove_column(self):
        snapshot = self.snapshot()
        AlbumMembership.objects.create(album=snapshot, user=self.member)

        response = self.get(self.steward, reverse('edit_album', args=[snapshot.album_id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="can_upload"')
        self.assertNotContains(response, 'name="can_remove"')
        self.assertContains(response, 'name="can_download"')
        self.assertContains(response, 'name="can_create_subalbum"')

    def test_settings_of_frozen_album_save(self):
        snapshot = self.snapshot()
        AlbumMembership.objects.create(album=snapshot, user=self.member)
        data = {
            'name': snapshot.name,
            'description': '',
            'category': snapshot.category,
            'members': [self.steward.pk, self.member.pk],
            'stewards': [self.steward.pk],
            'can_download': [self.member.pk],
        }

        response = self.post(self.steward, reverse('edit_album', args=[snapshot.album_id]), data)

        self.assertLess(response.status_code, 400)
        membership = AlbumMembership.objects.get(album=snapshot, user=self.member)
        self.assertTrue(membership.can_download)
        self.assertFalse(membership.can_upload)

    def test_api_album_exposes_frozen_at(self):
        from apps.albums.models.user_token import UserToken

        snapshot = self.snapshot()
        _, raw = UserToken.create_token(self.steward, name='api')
        auth = {'HTTP_AUTHORIZATION': f'Bearer {raw}'}

        self.assertIsNotNone(self.client.get(f'/api/v1/albums/{snapshot.album_id}/', **auth).json()['frozen_at'])
        self.assertIsNone(self.client.get(f'/api/v1/albums/{self.album.album_id}/', **auth).json()['frozen_at'])
