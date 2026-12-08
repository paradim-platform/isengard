"""A sub-album extends its parent: it shows the series of its ancestors, read-only, next to its own.

Album tree of the tests, in one project:

    acquisition (A): CT of study 1, CT of study 2
    ├── algorithm (B): SEG of study 1
    │   └── review (D): SR of study 2
    └── manual (C): SEG of study 1 (a sibling of B: B never shows it)
"""

from datetime import timedelta
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.http import Http404
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.services import access
from apps.albums.tests.test_download import STREAM_ARCHIVE, _fake_stream_archive
from apps.core.models import Series, Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON

User = get_user_model()

CAN_DOWNLOAD = AlbumMembership.Permissions.CAN_DOWNLOAD
CAN_COPY_DATA = AlbumMembership.Permissions.CAN_COPY_DATA


class SubAlbumTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Inheritance Project')
        cls.acquisition = Album.objects.create(name='Acquisition', category='acquisition', project=cls.project)
        cls.algorithm = Album.objects.create(name='Algorithm', category='algorithm', project=cls.project, parent=cls.acquisition)
        cls.manual = Album.objects.create(name='Manual', category='human', project=cls.project, parent=cls.acquisition)
        cls.review = Album.objects.create(name='Review', category='human', project=cls.project, parent=cls.algorithm)
        cls.destination = Album.objects.create(name='Destination', category='acquisition', project=cls.project)

        cls.study_1 = Study.objects.create(orthanc_id='study-1', uid='1.1', patient_id='PAT-1')
        cls.study_2 = Study.objects.create(orthanc_id='study-2', uid='1.2', patient_id='PAT-2')
        cls.ct_1 = Series.objects.create(orthanc_id='ct-1', uid='1.1.1', modality='CT', study=cls.study_1)
        cls.ct_2 = Series.objects.create(orthanc_id='ct-2', uid='1.2.1', modality='CT', study=cls.study_2)
        cls.seg_1 = Series.objects.create(orthanc_id='seg-1', uid='1.1.2', modality='SEG', study=cls.study_1)
        cls.manual_seg_1 = Series.objects.create(orthanc_id='manual-seg-1', uid='1.1.3', modality='SEG', study=cls.study_1)
        cls.sr_2 = Series.objects.create(orthanc_id='sr-2', uid='1.2.2', modality='SR', study=cls.study_2)
        cls.acquisition.series.add(cls.ct_1, cls.ct_2)
        cls.algorithm.series.add(cls.seg_1)
        cls.manual.series.add(cls.manual_seg_1)
        cls.review.series.add(cls.sr_2)

        # Sees the acquisition album without any right on it; can do everything on the algorithm album.
        cls.researcher = User.objects.create_user(username='researcher', password='x')
        # Downloads and copies from both albums.
        cls.curator = User.objects.create_user(username='curator', password='x')
        # Steward of the algorithm album only, without access to the acquisition album.
        cls.algorithm_steward = User.objects.create_user(username='algorithm_steward', password='x')
        cls.project_steward = User.objects.create_user(username='project_steward', password='x')

        for user in (cls.researcher, cls.curator, cls.algorithm_steward):
            ProjectMembership.objects.create(project=cls.project, user=user)
        cls.project.stewards.add(cls.project_steward)
        cls.algorithm.stewards.add(cls.algorithm_steward)
        all_rights = dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True)
        AlbumMembership.objects.create(album=cls.acquisition, user=cls.researcher)
        AlbumMembership.objects.create(album=cls.algorithm, user=cls.researcher, **all_rights)
        AlbumMembership.objects.create(album=cls.acquisition, user=cls.curator, can_download=True, can_copy_data=True)
        AlbumMembership.objects.create(album=cls.algorithm, user=cls.curator, can_upload=True, can_download=True, can_copy_data=True, can_create_token=True)
        for user in (cls.researcher, cls.curator):
            AlbumMembership.objects.create(album=cls.destination, user=user, can_upload=True)

    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False)


class TestAlbumModel(SubAlbumTestCase):
    def setUp(self):
        super().setUp()
        # Validation messages checked outside of a request: the active language is the one the previous test of the process
        # left, French after a test client request with "Accept-Language: fr" (the test client runs LocaleMiddleware in
        # this thread, and nothing deactivates it). Under ASGI, each request has its own context: no such leak.
        self.enterContext(translation.override('en'))

    def test_lineage_goes_up_to_the_root_album(self):
        with self.assertNumQueries(0):
            self.assertEqual(self.review.lineage_ids, [self.review.pk, self.algorithm.pk, self.acquisition.pk])
            self.assertEqual(self.acquisition.lineage_ids, [self.acquisition.pk])

    def test_a_sub_album_stays_in_the_project_of_its_parent(self):
        album = Album(name='Elsewhere', category='algorithm', project=Project.objects.create(name='Other'), parent=self.acquisition)

        with self.assertRaisesMessage(ValidationError, 'project of its parent album'):
            album.full_clean()

    def test_a_sub_album_of_a_private_album_cannot_be_public(self):
        self.algorithm.public = True

        with self.assertRaisesMessage(ValidationError, 'only be public if its parent album is public'):
            self.algorithm.full_clean()

    def test_an_album_with_public_sub_albums_cannot_become_private(self):
        Album.objects.filter(pk__in=[self.acquisition.pk, self.algorithm.pk]).update(public=True)
        self.acquisition.refresh_from_db()
        self.acquisition.full_clean()

        self.acquisition.public = False
        with self.assertRaisesMessage(ValidationError, 'Make the public sub-albums of this album private first'):
            self.acquisition.full_clean()

    def test_the_album_form_still_validates_a_sub_album(self):
        """AlbumForm has neither `parent` nor `public`: the model rules must not break it."""
        self.client.force_login(self.project_steward)

        response = self.client.post(
            reverse('edit_album', args=[self.algorithm.album_id]), {'name': 'Algorithm v2', 'description': '', 'category': 'algorithm', 'stewards': [self.algorithm_steward.pk]}
        )

        self.assertEqual(response.status_code, 302)
        self.algorithm.refresh_from_db()
        self.assertEqual((self.algorithm.name, self.algorithm.parent_id), ('Algorithm v2', self.acquisition.pk))

    def test_admin_never_changes_the_parent_nor_the_project(self):
        model_admin = site._registry[Album]
        request = RequestFactory().get('/admin/')

        self.assertIn('parent', model_admin.get_readonly_fields(request, self.algorithm))
        self.assertIn('project', model_admin.get_readonly_fields(request, self.algorithm))
        # Chosen when the album is created.
        self.assertNotIn('parent', model_admin.get_readonly_fields(request))
        self.assertNotIn('project', model_admin.get_readonly_fields(request))


class TestSeriesScope(SubAlbumTestCase):
    async def _uids(self, user, album, **kwargs) -> set[str]:
        return {uid async for uid in (await access.series_scope(user, album, **kwargs)).values_list('uid', flat=True)}

    async def test_a_sub_album_shows_its_own_series_and_those_of_its_ancestors(self):
        self.assertEqual(await self._uids(self.researcher, self.algorithm), {'1.1.1', '1.2.1', '1.1.2'})
        self.assertEqual(await self._uids(self.project_steward, self.review), {'1.1.1', '1.2.1', '1.1.2', '1.2.2'})

    async def test_a_sibling_lends_nothing(self):
        self.assertNotIn(self.manual_seg_1.uid, await self._uids(self.project_steward, self.algorithm))

    async def test_a_parent_album_does_not_show_the_series_of_its_sub_albums(self):
        self.assertEqual(await self._uids(self.project_steward, self.acquisition), {'1.1.1', '1.2.1'})

    async def test_an_ancestor_the_user_cannot_see_lends_nothing(self):
        self.assertEqual(await self._uids(self.algorithm_steward, self.algorithm), {'1.1.2'})

    async def test_own_series_only(self):
        self.assertEqual(await self._uids(self.researcher, self.algorithm, inherited=False), {'1.1.2'})

    async def test_a_series_held_by_the_album_and_its_parent_comes_once(self):
        await self.algorithm.series.aadd(self.ct_1)

        self.assertEqual(await (await access.series_scope(self.researcher, self.algorithm)).acount(), 3)

    async def test_scoped_series_tells_inherited_series_apart(self):
        series = await access.scoped_series(self.researcher, self.algorithm, uids={self.ct_1.uid, self.seg_1.uid})

        self.assertEqual({s.uid: s.inherited for s in series}, {self.ct_1.uid: True, self.seg_1.uid: False})

    async def test_scoped_series_rejects_a_series_of_a_sibling(self):
        with self.assertRaises(Http404):
            await access.scoped_series(self.project_steward, self.algorithm, uids={self.manual_seg_1.uid})

    async def test_an_inherited_series_follows_the_permission_of_the_album_holding_it(self):
        uids = {self.ct_1.uid, self.seg_1.uid}
        researcher = await access.scoped_series(self.researcher, self.algorithm, uids=uids, permission=CAN_DOWNLOAD)
        curator = await access.scoped_series(self.curator, self.algorithm, uids=uids, permission=CAN_DOWNLOAD)

        self.assertEqual({s.uid: s.permitted for s in researcher}, {self.ct_1.uid: False, self.seg_1.uid: True})
        self.assertEqual({s.uid: s.permitted for s in curator}, {self.ct_1.uid: True, self.seg_1.uid: True})

    async def test_an_inherited_series_is_permitted_by_any_ancestor_holding_it(self):
        # The review album inherits from the algorithm album, where the researcher holds every right, and from the acquisition album.
        await self.algorithm.series.aadd(self.ct_1)

        series = await access.scoped_series(self.researcher, self.review, uids={self.ct_1.uid, self.ct_2.uid}, permission=CAN_DOWNLOAD)

        self.assertEqual({s.uid: s.permitted for s in series}, {self.ct_1.uid: True, self.ct_2.uid: False})

    async def test_scoped_study_through_an_inherited_series(self):
        self.assertEqual(await access.scoped_study(self.researcher, self.algorithm, self.study_2.orthanc_id), self.study_2)
        with self.assertRaises(Http404):
            await access.scoped_study(self.algorithm_steward, self.algorithm, self.study_2.orthanc_id)

    async def test_holds_on_visible_ancestors(self):
        self.assertTrue(await access.holds_on_visible_ancestors(self.curator, self.algorithm, CAN_DOWNLOAD))
        self.assertFalse(await access.holds_on_visible_ancestors(self.researcher, self.algorithm, CAN_DOWNLOAD))
        self.assertTrue(await access.holds_on_visible_ancestors(self.researcher, self.acquisition, CAN_DOWNLOAD))  # a root album
        # Every ancestor is required: the researcher downloads from the algorithm album, not from the acquisition album.
        self.assertFalse(await access.holds_on_visible_ancestors(self.researcher, self.review, CAN_DOWNLOAD))
        # A parent the user does not see lends nothing, so it requires nothing.
        self.assertTrue(await access.holds_on_visible_ancestors(self.algorithm_steward, self.algorithm, CAN_DOWNLOAD))


class TestAlbumPage(SubAlbumTestCase):
    def test_a_sub_album_lists_the_studies_and_series_of_its_parent(self):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('album_studies', args=[self.algorithm.album_id]))

        rows = {row['study'].uid: set(row['series_uids']) for row in response.context['content']}
        self.assertEqual(rows, {'1.1': {'1.1.1', '1.1.2'}, '1.2': {'1.2.1'}})
        self.assertEqual(list(response.context['album_modalities']), ['CT', 'SEG'])

    def test_the_modality_filter_also_matches_inherited_series(self):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('album_studies', args=[self.algorithm.album_id]), {'modality': 'CT'})

        self.assertEqual({row['study'].uid for row in response.context['content']}, {'1.1', '1.2'})

    def test_a_steward_who_does_not_see_the_parent_only_gets_the_own_series(self):
        self.client.force_login(self.algorithm_steward)

        response = self.client.get(reverse('album_studies', args=[self.algorithm.album_id]))

        self.assertEqual({row['study'].uid: row['series_uids'] for row in response.context['content']}, {'1.1': ['1.1.2']})

    @patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 0})
    def test_the_series_of_a_study_include_inherited_ones(self, _):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('study_series', args=[self.algorithm.album_id, self.study_1.orthanc_id]))

        self.assertEqual({s.uid for s in response.context['series']}, {'1.1.1', '1.1.2'})

    @patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 0})
    def test_the_series_of_a_study_leave_out_the_inherited_ones_with_the_own_series_filter(self, _):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('study_series', args=[self.algorithm.album_id, self.study_1.orthanc_id]), {'own': '1'})

        self.assertEqual([s.uid for s in response.context['series']], ['1.1.2'])

    def test_the_tags_of_a_study_leave_out_the_inherited_series_with_the_own_series_filter(self):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('study_tags', args=[self.algorithm.album_id, self.study_1.orthanc_id]), {'own': '1'})

        self.assertEqual([s['id'] for s in response.context['explorer']['series']], [self.seg_1.orthanc_id])

    @patch('apps.albums.services.study_filters.STUDY_PAGE_SIZE', 1)
    def test_the_own_series_filter_follows_the_links_of_a_study(self):
        self.algorithm.series.add(Series.objects.create(orthanc_id='seg-2', uid='1.2.3', modality='SEG', study=self.study_2))
        self.client.force_login(self.researcher)
        page_url = reverse('album_studies', args=[self.algorithm.album_id])

        # The first page, then the next one, loaded by the infinite scroll.
        for page, study in ((1, self.study_1), (2, self.study_2)):
            with self.subTest(page=page):
                response = self.client.get(page_url, {'own': '1', 'page': page}, headers={'HX-Request': 'true'})
                for name in ('study_series', 'study_tags'):
                    self.assertContains(response, f'{reverse(name, args=[self.algorithm.album_id, study.orthanc_id])}?own=1')

        # The Tags button of the toolbar reads it when every series of a study is selected.
        own_only_list = r'id="studies-list"\s+data-own-only'
        self.assertRegex(self.client.get(page_url, {'own': '1'}).content.decode(), own_only_list)

        response = self.client.get(page_url)
        for name in ('study_series', 'study_tags'):
            self.assertNotContains(response, f'{reverse(name, args=[self.algorithm.album_id, self.study_1.orthanc_id])}?own=1')
        self.assertNotRegex(response.content.decode(), own_only_list)

    @patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 1})
    @patch('apps.core.services.orthanc.render_thumbnail', new_callable=AsyncMock, return_value=b'jpeg')
    def test_thumbnail_of_an_inherited_series(self, thumbnail, statistics):
        """The series list of the sub-album issues the URL of an inherited series to whom sees the parent, and its URL only
        works in that browser's session: the steward who does not see the parent gets no URL, and a stolen one is refused."""
        series_url = reverse('study_series', args=[self.algorithm.album_id, self.study_1.orthanc_id])
        self.client.force_login(self.researcher)
        urls = {s.orthanc_id: s.thumbnail_url for s in self.client.get(series_url).context['series']}
        self.assertEqual(self.client.get(urls[self.ct_1.orthanc_id]).status_code, 200)

        self.client.force_login(self.algorithm_steward)
        self.assertNotIn(self.ct_1.orthanc_id, {s.orthanc_id for s in self.client.get(series_url).context['series']})
        self.assertEqual(self.client.get(urls[self.ct_1.orthanc_id]).status_code, 403)
        thumbnail.assert_awaited_once_with(self.ct_1.orthanc_id)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    async def test_the_viewer_opens_a_study_of_the_parent(self):
        await self.async_client.aforce_login(self.researcher)

        response = await self.async_client.get(reverse('open_viewer', args=[self.algorithm.album_id, self.study_2.orthanc_id]))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(response.url).query)['StudyInstanceUIDs'], [self.study_2.uid])

    def test_the_remove_confirmation_warns_about_the_sub_albums(self):
        self.client.force_login(self.project_steward)

        parent_page = self.client.get(reverse('album_studies', args=[self.acquisition.album_id]))
        leaf_page = self.client.get(reverse('album_studies', args=[self.review.album_id]))

        self.assertContains(parent_page, 'This album has 3 sub-albums: they show its series')
        self.assertNotContains(leaf_page, 'This album has')


class TestActionsOnInheritedSeries(SubAlbumTestCase):
    def test_downloading_a_study_of_a_sub_album_leaves_out_the_inherited_series_without_can_download_on_the_parent(self):
        url = reverse('download_series', args=[self.algorithm.album_id])
        data = {'selected_series_orthanc_ids': f'{self.ct_1.orthanc_id},{self.seg_1.orthanc_id}'}  # Study 1, ticked as a whole.

        with patch(STREAM_ARCHIVE, side_effect=_fake_stream_archive) as stream_archive:
            self.client.force_login(self.researcher)
            self.assertEqual(self.client.post(url, data).status_code, 200)
            stream_archive.assert_called_once_with([self.seg_1.orthanc_id])

            stream_archive.reset_mock()
            self.client.force_login(self.curator)
            self.assertEqual(self.client.post(url, data).status_code, 200)
            stream_archive.assert_called_once_with([self.ct_1.orthanc_id, self.seg_1.orthanc_id])

    def test_downloading_only_inherited_series_without_can_download_on_the_parent_is_refused(self):
        self.client.force_login(self.researcher)

        with patch(STREAM_ARCHIVE, side_effect=_fake_stream_archive) as stream_archive:
            response = self.client.post(reverse('download_series', args=[self.algorithm.album_id]), {'selected_series_orthanc_ids': self.ct_1.orthanc_id})

        self.assertEqual(response.status_code, 403)
        stream_archive.assert_not_called()

    def test_own_series_are_downloaded_without_any_right_on_the_parent(self):
        with patch(STREAM_ARCHIVE, side_effect=_fake_stream_archive) as stream_archive:
            self.client.force_login(self.researcher)

            response = self.client.post(reverse('download_series', args=[self.algorithm.album_id]), {'selected_series_orthanc_ids': self.seg_1.orthanc_id})

        self.assertEqual(response.status_code, 200)
        stream_archive.assert_called_once_with([self.seg_1.orthanc_id])

    def _copy(self, user, *series, source=None, to=None):
        self.client.force_login(user)
        url = reverse('copy_data_to_album', args=[(source or self.algorithm).album_id])
        return self.client.post(url, {'album_transfer': (to or self.destination).album_id, 'selected_series': [s.uid for s in series]})

    def test_copying_a_study_of_a_sub_album_leaves_out_the_inherited_series_without_can_copy_data_on_the_parent(self):
        response = self._copy(self.researcher, self.ct_1, self.seg_1)

        self.assertContains(response, '1 series added to Destination. 1 series of a parent album not copied')
        self.assertEqual(list(self.destination.series.all()), [self.seg_1])

    def test_copying_only_inherited_series_without_can_copy_data_on_the_parent_copies_nothing(self):
        response = self._copy(self.researcher, self.ct_1)

        self.assertContains(response, 'Nothing copied')
        self.assertFalse(self.destination.series.exists())

    def test_inherited_series_are_copied_with_can_copy_data_on_the_parent(self):
        response = self._copy(self.curator, self.ct_1, self.seg_1)

        self.assertContains(response, '2 series added to Destination.')
        self.assertCountEqual(self.destination.series.all(), [self.ct_1, self.seg_1])

    def test_a_series_is_not_copied_into_a_sub_album_that_already_shows_it(self):
        response = self._copy(self.curator, self.ct_1, source=self.acquisition, to=self.algorithm)

        self.assertContains(response, 'Nothing copied')
        self.assertContains(response, '1 series already shown by Algorithm through its parent albums.')
        self.assertEqual(list(self.algorithm.series.all()), [self.seg_1])

    def test_removing_from_a_sub_album_keeps_the_inherited_series(self):
        self.client.force_login(self.researcher)
        url = reverse('remove_series_from_album', args=[self.algorithm.album_id])

        response = self.client.delete(f'{url}?selected_series={self.ct_1.uid},{self.seg_1.uid}')

        self.assertContains(response, '1 series (1 study) removed from Algorithm. 1 series of a parent album was kept.')
        self.assertFalse(self.algorithm.series.exists())
        self.assertCountEqual(self.acquisition.series.all(), [self.ct_1, self.ct_2])

    def test_removing_only_inherited_series_removes_nothing(self):
        self.client.force_login(self.researcher)
        url = reverse('remove_series_from_album', args=[self.algorithm.album_id])

        response = self.client.delete(f'{url}?selected_series={self.ct_1.uid},{self.ct_2.uid}')

        self.assertContains(response, 'The selected series belong to a parent album')
        self.assertContains(response, '2 series of a parent album were kept.')
        self.assertCountEqual(self.acquisition.series.all(), [self.ct_1, self.ct_2])
        self.assertEqual(list(self.algorithm.series.all()), [self.seg_1])

    def test_a_series_of_a_sibling_is_not_removed(self):
        self.client.force_login(self.project_steward)
        url = reverse('remove_series_from_album', args=[self.algorithm.album_id])

        response = self.client.delete(f'{url}?selected_series={self.manual_seg_1.uid}')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(list(self.manual.series.all()), [self.manual_seg_1])


class TestTokenCreation(SubAlbumTestCase):
    def _create(self, user, can_read=False, can_write=False, scope='1'):
        self.client.force_login(user)
        data = {'description': 'pipeline', 'expiration_date': (timezone.now() + timedelta(days=30)).date(), 'can_read': can_read, 'can_write': can_write}
        if scope is not None:
            data['reads_parent_albums'] = scope
        return self.client.post(reverse('create_token', args=[self.algorithm.album_id]), data)

    def test_a_token_reading_the_parent_albums_requires_can_download_on_them(self):
        response = self._create(self.researcher, can_read=True, can_write=True)

        self.assertContains(response, 'Reading the parent albums through a token requires the Download permission on them', status_code=400)
        self.assertFalse(Token.objects.exists())

    def test_without_can_download_on_the_parents_a_reading_token_is_limited_to_the_album(self):
        self.assertEqual(self._create(self.researcher, can_read=True, scope='0').status_code, 200)

        token = Token.objects.get(created_by=self.researcher)
        self.assertEqual((token.can_read, token.reads_parent_albums), (True, False))

    def test_a_post_without_scope_gives_a_token_of_the_album_only(self):
        self.assertEqual(self._create(self.researcher, can_read=True, scope=None).status_code, 200)

        self.assertFalse(Token.objects.get(created_by=self.researcher).reads_parent_albums)

    def test_a_reading_token_is_created_for_a_user_who_downloads_from_the_parents(self):
        self.assertEqual(self._create(self.curator, can_read=True).status_code, 200)
        self.assertTrue(Token.objects.filter(created_by=self.curator, can_read=True, reads_parent_albums=True).exists())

    def test_a_write_only_token_needs_no_right_on_the_parents(self):
        self.assertEqual(self._create(self.researcher, can_write=True).status_code, 200)
        self.assertTrue(Token.objects.filter(created_by=self.researcher, can_read=False, can_write=True).exists())

    def test_a_parent_the_creator_does_not_see_does_not_block_a_reading_token(self):
        self.assertEqual(self._create(self.algorithm_steward, can_read=True).status_code, 200)
        self.assertTrue(Token.objects.filter(created_by=self.algorithm_steward, can_read=True).exists())
