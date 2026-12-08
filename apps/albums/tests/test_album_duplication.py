"""Duplicating an album (apps.albums.services.album_duplication): its three modes, what a copy keeps and never takes, and who may."""

from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.utils import timezone
from django.utils.translation import override

from apps.albums.models import Album, AlbumMembership, Keyword, Project, ProjectMembership, Token
from apps.albums.services import album_duplication
from apps.albums.services.access import series_scope
from apps.albums.services.album_duplication import DuplicationRefused, Mode, default_copy_name, duplicate_album
from apps.core.models import Series, Study

User = get_user_model()


class DuplicationTestCase(TestCase):
    """A project whose tree is CT > SEG > Review > Sub, with a sibling Manual of SEG, each album holding its own series."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Duplication')
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project.stewards.add(cls.steward)
        ProjectMembership.objects.create(project=cls.project, user=cls.steward)

        cls.ct = Album.objects.create(
            name='CT',
            category='acquisition',
            project=cls.project,
            public=True,
            description='The **acquisitions**.',
            license='CC-BY-4.0',
            reference='10.1234/abcd',
            contact_email='team@example.org',
        )
        cls.seg = Album.objects.create(name='SEG', category='algorithm', project=cls.project, parent=cls.ct, public=True, description='Segmentations.')
        cls.review = Album.objects.create(name='Review', category='human', project=cls.project, parent=cls.seg, description='Reviewed.')
        cls.sub = Album.objects.create(name='Sub', category='human', project=cls.project, parent=cls.review)
        cls.manual = Album.objects.create(name='Manual', category='human', project=cls.project, parent=cls.ct)
        cls.ct.keywords.add(Keyword.objects.create(name='brain'))
        cls.review.keywords.add(Keyword.objects.create(name='glioma'))

        study = Study.objects.create(orthanc_id='study-dup', uid='1.2.3')
        cls.ct_series = [Series.objects.create(orthanc_id=f'series-ct-{i}', uid=f'1.2.3.{i}', modality='CT', study=study) for i in (1, 2)]
        cls.seg_series = Series.objects.create(orthanc_id='series-seg', uid='1.2.3.3', modality='SEG', study=study)
        cls.review_series = Series.objects.create(orthanc_id='series-sr', uid='1.2.3.4', modality='SR', study=study)
        cls.other_series = Series.objects.create(orthanc_id='series-other', uid='1.2.3.5', modality='SEG', study=study)
        cls.ct.series.add(*cls.ct_series)
        cls.seg.series.add(cls.seg_series)
        cls.review.series.add(cls.review_series)
        cls.sub.series.add(cls.other_series)
        cls.manual.series.add(cls.other_series)

        # Rights on the originals, which no copy takes.
        cls.album_steward = User.objects.create_user(username='album-steward', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.album_steward)
        for album in (cls.ct, cls.seg, cls.review):
            album.stewards.add(cls.album_steward)
        cls.member = User.objects.create_user(username='member', password='x')
        ProjectMembership.objects.create(project=cls.project, user=cls.member)
        for album in (cls.ct, cls.seg, cls.review):
            AlbumMembership.objects.create(album=album, user=cls.member, **dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True))
        Token.objects.create(hash_token='dup', description='dup', album=cls.review, created_by=cls.steward)
        cls.superuser = User.objects.create_superuser(username='admin', password='x')

    async def album(self, album: Album) -> Album:
        """``album`` as ``access.get_album_for`` gives it: with its project."""
        return await Album.objects.select_related('project').aget(pk=album.pk)

    async def series_of(self, album: Album) -> set[Series]:
        return {s async for s in album.series.all()}


class DuplicateModesTests(DuplicationTestCase):
    async def test_root_album_is_copied_with_its_series_and_details(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.ct), name='CT v2')

        copy = await Album.objects.select_related('project').aget(pk=duplicate.album.pk)
        self.assertEqual(duplicate.parents, [])
        self.assertEqual(await self.series_of(copy), set(self.ct_series))
        self.assertEqual(copy.project_id, self.project.pk)
        self.assertIsNone(copy.parent_id)
        self.assertEqual(
            (copy.name, copy.description, copy.license, copy.reference, copy.contact_email, copy.category),
            ('CT v2', 'The **acquisitions**.', 'CC-BY-4.0', '10.1234/abcd', 'team@example.org', 'acquisition'),
        )
        self.assertEqual([k.name async for k in copy.keywords.all()], ['brain'])
        self.assertIsNotNone(copy.last_ingestion_at)
        self.assertEqual(duplicate.series_count, 2)

    async def test_rights_are_not_copied(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE)

        for copy in duplicate.created:
            with self.subTest(copy=copy.name):
                await copy.arefresh_from_db()
                self.assertFalse(copy.public)
                self.assertFalse(copy.is_frozen)
                self.assertEqual([u async for u in copy.stewards.all()], [self.steward])
                self.assertFalse(await AlbumMembership.objects.filter(album=copy).aexists())
                self.assertFalse(await Token.objects.filter(album=copy).aexists())

    async def test_sub_album_alone_keeps_only_its_own_series(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.review), name='Review alone', mode=Mode.ALBUM)

        self.assertIsNone(duplicate.album.parent_id)
        self.assertEqual(await self.series_of(duplicate.album), {self.review_series})
        self.assertEqual([k.name async for k in duplicate.album.keywords.all()], ['glioma'])

    async def test_merged_holds_the_series_of_the_whole_lineage_in_one_root_album(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.review), name='Review merged', mode=Mode.MERGED)

        self.assertIsNone(duplicate.album.parent_id)
        self.assertEqual(duplicate.parents, [])
        self.assertEqual(await self.series_of(duplicate.album), {*self.ct_series, self.seg_series, self.review_series})
        self.assertEqual(duplicate.album.category, 'human')

    async def test_lineage_copies_the_parents_as_the_same_tree(self):
        albums_before = await Album.objects.acount()

        duplicate = await duplicate_album(self.steward, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE)

        ct_copy, seg_copy = duplicate.parents
        self.assertEqual([album.name for album in duplicate.created], ['CT (copy)', 'SEG (copy)', 'Review v2'])
        self.assertIsNone(ct_copy.parent_id)
        self.assertEqual(seg_copy.parent_id, ct_copy.pk)
        self.assertEqual(duplicate.album.parent_id, seg_copy.pk)
        self.assertEqual(duplicate.album.lineage_ids, [duplicate.album.pk, seg_copy.pk, ct_copy.pk])
        self.assertEqual(await self.series_of(ct_copy), set(self.ct_series))
        self.assertEqual(await self.series_of(seg_copy), {self.seg_series})
        self.assertEqual(await self.series_of(duplicate.album), {self.review_series})
        self.assertEqual(seg_copy.category, 'algorithm')
        self.assertEqual(seg_copy.description, 'Segmentations.')
        # The new sub-album shows what the original showed; neither the sibling Manual nor the sub-album Sub is copied.
        scope = await series_scope(self.steward, duplicate.album)
        self.assertEqual({s async for s in scope}, {*self.ct_series, self.seg_series, self.review_series})
        self.assertEqual(await Album.objects.acount(), albums_before + 3)
        self.assertEqual(duplicate.series_count, 4)

    async def test_lineage_takes_the_given_names_of_the_parents_copies(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE, parent_names={self.ct.album_id: 'CT v2 '})

        self.assertEqual([album.name for album in duplicate.created], ['CT v2', 'SEG (copy)', 'Review v2'])

    async def test_originals_are_unchanged(self):
        await duplicate_album(self.steward, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE)

        self.assertEqual(await self.series_of(self.ct), set(self.ct_series))
        self.assertEqual(await self.series_of(self.review), {self.review_series})
        self.assertEqual(await AlbumMembership.objects.filter(album__in=[self.ct, self.seg, self.review]).acount(), 3)
        self.assertTrue(await Album.objects.filter(pk=self.ct.pk, public=True).aexists())

    async def test_category_of_the_copy_can_be_changed(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE, category='algorithm')

        self.assertEqual([album.category for album in duplicate.created], ['acquisition', 'algorithm', 'algorithm'])

    async def test_orthanc_is_never_called(self):
        # Every call to Orthanc gets the client of the worker first.
        with patch('apps.core.services.orthanc._get_client', side_effect=AssertionError('Orthanc called')) as client:
            await duplicate_album(self.steward, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE)

        client.assert_not_called()


class DuplicateRefusalsTests(DuplicationTestCase):
    async def assert_refused(self, *, conflict: bool = False, **kwargs):
        albums_before = await Album.objects.acount()
        with self.assertRaises(DuplicationRefused) as refused:
            await duplicate_album(self.steward, **kwargs)
        self.assertEqual(refused.exception.conflict, conflict)
        self.assertEqual(await Album.objects.acount(), albums_before)
        return refused.exception

    async def test_root_album_has_no_parent_to_copy(self):
        for mode in (Mode.MERGED, Mode.LINEAGE):
            with self.subTest(mode=mode):
                await self.assert_refused(source=await self.album(self.ct), name='CT v2', mode=mode)

    async def test_name_of_a_root_album_is_a_conflict(self):
        await self.assert_refused(source=await self.album(self.ct), name='CT', conflict=True)

    async def test_root_parent_copy_name_taken_is_a_conflict(self):
        await self.assert_refused(source=await self.album(self.review), name='Review v2', mode=Mode.LINEAGE, parent_names={self.ct.album_id: 'CT'}, conflict=True)

    async def test_names_are_unique_among_siblings_only(self):
        # The root copy may be named like a sub-album; the copies below it, sub-albums of new albums, like any album.
        root_copy = await duplicate_album(self.steward, await self.album(self.ct), name='Manual')
        lineage = await duplicate_album(self.steward, await self.album(self.review), name='Review', mode=Mode.LINEAGE, parent_names={self.seg.album_id: 'SEG'})

        self.assertIsNone(root_copy.album.parent_id)
        self.assertEqual([parent.name for parent in lineage.parents], ['CT (copy)', 'SEG'])
        self.assertEqual(lineage.album.name, 'Review')

    async def test_two_copies_with_the_same_name_are_refused(self):
        await self.assert_refused(source=await self.album(self.review), name='Same', mode=Mode.LINEAGE, parent_names={self.seg.album_id: 'Same'})

    async def test_empty_name_is_refused(self):
        await self.assert_refused(source=await self.album(self.ct), name='  ')

    async def test_unknown_parent_album_is_refused(self):
        refused = await self.assert_refused(source=await self.album(self.review), name='Review v2', mode=Mode.LINEAGE, parent_names={self.manual.album_id: 'X'})

        self.assertIn(self.manual.album_id, refused.message)

    async def test_unknown_mode_is_refused(self):
        await self.assert_refused(source=await self.album(self.review), name='Review v2', mode='everything')

    async def test_parent_names_only_go_with_the_lineage_mode(self):
        refused = await self.assert_refused(source=await self.album(self.review), name='Review v2', mode=Mode.MERGED, parent_names={self.ct.album_id: 'CT v2'})

        self.assertIn('lineage', refused.message)

    async def test_snapshot_category_is_refused(self):
        await self.assert_refused(source=await self.album(self.ct), name='CT v2', category='snapshot')

    async def test_name_taken_meanwhile_is_a_conflict(self):
        # The names are checked before the transaction: a root album created in between trips the unique root name constraint.
        with patch.object(album_duplication, 'taken_names', new=AsyncMock(return_value=set())):
            await self.assert_refused(source=await self.album(self.ct), name='CT', conflict=True)


class DuplicatePermissionTests(DuplicationTestCase):
    async def test_album_steward_who_is_not_project_steward_is_refused(self):
        with self.assertRaises(PermissionDenied):
            await duplicate_album(self.album_steward, await self.album(self.ct), name='CT v2')

    async def test_member_is_refused(self):
        with self.assertRaises(PermissionDenied):
            await duplicate_album(self.member, await self.album(self.ct), name='CT v2')

    async def test_superuser_outside_the_project_duplicates_without_becoming_steward(self):
        duplicate = await duplicate_album(self.superuser, await self.album(self.review), name='Review v2', mode=Mode.LINEAGE)

        for copy in duplicate.created:
            self.assertFalse(await copy.stewards.aexists())


class DuplicateFrozenTests(DuplicationTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.snapshot = Album.objects.create(name='Snapshot', category='snapshot', project=cls.project, frozen_at=timezone.now())
        cls.snapshot.series.add(*cls.ct_series)
        cls.on_snapshot = Album.objects.create(name='On snapshot', category='algorithm', project=cls.project, parent=cls.snapshot)
        cls.on_snapshot.series.add(cls.seg_series)

    async def test_frozen_album_needs_a_category_and_its_copy_is_live(self):
        await self.assert_refused_without_category()

        duplicate = await duplicate_album(self.steward, await self.album(self.snapshot), name='Thawed', category='acquisition')

        self.assertFalse(duplicate.album.is_frozen)
        self.assertEqual(duplicate.album.category, 'acquisition')
        self.assertEqual(await self.series_of(duplicate.album), set(self.ct_series))

    async def assert_refused_without_category(self):
        with self.assertRaises(DuplicationRefused):
            await duplicate_album(self.steward, await self.album(self.snapshot), name='Thawed')

    async def test_frozen_parent_is_copied_as_a_live_album_of_the_chosen_category(self):
        duplicate = await duplicate_album(self.steward, await self.album(self.on_snapshot), name='On copy', mode=Mode.LINEAGE)

        (snapshot_copy,) = duplicate.parents
        self.assertFalse(snapshot_copy.is_frozen)
        self.assertEqual(snapshot_copy.category, 'algorithm')
        self.assertEqual(await self.series_of(snapshot_copy), set(self.ct_series))


class DefaultCopyNameTests(TestCase):
    def test_first_free_name(self):
        with override('en'):
            self.assertEqual(default_copy_name('CT', set()), 'CT (copy)')
            self.assertEqual(default_copy_name('CT', {'CT (copy)'}), 'CT (copy 2)')
            self.assertEqual(default_copy_name('CT', {'CT (copy)', 'CT (copy 2)'}), 'CT (copy 3)')

    def test_long_name_is_shortened_to_fit(self):
        with override('en'):
            name = default_copy_name('x' * 255, set())

        self.assertEqual(len(name), 255)
        self.assertTrue(name.endswith(' (copy)'))

    def test_translated(self):
        with override('fr'):
            self.assertEqual(default_copy_name('CT', set()), 'CT (copie)')


class PreviewTests(DuplicationTestCase):
    async def test_counts_of_each_mode(self):
        preview = await album_duplication.preview(self.steward, await self.album(self.review))

        self.assertEqual([(parent.name, parent.series_count) for parent in preview.parents], [('CT', 2), ('SEG', 1)])
        self.assertEqual(preview.own_series_count, 1)
        self.assertEqual(preview.merged_series_count, 4)
        self.assertEqual(preview.lineage_series_count, 4)

    async def test_root_album_has_no_parents(self):
        preview = await album_duplication.preview(self.steward, await self.album(self.ct))

        self.assertEqual(preview.parents, [])
        self.assertEqual(preview.own_series_count, 2)
