"""ARCH-1 (#106): the access module, the single source of the album and project permissions."""

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import TestCase

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services import access
from apps.albums.services.access import ADMIN, PERMISSIONS
from apps.core.models import Series, Study

User = get_user_model()

CAN_UPLOAD = AlbumMembership.Permissions.CAN_UPLOAD
CAN_DOWNLOAD = AlbumMembership.Permissions.CAN_DOWNLOAD


class AccessTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Access Project')
        cls.other_project = Project.objects.create(name='Other Project')
        cls.parent = Album.objects.create(name='Parent', category='acquisition', project=cls.project)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project, parent=cls.parent)
        cls.other_album = Album.objects.create(name='Other', category='acquisition', project=cls.other_project)

        cls.superuser = User.objects.create_superuser(username='admin', password='x')
        cls.project_steward = User.objects.create_user(username='project_steward', password='x')
        cls.album_steward = User.objects.create_user(username='album_steward', password='x')
        cls.parent_steward = User.objects.create_user(username='parent_steward', password='x')
        cls.uploader = User.objects.create_user(username='uploader', password='x')
        cls.group_uploader = User.objects.create_user(username='group_uploader', password='x')
        cls.viewer = User.objects.create_user(username='viewer', password='x')
        cls.project_member = User.objects.create_user(username='project_member', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')

        cls.project.stewards.add(cls.project_steward)
        cls.album.stewards.add(cls.album_steward)
        cls.parent.stewards.add(cls.parent_steward)
        AlbumMembership.objects.create(album=cls.album, user=cls.uploader, can_upload=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.viewer)
        # An upload right on another album must not leak onto this one.
        AlbumMembership.objects.create(album=cls.other_album, user=cls.viewer, can_upload=True)
        uploaders = Group.objects.create(name='uploaders')
        cls.group_uploader.groups.add(uploaders)
        AlbumMembership.objects.create(album=cls.album, group=uploaders, can_upload=True)
        ProjectMembership.objects.create(project=cls.project, user=cls.project_member)

        study = Study.objects.create(orthanc_id='study-1', uid='1.2.3')
        foreign_study = Study.objects.create(orthanc_id='study-foreign', uid='1.2.9')
        cls.series_a = Series.objects.create(orthanc_id='series-a', uid='1.2.3.1', study=study)
        cls.series_b = Series.objects.create(orthanc_id='series-b', uid='1.2.3.2', study=study)
        cls.foreign_series = Series.objects.create(orthanc_id='series-foreign', uid='1.2.9.1', study=foreign_study)
        cls.album.series.add(cls.series_a, cls.series_b)
        cls.other_album.series.add(cls.foreign_series)
        cls.study, cls.foreign_study = study, foreign_study


class TestPermissions(AccessTestCase):
    def _expected_flags(self, user) -> dict[str, bool]:
        if user in (self.superuser, self.project_steward, self.album_steward):
            return dict.fromkeys(PERMISSIONS, True)
        flags = dict.fromkeys(PERMISSIONS, False)
        if user in (self.uploader, self.group_uploader):
            flags[CAN_UPLOAD] = True
        return flags

    async def test_permission_flags(self):
        for user in (
            self.superuser,
            self.project_steward,
            self.album_steward,
            self.parent_steward,
            self.uploader,
            self.group_uploader,
            self.viewer,
            self.project_member,
            self.outsider,
            AnonymousUser(),
        ):
            with self.subTest(user=str(user)):
                self.assertEqual(await access.permission_flags(user, self.album), self._expected_flags(user))

    async def test_has_album_permission_agrees_with_permission_flags(self):
        for user in (self.album_steward, self.uploader, self.viewer):
            flags = await access.permission_flags(user, self.album)
            for permission in PERMISSIONS:
                with self.subTest(user=str(user), permission=permission):
                    self.assertEqual(await access.has_album_permission(user, self.album, permission), flags[permission])

    async def test_albums_where_is_the_queryset_counterpart_of_permission_flags(self):
        for user in (
            self.superuser,
            self.project_steward,
            self.album_steward,
            self.parent_steward,
            self.uploader,
            self.group_uploader,
            self.viewer,
            self.outsider,
            AnonymousUser(),
        ):
            flags = await access.permission_flags(user, self.album)
            for permission in PERMISSIONS:
                with self.subTest(user=str(user), permission=permission):
                    self.assertEqual(await access.albums_where(user, permission).filter(pk=self.album.pk).aexists(), flags[permission])

    async def test_albums_where_lists_each_album_once(self):
        # Granted both directly and through a group.
        await (await Group.objects.aget(name='uploaders')).user_set.aadd(self.uploader)

        names = [a.name async for a in access.albums_where(self.uploader, CAN_UPLOAD)]

        self.assertEqual(names, ['Album'])

    async def test_parent_album_steward_has_no_right_on_the_sub_album(self):
        self.assertFalse(await access.can_view_album(self.parent_steward, self.album))
        self.assertEqual(await access.permission_flags(self.parent_steward, self.album), dict.fromkeys(PERMISSIONS, False))

    def test_permission_flags_take_a_single_query(self):
        with self.assertNumQueries(1):
            async_to_sync(access.permission_flags)(self.group_uploader, self.album)

    def test_unknown_permission_is_refused(self):
        with self.assertRaises(ValueError):
            access.albums_where(self.uploader, 'can_delete')

    async def test_is_project_admin(self):
        for user, expected in ((self.superuser, True), (self.project_steward, True), (self.album_steward, False), (self.project_member, False), (AnonymousUser(), False)):
            with self.subTest(user=str(user)):
                self.assertEqual(await access.is_project_admin(user, self.project), expected)

    def test_any_signed_in_user_can_create_a_project(self):
        self.assertTrue(access.can_create_project(self.outsider))
        self.assertFalse(access.can_create_project(AnonymousUser()))


class TestLookups(AccessTestCase):
    async def test_get_album_for_returns_the_album_with_its_project(self):
        album = await access.get_album_for(self.uploader, self.album.album_id, CAN_UPLOAD)

        self.assertEqual(album, self.album)
        self.assertEqual(album.project.name, 'Access Project')  # select_related: no query in an async context

    async def test_get_album_for_hides_albums_the_user_cannot_see(self):
        for album_id in (self.album.album_id, 'unknown', None):
            with self.subTest(album_id=album_id), self.assertRaises(Http404):
                await access.get_album_for(self.outsider, album_id)

    async def test_get_album_for_refuses_a_missing_permission(self):
        with self.assertRaises(PermissionDenied):
            await access.get_album_for(self.viewer, self.album.album_id, CAN_DOWNLOAD)
        with self.assertRaises(PermissionDenied):
            await access.get_album_for(self.uploader, self.album.album_id, ADMIN)

    async def test_get_project_for(self):
        self.assertEqual(await access.get_project_for(self.project_member, self.project.id), self.project)
        self.assertEqual(await access.get_project_for(self.project_steward, self.project.id, admin=True), self.project)
        with self.assertRaises(PermissionDenied):
            await access.get_project_for(self.project_member, self.project.id, admin=True)
        with self.assertRaises(Http404):
            await access.get_project_for(self.outsider, self.project.id)

    async def test_scoped_series_by_uid_and_by_orthanc_id(self):
        by_uid = await access.scoped_series(self.uploader, self.album, uids={self.series_a.uid, self.series_b.uid})
        by_orthanc_id = await access.scoped_series(self.uploader, self.album, orthanc_ids=[self.series_a.orthanc_id])

        self.assertCountEqual(by_uid, [self.series_a, self.series_b])
        self.assertEqual(by_orthanc_id, [self.series_a])

    async def test_scoped_series_rejects_any_series_outside_the_album(self):
        for uids in ({self.foreign_series.uid}, {self.series_a.uid, self.foreign_series.uid}, {self.series_a.uid, 'unknown'}):
            with self.subTest(uids=uids), self.assertRaises(Http404):
                await access.scoped_series(self.uploader, self.album, uids=uids)
        with self.assertRaises(Http404):
            await access.scoped_series(self.uploader, self.album, orthanc_ids={self.foreign_series.orthanc_id})

    async def test_scoped_series_takes_exactly_one_kind_of_id(self):
        with self.assertRaises(TypeError):
            await access.scoped_series(self.uploader, self.album)
        with self.assertRaises(TypeError):
            await access.scoped_series(self.uploader, self.album, uids=[], orthanc_ids=[])

    async def test_scoped_study(self):
        self.assertEqual(await access.scoped_study(self.uploader, self.album, self.study.orthanc_id), self.study)
        for orthanc_id in (self.foreign_study.orthanc_id, 'unknown'):
            with self.subTest(orthanc_id=orthanc_id), self.assertRaises(Http404):
                await access.scoped_study(self.uploader, self.album, orthanc_id)
