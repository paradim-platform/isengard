"""The other albums holding a study, listed under its series when the study is expanded on an album page ("Also in")."""

from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.study_search import other_albums_holding
from apps.core.models import Series, Study


@patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 0})
class TestStudyOtherAlbums(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='user', password='x')
        cls.project = Project.objects.create(name='Lung')
        cls.other_project = Project.objects.create(name='Archive')
        ProjectMembership.objects.create(project=cls.project, user=cls.user)
        ProjectMembership.objects.create(project=cls.other_project, user=cls.user)

        cls.study = Study.objects.create(orthanc_id='study-o', uid='1.9', patient_id='PAT 1')
        cls.ct = Series.objects.create(orthanc_id='series-ct', uid='1.9.1', modality='CT', study=cls.study)
        cls.seg = Series.objects.create(orthanc_id='series-seg', uid='1.9.2', modality='SEG', study=cls.study)

        cls.album = Album.objects.create(name='Source', category='acquisition', project=cls.project)
        cls.album.series.add(cls.ct)
        cls.cohort = Album.objects.create(name='cohort B', category='human', project=cls.project)
        cls.cohort.series.add(cls.ct)
        # Holds another series of the same study only.
        cls.archive = Album.objects.create(name='All CT', category='acquisition', project=cls.other_project)
        cls.archive.series.add(cls.seg)
        # Holds the study, but the user does not see it.
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=cls.project)
        cls.hidden.series.add(cls.ct)
        cls.unrelated = Album.objects.create(name='Unrelated', category='acquisition', project=cls.project)
        for album in (cls.album, cls.cohort, cls.archive, cls.unrelated):
            AlbumMembership.objects.create(album=album, user=cls.user)

    def setUp(self):
        self.client.force_login(self.user)

    def get(self, album: Album):
        return self.client.get(reverse('study_series', args=[album.album_id, self.study.orthanc_id]))

    async def test_lists_the_visible_albums_holding_a_series_of_the_study_by_project_then_name(self, _):
        others = await other_albums_holding(self.user, self.album, self.study)

        self.assertEqual([album.name for album in others], ['All CT', 'cohort B'])

    async def test_the_parent_albums_a_sub_album_shows_the_study_from_are_left_out(self, _):
        sub_album = await Album.objects.acreate(name='Masks', category='algorithm', project=self.project, parent=self.album)
        await AlbumMembership.objects.acreate(album=sub_album, user=self.user)

        others = await other_albums_holding(self.user, sub_album, self.study)

        self.assertEqual([album.name for album in others], ['All CT', 'cohort B'])

    def test_one_query_for_a_root_album(self, _):
        # The visible albums and the holders are subqueries; a root album has no lineage to look up.
        with self.assertNumQueries(1):
            async_to_sync(other_albums_holding)(self.user, self.album, self.study)

    def test_the_expanded_study_links_the_other_albums_filtered_on_the_patient(self, _):
        response = self.get(self.album)

        self.assertContains(response, 'Also in:')
        self.assertContains(response, f'href="{reverse("album_studies", args=[self.cohort.album_id])}?patient_id=PAT%201"')
        self.assertContains(response, f'href="{reverse("album_studies", args=[self.archive.album_id])}?patient_id=PAT%201"')
        self.assertNotContains(response, 'Hidden')
        self.assertNotContains(response, 'Unrelated')

    def test_the_project_is_named_for_an_album_of_another_project_only(self, _):
        response = self.get(self.album)

        self.assertContains(response, 'Archive ›')
        self.assertNotContains(response, 'Lung ›')

    def test_nothing_shown_when_no_other_album_holds_it(self, _):
        self.cohort.series.clear()
        self.archive.series.clear()

        self.assertNotContains(self.get(self.album), 'Also in:')

    def test_translated(self, _):
        response = self.client.get(reverse('study_series', args=[self.album.album_id, self.study.orthanc_id]), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'Aussi dans :')
