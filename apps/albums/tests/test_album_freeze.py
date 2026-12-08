"""Freezing an album: a new, read-only album holding the series the album shows its creator at that instant."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.freeze import freeze_album
from apps.albums.services.removal import delete_album, remove_series
from apps.core.models import Series, Study

User = get_user_model()

ALL_PERMISSIONS = dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True)


async def _ids(manager) -> set[int]:
    return {pk async for pk in manager.values_list('pk', flat=True)}


class FreezeAlbumTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Freeze')
        cls.parent = Album.objects.create(name='Parent', category='acquisition', project=cls.project)
        cls.source = Album.objects.create(name='Source', category='algorithm', description='Results', project=cls.project, parent=cls.parent)
        cls.child = Album.objects.create(name='Child', category='acquisition', project=cls.project, parent=cls.source)

        study = Study.objects.create(orthanc_id='study-freeze', uid='1.2.3')
        cls.s_parent = Series.objects.create(orthanc_id='s-parent', uid='1.2.3.1', study=study)
        cls.s_own = Series.objects.create(orthanc_id='s-own', uid='1.2.3.2', study=study)
        cls.s_child = Series.objects.create(orthanc_id='s-child', uid='1.2.3.3', study=study)
        cls.parent.series.add(cls.s_parent)
        cls.source.series.add(cls.s_own)
        cls.child.series.add(cls.s_child)

        # Steward of the source and of its parent: sees the parent's series.
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.source.stewards.add(cls.steward)
        cls.parent.stewards.add(cls.steward)
        # Steward of the source only: does not see the parent.
        cls.sub_steward = User.objects.create_user(username='sub_steward', password='x')
        cls.source.stewards.add(cls.sub_steward)
        # Holds every permission on the source, but administers nothing.
        cls.member = User.objects.create_user(username='member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.member)
        AlbumMembership.objects.create(album=cls.parent, user=cls.member, **ALL_PERMISSIONS)
        AlbumMembership.objects.create(album=cls.source, user=cls.member, **ALL_PERMISSIONS)
        cls.superuser = User.objects.create_superuser(username='admin', password='x')

    async def test_snapshot_holds_own_and_inherited_series_not_sub_albums(self):
        snapshot = await freeze_album(self.steward, self.source, name='v1', members=[])

        self.assertEqual(await _ids(snapshot.series), {self.s_own.pk, self.s_parent.pk})
        self.assertEqual(snapshot.name, 'v1')
        self.assertIsNone(snapshot.parent_id)
        self.assertEqual(snapshot.project_id, self.project.pk)
        self.assertTrue(snapshot.is_frozen)
        self.assertFalse(snapshot.public)
        self.assertEqual((snapshot.category, snapshot.description), ('snapshot', 'Results'))
        self.assertEqual(await _ids(snapshot.stewards), {self.steward.pk})
        self.assertFalse(await AlbumMembership.objects.filter(album=snapshot).aexists())

    async def test_ancestor_hidden_from_creator_lends_nothing(self):
        snapshot = await freeze_album(self.sub_steward, self.source, name='v1', members=[])

        self.assertEqual(await _ids(snapshot.series), {self.s_own.pk})

    async def test_inherited_series_need_copy_permission_on_their_album(self):
        """Freezing is a copy: a steward of the sub-album who only views the parent does not take its series out of it."""
        viewer = await User.objects.acreate(username='parent_viewer')
        await self.source.stewards.aadd(viewer)
        await AlbumMembership.objects.acreate(album=self.parent, user=viewer, can_download=True)
        copier = await User.objects.acreate(username='parent_copier')
        await self.source.stewards.aadd(copier)
        await AlbumMembership.objects.acreate(album=self.parent, user=copier, can_copy_data=True)

        self.assertEqual(await _ids((await freeze_album(viewer, self.source, name='viewer', members=[])).series), {self.s_own.pk})
        self.assertEqual(await _ids((await freeze_album(copier, self.source, name='copier', members=[])).series), {self.s_own.pk, self.s_parent.pk})

    async def test_added_members_get_no_permission(self):
        snapshot = await freeze_album(self.steward, self.source, name='v1', members=[self.member, self.steward])

        membership = await AlbumMembership.objects.aget(album=snapshot, user=self.member)
        self.assertFalse(any(getattr(membership, p) for p in AlbumMembership.GRANTABLE_PERMISSIONS))
        # The creator is its steward, not a member.
        self.assertFalse(await AlbumMembership.objects.filter(album=snapshot, user=self.steward).aexists())

    async def test_source_unchanged(self):
        await freeze_album(self.steward, self.source, name='v1', members=[self.member])

        source = await Album.objects.aget(pk=self.source.pk)
        self.assertFalse(source.is_frozen)
        self.assertEqual(await _ids(source.series), {self.s_own.pk})
        self.assertEqual(await _ids(source.stewards), {self.steward.pk, self.sub_steward.pk})
        self.assertEqual(await AlbumMembership.objects.filter(album=source).acount(), 1)

    async def test_snapshot_survives_source_changes(self):
        snapshot = await freeze_album(self.steward, self.source, name='v1', members=[])

        await remove_series(self.source, [self.s_own])
        await delete_album(self.parent)

        self.assertEqual(await _ids(snapshot.series), {self.s_own.pk, self.s_parent.pk})
        self.assertEqual(await Series.objects.filter(pk__in=[self.s_own.pk, self.s_parent.pk]).acount(), 2)

    async def test_only_admins_may_freeze(self):
        with self.assertRaises(PermissionDenied):
            await freeze_album(self.member, self.source, name='v1', members=[])
        self.assertFalse(await Album.objects.filter(name='v1').aexists())

    async def test_frozen_album_cannot_be_frozen(self):
        frozen = await Album.objects.acreate(name='Frozen', category='snapshot', project=self.project, frozen_at=timezone.now())
        with self.assertRaises(PermissionDenied):
            await freeze_album(self.superuser, frozen, name='v2', members=[])
