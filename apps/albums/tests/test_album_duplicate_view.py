"""The duplicate page of an album, and its links from the album page and the project page."""

from unittest.mock import AsyncMock, patch

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from apps.albums.models import Album
from apps.albums.services import album_duplication
from apps.albums.tests.test_album_duplication import DuplicationTestCase


class DuplicateViewTestCase(DuplicationTestCase):
    def url(self, album: Album) -> str:
        return reverse('duplicate_album', args=[album.album_id])

    def get(self, user, url):
        self.client.force_login(user)
        with override('en'):
            return self.client.get(url)

    def post(self, user, url, data):
        self.client.force_login(user)
        with override('en'):
            return self.client.post(url, data)


class DuplicatePageTests(DuplicateViewTestCase):
    def test_root_album_shows_name_and_category_without_modes(self):
        response = self.get(self.steward, self.url(self.ct))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="CT (copy)"')
        self.assertContains(response, '<option value="acquisition" selected>')
        self.assertNotContains(response, 'name="mode"')
        self.assertContains(response, 'The copy will hold the 2 series of this album.')

    def test_sub_album_shows_the_three_modes_with_their_counts(self):
        response = self.get(self.steward, self.url(self.review))

        self.assertContains(response, 'id="mode-lineage" name="mode" value="lineage" class="mt-0.5 h-4 w-4 shrink-0 accent-sky-500" checked')
        self.assertContains(response, 'value="merged"')
        self.assertContains(response, 'value="album"')
        self.assertContains(response, '4 series')
        # The parents' copies, root first, prefilled with free names.
        self.assertContains(response, f'name="parent_name_{self.ct.album_id}"')
        self.assertContains(response, 'value="SEG (copy)"')
        self.assertLess(response.content.index(b'value="CT (copy)"'), response.content.index(b'value="SEG (copy)"'))

    def test_lineage_creates_the_tree_and_opens_the_copy(self):
        response = self.post(
            self.steward,
            self.url(self.review),
            {'mode': 'lineage', 'name': 'Review v2', 'category': 'human', f'parent_name_{self.ct.album_id}': 'CT v2', f'parent_name_{self.seg.album_id}': 'SEG v2'},
        )

        copy = Album.objects.get(name='Review v2')
        self.assertRedirects(response, reverse('album_studies', args=[copy.album_id]), fetch_redirect_response=False)
        self.assertEqual(copy.parent.name, 'SEG v2')
        self.assertEqual(copy.parent.parent.name, 'CT v2')
        self.assertEqual(set(copy.parent.parent.series.all()), set(self.ct_series))

    def test_merged_creates_one_root_album(self):
        self.post(self.steward, self.url(self.review), {'mode': 'merged', 'name': 'Review merged', 'category': 'human', f'parent_name_{self.ct.album_id}': 'CT'})

        copy = Album.objects.get(name='Review merged')
        self.assertIsNone(copy.parent_id)
        self.assertEqual(copy.series.count(), 4)
        # The parents' names are only read with their copies: a name taken by the parent itself is ignored.
        self.assertFalse(Album.objects.filter(name='CT (copy)').exists())

    def test_only_the_sub_albums_data(self):
        self.post(self.steward, self.url(self.review), {'mode': 'album', 'name': 'Review alone', 'category': 'human'})

        self.assertEqual(set(Album.objects.get(name='Review alone').series.all()), {self.review_series})

    def test_name_of_a_root_album_is_a_form_error(self):
        # The copy of a root album is a root album: its name is unique among the root albums of the project.
        response = self.post(self.steward, self.url(self.ct), {'name': 'CT', 'category': 'acquisition'})

        self.assertContains(response, 'An album with this name already exists in this project.', status_code=400)

    def test_a_root_copy_may_take_the_name_of_a_sub_album(self):
        response = self.post(self.steward, self.url(self.ct), {'name': 'Manual', 'category': 'acquisition'})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Album.objects.filter(name='Manual').count(), 2)

    def test_parent_copy_names_are_checked_in_lineage_mode(self):
        albums_before = Album.objects.count()
        # The copy of CT is a root album: 'CT' is taken. The copy of SEG is a sub-album of a new album: only its fellow copies matter.
        data = {'mode': 'lineage', 'name': 'Review v2', 'category': 'human', f'parent_name_{self.ct.album_id}': 'CT', f'parent_name_{self.seg.album_id}': 'Review v2'}

        response = self.post(self.steward, self.url(self.review), data)

        self.assertContains(response, 'An album with this name already exists in this project.', status_code=400)
        self.assertContains(response, 'Two copies cannot have the same name.', status_code=400)
        self.assertEqual(Album.objects.count(), albums_before)

    def test_the_sub_album_copies_of_a_lineage_may_take_existing_names(self):
        # Sub-albums of new albums: no existing album is their sibling.
        data = {'mode': 'lineage', 'name': 'Review', 'category': 'human', f'parent_name_{self.ct.album_id}': 'CT v2', f'parent_name_{self.seg.album_id}': 'SEG'}

        response = self.post(self.steward, self.url(self.review), data)

        self.assertEqual(response.status_code, 302)
        copy = Album.objects.get(name='Review', parent__name='SEG', parent__parent__name='CT v2')
        self.assertRedirects(response, f'/albums/{copy.album_id}/', fetch_redirect_response=False)

    def test_empty_parent_copy_name_is_required_in_lineage_mode(self):
        data = {'mode': 'lineage', 'name': 'Review v2', 'category': 'human', f'parent_name_{self.ct.album_id}': ' ', f'parent_name_{self.seg.album_id}': 'SEG v2'}

        self.assertContains(self.post(self.steward, self.url(self.review), data), 'This field is required.', status_code=400)

    def test_unknown_mode_is_a_form_error(self):
        response = self.post(self.steward, self.url(self.review), {'mode': 'everything', 'name': 'Review v2', 'category': 'human'})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Album.objects.filter(name='Review v2').exists())

    def test_name_taken_meanwhile_is_shown_on_the_form(self):
        with patch.object(album_duplication, 'taken_names', new=AsyncMock(return_value=set())):
            response = self.post(self.steward, self.url(self.ct), {'name': 'CT', 'category': 'acquisition'})

        self.assertContains(response, 'was created meanwhile in this project', status_code=400)

    def test_frozen_album_asks_for_a_category(self):
        snapshot = Album.objects.create(name='Snapshot', category='snapshot', project=self.project, frozen_at=timezone.now())

        page = self.get(self.steward, self.url(snapshot))
        refused = self.post(self.steward, self.url(snapshot), {'name': 'Thawed'})
        accepted = self.post(self.steward, self.url(snapshot), {'name': 'Thawed', 'category': 'acquisition'})

        self.assertContains(page, 'The copy of a frozen album is a live album: choose its category.')
        self.assertNotContains(page, 'value="snapshot"')
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(accepted.status_code, 302)
        self.assertFalse(Album.objects.get(name='Thawed').is_frozen)

    def test_album_steward_member_and_outsider_are_refused(self):
        outsider = self.superuser.__class__.objects.create_user(username='outsider', password='x')

        self.assertEqual(self.get(self.album_steward, self.url(self.review)).status_code, 403)
        self.assertEqual(self.get(self.member, self.url(self.review)).status_code, 403)
        self.assertEqual(self.post(self.member, self.url(self.ct), {'name': 'CT v2', 'category': 'acquisition'}).status_code, 403)
        self.assertEqual(self.get(outsider, self.url(self.review)).status_code, 404)
        self.assertFalse(Album.objects.filter(name='CT v2').exists())


class DuplicateLinksTests(DuplicateViewTestCase):
    def test_album_page_shows_the_button_to_project_stewards_only(self):
        album_page = reverse('album_studies', args=[self.review.album_id])

        self.assertContains(self.get(self.steward, album_page), f'href="{self.url(self.review)}"')
        self.assertNotContains(self.get(self.album_steward, album_page), f'href="{self.url(self.review)}"')
