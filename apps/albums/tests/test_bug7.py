"""BUG-7 (#115): smaller correctness fixes on albums, projects, tokens and series removal."""

from datetime import timedelta
from http import HTTPStatus
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.services.access import ADMIN, has_album_permission
from apps.core.models import Series, Study

User = get_user_model()


class TestCreateProjectIsAtomic(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='creator', password='x')

    def setUp(self):
        self.client.force_login(self.user)

    def _post(self, name: str):
        return self.client.post(reverse('create_project'), {'name': name, 'stewards': [self.user.id], 'ethics_number': 'ETH'})

    def test_project_is_rolled_back_when_its_source_album_cannot_be_created(self):
        with patch.object(Album.objects, 'create', side_effect=IntegrityError('boom')), self.assertRaises(IntegrityError):
            self._post('Orphan')

        self.assertFalse(Project.objects.filter(name='Orphan').exists())

    def test_source_album_name_may_exist_in_another_project(self):
        other = Project.objects.create(name='Other')
        Album.objects.create(name='New - source', category=Album.Category.ACQUISITION, project=other)

        response = self._post('New')

        self.assertRedirects(response, reverse('list_projects'))
        project = Project.objects.get(name='New')
        self.assertTrue(project.albums.filter(name='New - source').exists())


class TestAlbumNameIsUniquePerProject(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Mine')
        cls.project.stewards.add(cls.steward)
        cls.hidden_project = Project.objects.create(name='Hidden')
        Album.objects.create(name='Shared name', category=Album.Category.ACQUISITION, project=cls.hidden_project)

    def setUp(self):
        self.client.force_login(self.steward)

    def _create(self, name: str):
        return self.client.post(reverse('create_album'), {'name': name, 'category': Album.Category.HUMAN, 'project': self.project.id})

    def test_name_used_in_another_project_is_accepted(self):
        response = self._create('Shared name')

        self.assertRedirects(response, reverse('list_project_albums', kwargs={'project_id': self.project.id}))
        self.assertTrue(self.project.albums.filter(name='Shared name').exists())

    def test_name_used_in_the_same_project_is_refused(self):
        Album.objects.create(name='Taken', category=Album.Category.ACQUISITION, project=self.project)

        response = self._create('Taken')

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertIn('name', response.context['form'].errors)
        self.assertEqual(self.project.albums.filter(name='Taken').count(), 1)

    def test_renaming_to_a_name_of_the_same_project_is_refused(self):
        Album.objects.create(name='Taken', category=Album.Category.ACQUISITION, project=self.project)
        album = Album.objects.create(name='Mine', category=Album.Category.HUMAN, project=self.project)

        response = self.client.post(reverse('edit_album', args=[album.album_id]), {'name': 'Taken', 'category': Album.Category.HUMAN})

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        album.refresh_from_db()
        self.assertEqual(album.name, 'Mine')

    def test_saving_an_album_without_renaming_it_is_accepted(self):
        album = Album.objects.create(name='Mine', category=Album.Category.HUMAN, project=self.project)

        response = self.client.post(reverse('edit_album', args=[album.album_id]), {'name': 'Mine', 'description': 'New', 'category': Album.Category.HUMAN})

        self.assertEqual(response.status_code, HTTPStatus.FOUND)

    def test_database_refuses_two_albums_with_the_same_name_in_a_project(self):
        Album.objects.create(name='Taken', category=Album.Category.ACQUISITION, project=self.project)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Album.objects.create(name='Taken', category=Album.Category.HUMAN, project=self.project)


class TestCreateTokenErrors(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        project = Project.objects.create(name='Tokens')
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=project)
        cls.album.stewards.add(cls.steward)

    def setUp(self):
        self.client.force_login(self.steward)

    def _create(self, **overrides):
        data = {'description': 'Token', 'can_read': 'on', 'expiration_date': (timezone.localdate() + timedelta(days=30)).isoformat()}
        data.update(overrides)
        return self.client.post(reverse('create_token', kwargs={'album_id': self.album.album_id}), data)

    def test_missing_description_is_reported_as_such(self):
        response = self._create(description='')

        self.assertContains(response, 'Description: This field is required.', status_code=HTTPStatus.BAD_REQUEST)
        self.assertNotContains(response, 'permission', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(Token.objects.exists())

    def test_invalid_date_is_reported_as_such(self):
        response = self._create(expiration_date='not-a-date')

        self.assertContains(response, 'Enter a valid date', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(Token.objects.exists())

    def test_past_date_is_refused(self):
        response = self._create(expiration_date=(timezone.localdate() - timedelta(days=1)).isoformat())

        self.assertContains(response, 'must be in the future', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(Token.objects.exists())

    def test_missing_permission_is_reported_with_a_400(self):
        response = self._create(can_read='')

        self.assertContains(response, 'You must select at least one permission.', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(Token.objects.exists())


class TestRemoveSeriesFromAlbum(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        project = Project.objects.create(name='Remove')
        project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=project)
        cls.other_album = Album.objects.create(name='Other', category=Album.Category.ACQUISITION, project=project)
        study = Study.objects.create(orthanc_id='study-1', uid='1.2.3')
        cls.series = Series.objects.create(orthanc_id='series-a', uid='1.2.3.1', modality='CT', study=study)
        cls.foreign_series = Series.objects.create(orthanc_id='series-b', uid='1.2.3.2', modality='CT', study=study)
        cls.album.series.add(cls.series)
        cls.other_album.series.add(cls.foreign_series)

    def _remove(self, album: Album, *uids: str):
        query = urlencode({'selected_series': ','.join(uids)})
        return self.client.delete(f'{reverse("remove_series_from_album", kwargs={"album_id": album.album_id})}?{query}')

    def test_album_hidden_from_the_user_is_not_found(self):
        self.client.force_login(self.outsider)

        response = self._remove(self.album, self.series.uid)

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertTrue(self.album.series.filter(pk=self.series.pk).exists())

    def test_series_of_the_album_is_removed(self):
        self.client.force_login(self.steward)

        response = self._remove(self.album, self.series.uid)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertFalse(self.album.series.filter(pk=self.series.pk).exists())

    def test_series_of_another_album_is_refused(self):
        self.client.force_login(self.steward)

        response = self._remove(self.album, self.series.uid, self.foreign_series.uid)

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertTrue(self.album.series.filter(pk=self.series.pk).exists())
        self.assertTrue(self.other_album.series.filter(pk=self.foreign_series.pk).exists())


class TestAlbumPermissionsForAnonymousUsers(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Public', public=True)
        cls.album = Album.objects.create(name='Public album', public=True, category=Album.Category.ACQUISITION, project=project)
        member = User.objects.create_user(username='member', password='x')
        ProjectMembership.objects.create(project=project, user=member)
        AlbumMembership.objects.create(album=cls.album, user=member, can_download=True)

    async def test_anonymous_user_is_not_admin(self):
        self.assertFalse(await has_album_permission(AnonymousUser(), self.album, ADMIN))

    async def test_anonymous_user_has_no_permission(self):
        self.assertFalse(await has_album_permission(AnonymousUser(), self.album, AlbumMembership.Permissions.CAN_DOWNLOAD))
