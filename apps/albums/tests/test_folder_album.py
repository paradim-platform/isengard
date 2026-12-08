"""A folder (category Folder): an album that holds no series of its own and groups its sub-albums."""

import hashlib
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import override

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.services import access, members
from apps.albums.services.access import ADMIN
from apps.albums.services.album_duplication import DuplicationRefused, Mode, duplicate_album
from apps.albums.services.freeze import freeze_album
from apps.albums.services.tokens import TokenRefused, create_album_token
from apps.albums.views.albums.list import get_albums, get_copy_destination_tree
from apps.core.models import Series, Study

User = get_user_model()

CAN_UPLOAD = AlbumMembership.Permissions.CAN_UPLOAD
CAN_REMOVE = AlbumMembership.Permissions.CAN_REMOVE
CAN_DOWNLOAD = AlbumMembership.Permissions.CAN_DOWNLOAD
CAN_MANAGE_MEMBERS = AlbumMembership.Permissions.CAN_MANAGE_MEMBERS
CAN_CREATE_SUBALBUM = AlbumMembership.Permissions.CAN_CREATE_SUBALBUM
CAN_CREATE_TOKEN = AlbumMembership.Permissions.CAN_CREATE_TOKEN
ALL_PERMISSIONS = dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True)

WRITE_TOKEN = 'folder-write-token'


async def _ids(queryset) -> set[int]:
    return {pk async for pk in queryset.values_list('pk', flat=True)}


class FolderModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Folder model')
        cls.ct = Album.objects.create(name='CT', category='acquisition', project=cls.project)
        cls.folder = Album.objects.create(name='Folder', category='folder', project=cls.project)

    def test_folder_is_selectable_but_holds_no_series(self):
        self.assertIn('folder', Album.Category.selectable())
        self.assertNotIn('folder', Album.Category.with_series())
        self.assertNotIn('snapshot', Album.Category.with_series())
        self.assertIn('acquisition', Album.Category.with_series())

    def test_is_folder_and_series_locked(self):
        folder = Album(name='F', category='folder', project=self.project)
        live = Album(name='L', category='acquisition', project=self.project)
        frozen = Album(name='S', category='snapshot', project=self.project, frozen_at=timezone.now())

        self.assertEqual((folder.is_folder, folder.series_locked), (True, True))
        self.assertEqual((live.is_folder, live.series_locked), (False, False))
        self.assertEqual((frozen.is_folder, frozen.series_locked), (False, True))

    def test_folder_label_in_every_language(self):
        for language, label in (('en', 'Folder'), ('fr', 'Dossier'), ('de', 'Ordner')):
            with self.subTest(language=language), translation.override(language):
                self.assertEqual(str(Album.Category.FOLDER.label), label)

    def test_the_model_refuses_to_turn_an_album_into_a_folder_and_back(self):
        # The rule the forms already follow, for whatever else validates the model (the Django admin): an album holding series
        # would otherwise become a folder whose series no one can remove.
        for album, category in ((self.ct, 'folder'), (self.folder, 'human')):
            with self.subTest(album=album.name):
                album.category = category
                with self.assertRaises(ValidationError):
                    album.full_clean()

    def test_a_folder_is_valid_at_any_level(self):
        for name, parent in (('Root folder', None), ('Under an album', self.ct), ('Under a folder', self.folder)):
            with self.subTest(name=name):
                # Saved first: save() sets the materialized path of a sub-album, which the constraints check.
                Album.objects.create(name=name, category='folder', project=self.project, parent=parent).full_clean()


class FolderWriteTests(TestCase):
    """No path adds or removes a series of a folder, whoever asks; its sub-albums are ordinary albums."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Folder writes')
        cls.folder = Album.objects.create(name='Folder', category='folder', project=cls.project)
        cls.child = Album.objects.create(name='Child', category='acquisition', project=cls.project, parent=cls.folder)
        cls.ct = Album.objects.create(name='CT', category='acquisition', project=cls.project)
        cls.under_ct = Album.objects.create(name='Under CT', category='folder', project=cls.project, parent=cls.ct)
        cls.leaf = Album.objects.create(name='Leaf', category='acquisition', project=cls.project, parent=cls.under_ct)

        cls.superuser = User.objects.create_superuser(username='admin', password='x')
        cls.project_steward = User.objects.create_user(username='project_steward', password='x')
        cls.album_steward = User.objects.create_user(username='album_steward', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.project.stewards.add(cls.project_steward)
        cls.folder.stewards.add(cls.album_steward)
        AlbumMembership.objects.create(album=cls.folder, user=cls.member, **ALL_PERMISSIONS)
        AlbumMembership.objects.create(album=cls.child, user=cls.member, **ALL_PERMISSIONS)

        study = Study.objects.create(orthanc_id='study-folder', uid='1.2.840.77')
        cls.ct_series = Series.objects.create(orthanc_id='series-folder-ct', uid='1.2.840.77.1', modality='CT', study=study)
        cls.ct.series.add(cls.ct_series)

    async def test_folder_denies_upload_and_remove_to_everyone(self):
        for user in (self.superuser, self.project_steward, self.album_steward, self.member):
            with self.subTest(user=user.username):
                flags = await access.permission_flags(user, self.folder)
                self.assertFalse(flags[CAN_UPLOAD])
                self.assertFalse(flags[CAN_REMOVE])

    async def test_folder_keeps_other_permissions(self):
        flags = await access.permission_flags(self.album_steward, self.folder)
        self.assertTrue(flags[ADMIN])
        self.assertTrue(flags[CAN_CREATE_SUBALBUM])
        self.assertTrue(flags[CAN_CREATE_TOKEN])
        self.assertTrue((await access.permission_flags(self.member, self.folder))[CAN_MANAGE_MEMBERS])

    async def test_albums_where_excludes_folders_for_upload_and_remove(self):
        for user in (self.superuser, self.member):
            with self.subTest(user=user.username):
                self.assertNotIn(self.folder.pk, await _ids(access.albums_where(user, CAN_UPLOAD)))
                self.assertNotIn(self.folder.pk, await _ids(access.albums_where(user, CAN_REMOVE)))
        self.assertIn(self.folder.pk, await _ids(access.albums_where(self.member, CAN_DOWNLOAD)))
        self.assertIn(self.child.pk, await _ids(access.albums_where(self.member, CAN_UPLOAD)))

    async def test_sub_album_of_a_folder_accepts_uploads(self):
        self.assertTrue(await access.has_album_permission(self.member, self.child, CAN_UPLOAD))
        self.assertTrue(await access.has_album_permission(self.superuser, self.child, CAN_REMOVE))

    async def test_folder_under_an_album_passes_on_inherited_series(self):
        for album in (self.under_ct, self.leaf):
            with self.subTest(album=album.name):
                self.assertIn(self.ct_series.pk, await _ids(await access.series_scope(self.superuser, album)))

    def test_upload_to_a_folder_is_refused(self):
        self.client.force_login(self.superuser)

        self.assertEqual(self.client.post(reverse('upload_dicom', args=[self.folder.album_id])).status_code, 403)

    def test_copy_into_a_folder_is_refused(self):
        self.client.force_login(self.superuser)

        response = self.client.post(reverse('copy_data_to_album', args=[self.ct.album_id]), {'selected_series': self.ct_series.uid, 'album_transfer': self.folder.album_id})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.folder.series.exists())

    async def test_copy_destinations_show_a_folder_as_ancestor_only(self):
        tree = await get_copy_destination_tree(self.superuser, self.ct)

        by_name = {album.name: album.is_destination for album in tree}
        self.assertFalse(by_name['Folder'])
        self.assertTrue(by_name['Child'])
        self.assertFalse(by_name['Under CT'])

    async def test_write_token_on_a_folder_is_refused(self):
        expiration_date = timezone.now() + timedelta(days=7)
        for user in (self.superuser, self.album_steward):
            with self.subTest(user=user.username):
                with self.assertRaises(TokenRefused) as refused:
                    await create_album_token(user, self.folder, description='t', can_read=True, can_write=True, expiration_date=expiration_date)
                self.assertEqual(refused.exception.field, 'can_write')

        token, _ = await create_album_token(self.album_steward, self.folder, description='t', can_read=True, can_write=False, expiration_date=expiration_date)
        self.assertTrue(token.can_read)

    def test_token_form_of_a_folder_offers_no_write_access(self):
        self.client.force_login(self.album_steward)
        with override('en'):
            response = self.client.get(reverse('create_token', args=[self.folder.album_id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="can_write"')
        self.assertContains(response, 'name="can_read"')

    def test_stow_with_a_write_token_of_a_folder_is_refused(self):
        # A write token that exists anyway (written through the Django admin, say).
        Token.objects.create(
            hash_token=hashlib.sha256(WRITE_TOKEN.encode()).hexdigest(), description='t', album=self.folder, created_by=self.superuser, can_read=True, can_write=True
        )

        # STOW with an empty multipart body: past the authentication it would be refused with a 400, before the DICOM server.
        response = self.client.post(
            reverse('dicomweb-studies'),
            data=b'--B--\r\n',
            content_type='multipart/related; type="application/dicom"; boundary=B',
            HTTP_AUTHORIZATION=f'Bearer {WRITE_TOKEN}',
        )

        self.assertEqual(response.status_code, 401)

    def test_folder_page_has_no_upload_or_remove_button(self):
        self.client.force_login(self.superuser)

        response = self.client.get(reverse('album_studies', args=[self.folder.album_id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="upload-dropdown-list-btn"')
        self.assertNotContains(response, reverse('remove_series_from_album', args=[self.folder.album_id]))

    def test_access_table_of_a_folder_offers_no_upload_or_remove_column(self):
        self.assertEqual(set(members.applicable_permissions(self.folder)) & {CAN_UPLOAD, CAN_REMOVE}, set())
        self.assertIn(CAN_UPLOAD, members.applicable_permissions(self.child))


class FolderCategoryFormTests(TestCase):
    """Folder is chosen when an album is created, then never changed: a folder stays one, an existing album never becomes one."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Folder forms')
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project.stewards.add(cls.steward)
        ProjectMembership.objects.create(project=cls.project, user=cls.steward)
        cls.ct = Album.objects.create(name='CT', category='acquisition', project=cls.project)
        cls.folder = Album.objects.create(name='Folder', category='folder', project=cls.project)
        for album in (cls.ct, cls.folder):
            album.stewards.add(cls.steward)

    def setUp(self):
        self.client.force_login(self.steward)

    def _details(self, album: Album, category: str) -> dict:
        return {'name': album.name, 'description': 'Changed', 'category': category, 'members': [self.steward.pk], 'stewards': [self.steward.pk]}

    def test_create_album_offers_folder(self):
        self.assertContains(self.client.get(f'{reverse("create_album")}?project={self.project.id}'), 'value="folder"')

        response = self.client.post(reverse('create_album'), {'project': self.project.id, 'name': 'New folder', 'category': 'folder', 'stewards': [self.steward.pk]})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Album.objects.get(name='New folder').category, 'folder')

    def test_create_sub_album_offers_folder(self):
        for parent in (self.ct, self.folder):
            with self.subTest(parent=parent.name):
                url = reverse('create_sub_album', args=[parent.album_id])
                self.assertContains(self.client.get(url), 'value="folder"')

                response = self.client.post(url, {'name': f'Folder in {parent.name}', 'category': 'folder', 'stewards': [self.steward.pk]})

                self.assertEqual(response.status_code, 302)
                sub_folder = Album.objects.get(name=f'Folder in {parent.name}')
                self.assertEqual((sub_folder.category, sub_folder.parent_id), ('folder', parent.pk))

    def test_settings_of_a_folder_keep_the_folder_category(self):
        response = self.client.get(reverse('edit_album', args=[self.folder.album_id]))
        self.assertContains(response, 'value="folder"')
        self.assertNotContains(response, 'value="human"')

        self.client.post(reverse('edit_album', args=[self.folder.album_id]), self._details(self.folder, 'human'))

        self.folder.refresh_from_db()
        self.assertEqual(self.folder.category, 'folder')

    def test_settings_of_another_album_do_not_offer_folder(self):
        response = self.client.get(reverse('edit_album', args=[self.ct.album_id]))
        self.assertContains(response, 'value="human"')
        self.assertNotContains(response, 'value="folder"')

        self.client.post(reverse('edit_album', args=[self.ct.album_id]), self._details(self.ct, 'folder'))

        self.ct.refresh_from_db()
        self.assertEqual(self.ct.category, 'acquisition')


class FolderFreezeDuplicateTests(TestCase):
    """A folder is neither frozen nor duplicated, and no copy is a folder; a parent folder is copied as an empty folder."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Folder copies')
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project.stewards.add(cls.steward)
        cls.folder = Album.objects.create(name='F', category='folder', project=cls.project)
        cls.sub = Album.objects.create(name='S', category='algorithm', project=cls.project, parent=cls.folder)
        cls.ct = Album.objects.create(name='CT', category='acquisition', project=cls.project)
        study = Study.objects.create(orthanc_id='study-folder-copies', uid='1.2.840.78')
        cls.sub_series = Series.objects.create(orthanc_id='series-folder-sub', uid='1.2.840.78.1', modality='SEG', study=study)
        cls.ct_series = Series.objects.create(orthanc_id='series-folder-ct2', uid='1.2.840.78.2', modality='CT', study=study)
        cls.sub.series.add(cls.sub_series)
        cls.ct.series.add(cls.ct_series)

    async def _album(self, album: Album) -> Album:
        # With its project: what access.get_album_for gives the services.
        return await Album.objects.select_related('project').aget(pk=album.pk)

    def _page(self, album: Album):
        self.client.force_login(self.steward)
        return self.client.get(reverse('album_studies', args=[album.album_id]))

    async def test_freezing_a_folder_is_refused(self):
        with self.assertRaises(PermissionDenied):
            await freeze_album(self.steward, await self._album(self.folder), name='v1', members=[])
        self.assertFalse(await Album.objects.filter(name='v1').aexists())

    def test_freeze_page_and_button_of_a_folder(self):
        url = reverse('freeze_album', args=[self.folder.album_id])
        self.assertNotContains(self._page(self.folder), f'href="{url}"')

        self.assertEqual(self.client.get(url).status_code, 403)

    async def test_duplicating_a_folder_is_refused(self):
        with self.assertRaises(DuplicationRefused):
            await duplicate_album(self.steward, await self._album(self.folder), name='F2')
        self.assertFalse(await Album.objects.filter(name='F2').aexists())

    def test_duplicate_page_and_button_of_a_folder(self):
        url = reverse('duplicate_album', args=[self.folder.album_id])
        self.assertNotContains(self._page(self.folder), f'href="{url}"')

        self.assertEqual(self.client.get(url).status_code, 403)

    async def test_folder_is_never_the_category_of_a_copy(self):
        with self.assertRaises(DuplicationRefused):
            await duplicate_album(self.steward, await self._album(self.ct), name='CT2', category='folder')
        self.assertFalse(await Album.objects.filter(name='CT2').aexists())

        await self.async_client.aforce_login(self.steward)
        response = await self.async_client.get(reverse('duplicate_album', args=[self.ct.album_id]))
        self.assertNotContains(response, 'value="folder"')

    async def test_lineage_copies_a_parent_folder_as_an_empty_folder(self):
        duplicate = await duplicate_album(self.steward, await self._album(self.sub), name='S2', mode=Mode.LINEAGE)

        [folder_copy] = duplicate.parents
        self.assertEqual(folder_copy.category, 'folder')
        self.assertFalse(await folder_copy.series.aexists())
        self.assertEqual(duplicate.album.category, 'algorithm')
        self.assertEqual(await _ids(duplicate.album.series.all()), {self.sub_series.pk})

    async def test_a_sub_album_in_a_folder_under_an_album_is_duplicated_in_every_mode(self):
        # CT / Models (folder) / Leaf: the sub-album inherits the CT through the folder, which holds nothing.
        models = await Album.objects.acreate(name='Models', category='folder', project=self.project, parent=self.ct)
        leaf = await Album.objects.acreate(name='Leaf', category='algorithm', project=self.project, parent=models)
        study = await Study.objects.aget(uid='1.2.840.78')
        leaf_series = await Series.objects.acreate(orthanc_id='series-folder-leaf', uid='1.2.840.78.3', modality='SEG', study=study)
        await leaf.series.aadd(leaf_series)
        source = await self._album(leaf)

        own = await duplicate_album(self.steward, source, name='Leaf only', mode=Mode.ALBUM)
        merged = await duplicate_album(self.steward, source, name='Leaf merged', mode=Mode.MERGED)
        lineage = await duplicate_album(self.steward, source, name='Leaf lineage', mode=Mode.LINEAGE)

        # ``album`` and ``merged``: one root album, of the sub-album's category, with its own series or also the inherited CT.
        for duplicate, series in ((own, {leaf_series.pk}), (merged, {self.ct_series.pk, leaf_series.pk})):
            with self.subTest(album=duplicate.album.name):
                self.assertEqual((duplicate.parents, duplicate.album.parent_id, duplicate.album.category), ([], None, 'algorithm'))
                self.assertEqual(await _ids(duplicate.album.series.all()), series)
        # ``lineage``: the same tree, the copy of the folder an empty folder between the copies of CT and of the sub-album.
        ct_copy, folder_copy = lineage.parents
        self.assertEqual((ct_copy.parent_id, ct_copy.category), (None, 'acquisition'))
        self.assertEqual(await _ids(ct_copy.series.all()), {self.ct_series.pk})
        self.assertEqual((folder_copy.parent_id, folder_copy.category), (ct_copy.pk, 'folder'))
        self.assertFalse(await folder_copy.series.aexists())
        self.assertEqual((lineage.album.parent_id, lineage.album.category), (folder_copy.pk, 'algorithm'))
        self.assertEqual(await _ids(lineage.album.series.all()), {leaf_series.pk})


class FolderDisplayTests(TestCase):
    """A folder is marked in the project tree and on its page, and comes first among its siblings."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Folder display')
        cls.superuser = User.objects.create_superuser(username='admin', password='x')

    def setUp(self):
        self.client.force_login(self.superuser)

    def _create(self, name: str, category: str, parent: Album | None = None) -> Album:
        return Album.objects.create(name=name, category=category, project=self.project, parent=parent)

    async def test_folders_come_first_among_siblings(self):
        await Album.objects.acreate(name='A human', category='human', project=self.project)
        await Album.objects.acreate(name='B acquisition', category='acquisition', project=self.project)
        folder = await Album.objects.acreate(name='Z folder', category='folder', project=self.project)
        await Album.objects.acreate(name='C algo', category='algorithm', project=self.project, parent=folder)
        await Album.objects.acreate(name='Y folder', category='folder', project=self.project, parent=folder)

        names = [album.name for album in await get_albums(self.superuser, self.project)]

        self.assertEqual(names, ['Z folder', 'Y folder', 'C algo', 'B acquisition', 'A human'])

    def test_project_page_marks_folders(self):
        self._create('Folder', 'folder')
        self._create('CT', 'acquisition')

        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        self.assertContains(response, 'href="#icon-folder"', count=1)

    def test_folder_page_marks_the_folder(self):
        folder = self._create('Folder', 'folder')
        ct = self._create('CT', 'acquisition')

        self.assertContains(self.client.get(reverse('album_studies', args=[folder.album_id])), 'href="#icon-folder"', count=1)
        self.assertNotContains(self.client.get(reverse('album_studies', args=[ct.album_id])), 'href="#icon-folder"')

    def test_folder_page_says_its_sub_albums_hold_the_studies(self):
        folder = self._create('Folder', 'folder')
        ct = self._create('CT', 'acquisition')
        message = 'A folder holds no studies of its own: its sub-albums do.'

        self.assertContains(self.client.get(reverse('album_studies', args=[folder.album_id]), HTTP_ACCEPT_LANGUAGE='en'), message)
        self.assertNotContains(self.client.get(reverse('album_studies', args=[ct.album_id]), HTTP_ACCEPT_LANGUAGE='en'), message)

    def test_statistics_do_not_offer_folder(self):
        self._create('Folder', 'folder')
        url = reverse('list_project_albums', args=[self.project.id])

        self.assertNotContains(self.client.get(url), 'value="folder"')
        self.assertEqual(self.client.get(url, {'category': 'folder'}).context['selected_category'], 'all')
