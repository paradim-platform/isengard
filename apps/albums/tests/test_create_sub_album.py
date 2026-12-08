"""Sub-albums are created from the page of their parent, which then shows what they inherit."""

from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.albums.models import Album, ProjectMembership
from apps.albums.tests.settings_data import album_settings_data
from apps.albums.tests.test_sub_album_inheritance import SubAlbumTestCase

User = get_user_model()


class TestCreateSubAlbum(SubAlbumTestCase):
    def _post(self, user, name='Model v2', album=None):
        self.client.force_login(user)
        url = reverse('create_sub_album', args=[(album or self.algorithm).album_id])
        return self.client.post(url, {'name': name, 'description': 'Second run', 'category': 'algorithm', 'stewards': [user.pk]})

    def test_the_form_names_the_parent_and_offers_the_creator_as_steward(self):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('create_sub_album', args=[self.algorithm.album_id]))

        self.assertContains(response, 'Create New Sub-album')
        self.assertContains(response, 'Sub-album of <span class="font-medium text-white">Algorithm</span>', html=False)
        self.assertNotContains(response, 'name="project"')
        self.assertEqual(response.context['form'].initial['stewards'], [self.researcher.pk])

    def test_a_member_with_can_create_subalbum_creates_a_sub_album_in_the_project_of_the_parent(self):
        response = self._post(self.researcher)

        album = Album.objects.get(name='Model v2')
        self.assertRedirects(response, reverse('album_studies', args=[album.album_id]), fetch_redirect_response=False)
        self.assertEqual((album.parent, album.project, album.category), (self.algorithm, self.project, 'algorithm'))
        self.assertEqual(list(album.stewards.all()), [self.researcher])

    def test_the_new_sub_album_shows_the_series_of_its_ancestors(self):
        self._post(self.researcher)
        album = Album.objects.get(name='Model v2')

        response = self.client.get(reverse('album_studies', args=[album.album_id]))

        self.assertEqual({row['study'].uid for row in response.context['content']}, {'1.1', '1.2'})

    def test_project_stewards_create_sub_albums_of_any_album(self):
        self.assertEqual(self._post(self.project_steward, album=self.review).status_code, 302)
        self.assertEqual(Album.objects.get(name='Model v2').parent, self.review)

    def test_a_member_without_can_create_subalbum_is_refused(self):
        self.assertEqual(self._post(self.curator).status_code, 403)
        self.assertFalse(Album.objects.filter(name='Model v2').exists())

    def test_stewards_are_chosen_among_the_users_who_see_the_parent(self):
        """Like its members: a steward who does not see the parent would not find the sub-album in the album tree."""
        project_member = User.objects.create_user(username='project_member', password='x')
        ProjectMembership.objects.create(project=self.project, user=project_member)
        self.client.force_login(self.project_steward)

        new_sub_album = self.client.get(reverse('create_sub_album', args=[self.acquisition.album_id])).context['form']
        existing_sub_album = self.client.get(reverse('edit_album', args=[self.algorithm.album_id])).context['access']

        # The acquisition album is seen by its members and by the project steward; the algorithm album's steward stays selectable on it.
        self.assertCountEqual(new_sub_album.fields['stewards'].queryset, [self.researcher, self.curator, self.project_steward])
        self.assertCountEqual(existing_sub_album.steward_candidates, [self.researcher, self.curator, self.project_steward, self.algorithm_steward])

    def test_a_steward_who_does_not_see_the_parent_is_refused(self):
        self.client.force_login(self.project_steward)

        response = self.client.post(
            reverse('create_sub_album', args=[self.acquisition.album_id]), {'name': 'Model v2', 'category': 'algorithm', 'stewards': [self.algorithm_steward.pk]}
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Album.objects.filter(name='Model v2').exists())

    def test_the_name_is_unique_among_the_sub_albums_of_the_parent(self):
        response = self._post(self.project_steward, name='Manual', album=self.acquisition)

        self.assertContains(response, 'A sub-album with this name already exists in this album.', status_code=400)
        self.assertEqual(Album.objects.filter(name='Manual').count(), 1)

    def test_sub_albums_of_different_albums_may_share_a_name(self):
        # Manual is a sub-album of Acquisition, Acquisition and Destination root albums: a sub-album of Algorithm may be named
        # like any of them, but not like Review, its sibling.
        self.assertContains(self._post(self.researcher, name='Review'), 'A sub-album with this name already exists in this album.', status_code=400)
        for name in ('Manual', 'Acquisition', 'Destination'):
            with self.subTest(name=name):
                self.assertEqual(self._post(self.researcher, name=name).status_code, 302)
                self.assertTrue(Album.objects.filter(name=name, parent=self.algorithm).exists())

    def test_renaming_a_sub_album_checks_its_siblings_only(self):
        self.client.force_login(self.project_steward)
        url = reverse('edit_album', args=[self.manual.album_id])

        taken = self.client.post(url, album_settings_data(self.manual, name='Algorithm'))
        free = self.client.post(url, album_settings_data(self.manual, name='Review'))  # Review is a sub-album of Algorithm

        self.assertContains(taken, 'A sub-album with this name already exists in this album.', status_code=400)
        self.assertEqual(free.status_code, 302)
        self.manual.refresh_from_db()
        self.assertEqual(self.manual.name, 'Review')

    def test_root_albums_keep_unique_names_in_the_project(self):
        self.client.force_login(self.project_steward)

        response = self.client.post(reverse('create_album'), {'project': self.project.pk, 'name': 'Destination', 'category': 'acquisition', 'stewards': [self.project_steward.pk]})

        self.assertContains(response, 'An album with this name already exists in this project.', status_code=400)
        self.assertEqual(Album.objects.filter(name='Destination').count(), 1)

    def test_the_database_refuses_two_siblings_with_the_same_name(self):
        Album.objects.create(name='Review', category='human', project=self.project, parent=self.acquisition)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Album.objects.create(name='Manual', category='human', project=self.project, parent=self.acquisition)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Album.objects.create(name='Destination', category='human', project=self.project)


class TestSubAlbumPage(SubAlbumTestCase):
    def test_the_new_sub_album_button_follows_can_create_subalbum(self):
        url = reverse('create_sub_album', args=[self.algorithm.album_id])

        self.client.force_login(self.researcher)
        self.assertContains(self.client.get(reverse('album_studies', args=[self.algorithm.album_id])), f'href="{url}"')
        self.client.force_login(self.curator)
        self.assertNotContains(self.client.get(reverse('album_studies', args=[self.algorithm.album_id])), f'href="{url}"')

    def test_the_header_links_the_parent_album_when_the_user_sees_it(self):
        parent_url = reverse('album_studies', args=[self.acquisition.album_id])

        self.client.force_login(self.researcher)
        response = self.client.get(reverse('album_studies', args=[self.algorithm.album_id]))
        self.assertContains(response, 'Sub-album of:')
        self.assertContains(response, f'href="{parent_url}"')

        self.client.force_login(self.algorithm_steward)
        response = self.client.get(reverse('album_studies', args=[self.algorithm.album_id]))
        self.assertNotContains(response, 'Sub-album of:')
        self.assertNotContains(response, 'Acquisition')

    def test_the_list_narrows_to_the_own_series_of_a_sub_album(self):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('album_studies', args=[self.algorithm.album_id]), {'own': '1'})

        self.assertEqual({row['study'].uid: row['series_uids'] for row in response.context['content']}, {'1.1': ['1.1.2']})
        self.assertEqual(list(response.context['album_modalities']), ['SEG'])
        self.assertContains(response, 'name="own" value="1" checked')

    def test_a_root_album_has_no_own_series_filter(self):
        self.client.force_login(self.project_steward)

        response = self.client.get(reverse('album_studies', args=[self.acquisition.album_id]))

        self.assertNotContains(response, 'name="own"')

    @patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 0})
    def test_inherited_series_name_the_nearest_parent_album_holding_them(self, _):
        self.algorithm.series.add(self.ct_2)  # Also held by the acquisition album: the nearest one is named.
        self.client.force_login(self.project_steward)

        response = self.client.get(reverse('study_series', args=[self.review.album_id, self.study_2.orthanc_id]))

        self.assertEqual({s.uid: s.source_album for s in response.context['series']}, {self.ct_2.uid: 'Algorithm', self.sr_2.uid: None})
        self.assertContains(response, 'From Algorithm')

    @patch('apps.core.services.orthanc.series_statistics', new_callable=AsyncMock, return_value={'CountInstances': 0})
    def test_own_series_carry_no_source(self, _):
        self.client.force_login(self.researcher)

        response = self.client.get(reverse('study_series', args=[self.algorithm.album_id, self.study_1.orthanc_id]))

        self.assertEqual({s.uid: s.source_album for s in response.context['series']}, {self.ct_1.uid: 'Acquisition', self.seg_1.uid: None})
