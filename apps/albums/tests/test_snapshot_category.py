"""The Snapshot category: given to a frozen album by the freeze workflow, and never chosen otherwise."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from apps.albums.models import Album, Project, ProjectMembership
from apps.albums.models.user_token import UserToken
from apps.albums.services.freeze import freeze_album

User = get_user_model()

SNAPSHOT = Album.Category.SNAPSHOT


class SnapshotCategoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Snapshot category')
        cls.album = Album.objects.create(name='Album', category=Album.Category.ALGO, project=cls.project)
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project.stewards.add(cls.steward)
        ProjectMembership.objects.create(project=cls.project, user=cls.steward)
        cls.album.stewards.add(cls.steward)
        cls.frozen = Album.objects.create(name='Frozen', category=SNAPSHOT, project=cls.project, frozen_at=timezone.now())
        cls.frozen.stewards.add(cls.steward)

    def setUp(self):
        self.client.force_login(self.steward)

    def test_snapshot_is_the_same_word_in_every_language(self):
        for language in ('en', 'fr', 'de'):
            with self.subTest(language=language), translation.override(language):
                self.assertEqual(str(Album.Category.SNAPSHOT.label), 'Snapshot')

    async def test_freezing_gives_the_snapshot_category(self):
        snapshot = await freeze_album(self.steward, self.album, name='v1', members=[])

        self.assertEqual(snapshot.category, SNAPSHOT)

    def test_model_refuses_snapshot_on_a_live_album_and_another_category_on_a_frozen_one(self):
        with self.assertRaises(ValidationError):
            Album(name='Live', category=SNAPSHOT, project=self.project).full_clean()
        with self.assertRaises(ValidationError):
            Album(name='Frozen 2', category=Album.Category.HUMAN, project=self.project, frozen_at=timezone.now()).full_clean()

    def test_create_album_does_not_offer_snapshot(self):
        url = f'{reverse("create_album")}?project={self.project.id}'
        self.assertNotContains(self.client.get(url), 'value="snapshot"')

        response = self.client.post(reverse('create_album'), {'project': self.project.id, 'name': 'New', 'category': SNAPSHOT, 'stewards': [self.steward.pk]})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Album.objects.filter(name='New').exists())

    def test_create_sub_album_does_not_offer_snapshot(self):
        url = reverse('create_sub_album', args=[self.frozen.album_id])
        self.assertNotContains(self.client.get(url), 'value="snapshot"')

        response = self.client.post(url, {'name': 'Sub', 'category': SNAPSHOT, 'stewards': [self.steward.pk]})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Album.objects.filter(name='Sub').exists())

    def test_settings_of_a_live_album_do_not_offer_snapshot(self):
        response = self.client.get(reverse('edit_album', args=[self.album.album_id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'value="snapshot"')

    def test_settings_of_a_frozen_album_keep_snapshot(self):
        response = self.client.get(reverse('edit_album', args=[self.frozen.album_id]))
        self.assertContains(response, 'value="snapshot"')

        self.client.post(
            reverse('edit_album', args=[self.frozen.album_id]),
            {'name': 'Renamed', 'description': '', 'category': Album.Category.ACQUISITION, 'members': [self.steward.pk], 'stewards': [self.steward.pk]},
        )

        self.frozen.refresh_from_db()
        self.assertEqual((self.frozen.name, self.frozen.category), ('Renamed', SNAPSHOT))

    def test_rest_api_refuses_a_snapshot_sub_album(self):
        _, raw = UserToken.create_token(self.steward, name='api')

        response = self.client.post(
            f'/api/v1/albums/{self.album.album_id}/sub-albums/',
            {'name': 'Api sub', 'description': '', 'category': SNAPSHOT},
            content_type='application/json',
            HTTP_AUTHORIZATION=f'Bearer {raw}',
        )

        self.assertEqual(response.status_code, 422)
        self.assertFalse(Album.objects.filter(name='Api sub').exists())

    def test_project_page_can_filter_snapshots(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.id]), {'category': SNAPSHOT})

        self.assertContains(response, '<option value="snapshot" selected>')
