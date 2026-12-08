"""A frozen album (a snapshot made by freezing an album): no one may add or remove its series, whatever their rights."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project
from apps.albums.services import access
from apps.albums.services.access import ADMIN
from apps.core.models import Series, Study

User = get_user_model()

CAN_UPLOAD = AlbumMembership.Permissions.CAN_UPLOAD
CAN_REMOVE = AlbumMembership.Permissions.CAN_REMOVE
CAN_DOWNLOAD = AlbumMembership.Permissions.CAN_DOWNLOAD
CAN_MANAGE_MEMBERS = AlbumMembership.Permissions.CAN_MANAGE_MEMBERS
CAN_CREATE_SUBALBUM = AlbumMembership.Permissions.CAN_CREATE_SUBALBUM
ALL_PERMISSIONS = dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True)


async def _ids(queryset) -> set[int]:
    return {pk async for pk in queryset.values_list('pk', flat=True)}


class FrozenAlbumAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Frozen Project')
        cls.frozen = Album.objects.create(name='Frozen', category='snapshot', project=cls.project, frozen_at=timezone.now())
        cls.live = Album.objects.create(name='Live', category='acquisition', project=cls.project)

        cls.superuser = User.objects.create_superuser(username='admin', password='x')
        cls.project_steward = User.objects.create_user(username='project_steward', password='x')
        cls.album_steward = User.objects.create_user(username='album_steward', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.project.stewards.add(cls.project_steward)
        cls.frozen.stewards.add(cls.album_steward)
        AlbumMembership.objects.create(album=cls.frozen, user=cls.member, **ALL_PERMISSIONS)
        AlbumMembership.objects.create(album=cls.live, user=cls.member, can_upload=True)

        study = Study.objects.create(orthanc_id='study-frozen', uid='1.2.3')
        cls.frozen_series = Series.objects.create(orthanc_id='series-frozen', uid='1.2.3.1', study=study)
        cls.frozen.series.add(cls.frozen_series)

    def test_is_frozen(self):
        self.assertTrue(self.frozen.is_frozen)
        self.assertFalse(self.live.is_frozen)

    async def test_frozen_album_denies_upload_and_remove_to_everyone(self):
        for user in (self.superuser, self.project_steward, self.album_steward, self.member):
            with self.subTest(user=user.username):
                flags = await access.permission_flags(user, self.frozen)
                self.assertFalse(flags[CAN_UPLOAD])
                self.assertFalse(flags[CAN_REMOVE])
                self.assertFalse(await access.has_album_permission(user, self.frozen, CAN_UPLOAD))

    async def test_frozen_album_keeps_other_permissions(self):
        flags = await access.permission_flags(self.album_steward, self.frozen)
        self.assertTrue(flags[ADMIN])
        self.assertTrue(flags[CAN_DOWNLOAD])
        self.assertTrue(flags[CAN_CREATE_SUBALBUM])
        self.assertTrue((await access.permission_flags(self.member, self.frozen))[CAN_MANAGE_MEMBERS])
        self.assertTrue((await access.permission_flags(self.superuser, self.frozen))[ADMIN])

    async def test_live_album_unchanged(self):
        self.assertTrue(await access.has_album_permission(self.member, self.live, CAN_UPLOAD))
        self.assertTrue(await access.has_album_permission(self.superuser, self.live, CAN_REMOVE))

    async def test_albums_where_excludes_frozen_for_denied_permissions(self):
        for user in (self.superuser, self.project_steward, self.member):
            with self.subTest(user=user.username):
                self.assertNotIn(self.frozen.pk, await _ids(access.albums_where(user, CAN_UPLOAD)))
                self.assertNotIn(self.frozen.pk, await _ids(access.albums_where(user, CAN_REMOVE)))
        self.assertIn(self.live.pk, await _ids(access.albums_where(self.member, CAN_UPLOAD)))
        self.assertIn(self.frozen.pk, await _ids(access.albums_where(self.member, CAN_DOWNLOAD)))
        self.assertIn(self.frozen.pk, await _ids(access.albums_where(self.superuser, CAN_DOWNLOAD)))

    async def test_sub_album_of_frozen_album_is_live(self):
        sub = await Album.objects.acreate(name='Sub', category='acquisition', project=self.project, parent=self.frozen)

        self.assertTrue(await access.has_album_permission(self.album_steward, self.frozen, CAN_CREATE_SUBALBUM))
        self.assertTrue(await access.has_album_permission(self.project_steward, sub, CAN_UPLOAD))
        self.assertIn(self.frozen_series.pk, await _ids(await access.series_scope(self.project_steward, sub)))
        self.assertEqual(await _ids(self.frozen.series.all()), {self.frozen_series.pk})
