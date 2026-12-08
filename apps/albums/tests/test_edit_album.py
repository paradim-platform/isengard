import re
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import translation

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.tests.settings_data import album_settings_data

PASSWORD = 'password123'

STEWARD_USERNAME = 'steward'
ALBUM_STEWARD_USERNAME = 'album-steward'
MEMBER_USERNAME = 'member'
OUTSIDER_USERNAME = 'outsider'

ORIGINAL_ALBUM_NAME = 'Original album'
ORIGINAL_ALBUM_DESCRIPTION = 'Original description'
UPDATED_ALBUM_NAME = 'Renamed album'
UPDATED_ALBUM_DESCRIPTION = 'New description'
EXISTING_ALBUM_NAME = 'Taken name'


class EditAlbumTestCase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.steward = User.objects.create_user(username=STEWARD_USERNAME, password=PASSWORD)
        self.album_steward = User.objects.create_user(username=ALBUM_STEWARD_USERNAME, password=PASSWORD)
        self.member = User.objects.create_user(username=MEMBER_USERNAME, password=PASSWORD)
        self.outsider = User.objects.create_user(username=OUTSIDER_USERNAME, password=PASSWORD)

        self.project = Project.objects.create(name='Project A', ethics_number='ETH-001')
        self.project.stewards.add(self.steward)

        self.album = Album.objects.create(
            name=ORIGINAL_ALBUM_NAME,
            description=ORIGINAL_ALBUM_DESCRIPTION,
            category=Album.Category.ACQUISITION,
            project=self.project,
        )
        self.album.stewards.add(self.album_steward)

        AlbumMembership.objects.create(album=self.album, user=self.member, can_upload=True)

        self.url = reverse('edit_album', args=[self.album.album_id])

    def payload(self, **overrides):
        data = {
            'name': UPDATED_ALBUM_NAME,
            'description': UPDATED_ALBUM_DESCRIPTION,
            'category': Album.Category.HUMAN,
            # The access table, as it is: the album steward, and the member with their permission.
            'members': [self.album_steward.id, self.member.id],
            'stewards': [self.album_steward.id],
            'can_upload': [self.member.id],
        }
        data.update(overrides)
        return data


class TestEditAlbum(EditAlbumTestCase):
    def test_get_renders_form_for_project_steward(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, 'edit_album.html')
        self.assertEqual(response.context['album'], self.album)
        self.assertEqual(response.context['form'].instance, self.album)

    def test_post_updates_album_and_redirects_to_project_albums(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.url, self.payload())

        self.assertRedirects(response, reverse('list_project_albums', args=[self.project.id]))

        self.album.refresh_from_db()
        self.assertEqual(self.album.name, UPDATED_ALBUM_NAME)
        self.assertEqual(self.album.description, UPDATED_ALBUM_DESCRIPTION)
        self.assertEqual(self.album.category, Album.Category.HUMAN)

    def test_post_cannot_make_an_outsider_steward(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.url, self.payload(stewards=[self.outsider.id]))

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(list(self.album.stewards.all()), [self.album_steward])

    def test_post_updates_stewards(self):
        self.client.force_login(self.steward)

        # A steward is a row of the access table, with its Steward box checked.
        self.client.post(self.url, self.payload(members=[self.steward.id, self.member.id], stewards=[self.steward.id]))

        self.assertEqual(list(self.album.stewards.all()), [self.steward])

    def test_edit_does_not_change_album_id_nor_project(self):
        self.client.force_login(self.steward)
        original_album_id = self.album.album_id

        self.client.post(self.url, self.payload())

        self.album.refresh_from_db()
        self.assertEqual(self.album.album_id, original_album_id)
        self.assertEqual(self.album.project, self.project)

    def test_album_steward_can_edit_their_album(self):
        # `album_steward` is neither a project steward nor a member: their only access comes
        # from `Album.stewards`.
        self.client.force_login(self.album_steward)

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, UPDATED_ALBUM_NAME)

    def test_post_without_name_is_rejected(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.url, self.payload(name=''))

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)

    def test_post_without_name_does_not_change_the_album(self):
        self.client.force_login(self.steward)

        self.client.post(self.url, self.payload(name=''))

        self.album.refresh_from_db()
        self.assertEqual(self.album.name, ORIGINAL_ALBUM_NAME)

    def test_post_with_name_of_another_album_is_rejected(self):
        Album.objects.create(
            name=EXISTING_ALBUM_NAME,
            category=Album.Category.ACQUISITION,
            project=self.project,
        )
        self.client.force_login(self.steward)

        response = self.client.post(self.url, self.payload(name=EXISTING_ALBUM_NAME))

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)

    def test_post_with_name_of_another_album_does_not_change_the_album(self):
        Album.objects.create(
            name=EXISTING_ALBUM_NAME,
            category=Album.Category.ACQUISITION,
            project=self.project,
        )
        self.client.force_login(self.steward)

        self.client.post(self.url, self.payload(name=EXISTING_ALBUM_NAME))

        self.album.refresh_from_db()
        self.assertEqual(self.album.name, ORIGINAL_ALBUM_NAME)


class TestEditAlbumReturnPage(EditAlbumTestCase):
    def setUp(self):
        super().setUp()
        self.album_page = reverse('album_studies', kwargs={'album_id': self.album.album_id})

    def test_album_page_links_to_edit_and_back_for_a_steward(self):
        self.client.force_login(self.album_steward)

        response = self.client.get(self.album_page)

        self.assertContains(response, f'href="{self.url}?next={self.album_page}"')

    def test_album_page_locks_the_edit_button_for_a_member(self):
        self.client.force_login(self.member)

        response = self.client.get(self.album_page)

        self.assertNotContains(response, f'href="{self.url}')
        self.assertContains(response, 'You need the Manage settings or Manage members permission on this album')

    def test_post_redirects_to_next(self):
        self.client.force_login(self.steward)

        response = self.client.post(f'{self.url}?next={self.album_page}', self.payload(next=self.album_page))

        self.assertRedirects(response, self.album_page)

    def test_form_keeps_next_and_cancels_to_it(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.url, {'next': self.album_page})

        self.assertContains(response, f'<input type="hidden" name="next" value="{self.album_page}">', html=True)
        self.assertContains(response, f'href="{self.album_page}"')

    def test_external_next_is_ignored(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.url, self.payload(next='https://evil.example/'))

        self.assertRedirects(response, reverse('list_project_albums', args=[self.project.id]))


class TestEditAlbumPermissions(EditAlbumTestCase):
    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertIn('login', response.url)

    def test_member_without_admin_rights_gets_403(self):
        self.client.force_login(self.member)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_member_without_admin_rights_gets_the_403_page(self):
        self.client.force_login(self.member)

        response = self.client.get(self.url)

        self.assertTemplateUsed(response, '403.html')

    def test_member_without_admin_rights_cannot_post(self):
        self.client.force_login(self.member)

        response = self.client.post(self.url, self.payload())

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_post_by_member_without_admin_rights_does_not_change_the_album(self):
        self.client.force_login(self.member)

        self.client.post(self.url, self.payload())

        self.album.refresh_from_db()
        self.assertEqual(self.album.name, ORIGINAL_ALBUM_NAME)

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_unknown_album_returns_404(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('edit_album', args=['unknown1']))

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)


class TestAlbumSettingsPage(EditAlbumTestCase):
    """The details and the access table of an album (stewards, members and their permissions) are one form of ``edit_album``."""

    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.manager = User.objects.create_user(username='manager', password=PASSWORD)
        self.candidate = User.objects.create_user(username='candidate', password=PASSWORD)
        self.stranger = User.objects.create_user(username='stranger', password=PASSWORD)
        for user in (self.member, self.manager, self.candidate):
            ProjectMembership.objects.create(project=self.project, user=user)
        AlbumMembership.objects.create(album=self.album, user=self.manager, can_manage_members=True, can_upload=True)
        self.membership = AlbumMembership.objects.get(album=self.album, user=self.member)
        self.album_page = reverse('album_studies', args=[self.album.album_id])

    def post(self, user, **overrides):
        self.client.force_login(user)
        return self.client.post(f'{self.url}?next={self.album_page}', album_settings_data(self.album, **overrides))

    def test_album_page_has_one_settings_button(self):
        self.client.force_login(self.album_steward)

        response = self.client.get(self.album_page)

        self.assertContains(response, f'href="{self.url}?next={self.album_page}"')
        self.assertNotContains(response, reverse('manage_album_members', args=[self.album.album_id]))

    def test_the_table_has_a_row_per_person_with_the_steward_flag(self):
        self.client.force_login(self.album_steward)

        response = self.client.get(self.url)

        rows = {row['label']: row for row in response.context['rows']}
        self.assertEqual(set(rows), {'album-steward', 'member', 'manager'})
        self.assertTrue(rows['album-steward']['is_steward'])
        self.assertEqual([perm['name'] for perm in rows['member']['perms'] if perm['checked']], ['can_upload'])
        self.assertCountEqual(response.context['access'].initial['members'], [self.album_steward.pk, self.member.pk, self.manager.pk])
        self.assertContains(response, 'First and last name')

    def test_adding_a_chip_adds_a_member_with_the_checked_permissions(self):
        members = [self.album_steward, self.member, self.manager, self.candidate]

        response = self.post(self.album_steward, members=members, permissions={self.candidate: ['can_download']})

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        membership = self.album.memberships.get(user=self.candidate)
        self.assertTrue(membership.can_download)
        self.assertFalse(membership.can_upload)

    def test_checking_steward_makes_a_member_steward(self):
        self.post(self.album_steward, stewards=[self.album_steward, self.member])

        self.assertCountEqual(self.album.stewards.all(), [self.album_steward, self.member])

    def test_the_trash_revokes_the_member_and_their_sub_albums_access(self):
        sub_album = Album.objects.create(name='Sub', category=Album.Category.ACQUISITION, project=self.project, parent=self.album)
        AlbumMembership.objects.create(album=sub_album, user=self.member)

        self.post(self.album_steward, members=[self.album_steward, self.manager])

        self.assertFalse(AlbumMembership.objects.filter(user=self.member, album__in=[self.album, sub_album]).exists())

    def test_someone_who_is_not_a_member_of_the_project_is_refused(self):
        # Not offered by the picker at all.
        response = self.post(self.album_steward, members=[self.album_steward, self.member, self.manager, self.stranger])

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertFalse(self.album.memberships.filter(user=self.stranger).exists())

    def test_a_project_steward_is_offered_as_steward_but_not_as_a_plain_member(self):
        # The project steward may be made a steward of the album, but a member must first be a member of the project.
        response = self.post(self.album_steward, members=[self.album_steward, self.member, self.manager, self.steward])

        self.assertContains(response, 'steward must first be a member of the project.', status_code=HTTPStatus.BAD_REQUEST)
        self.assertFalse(self.album.memberships.filter(user=self.steward).exists())

    def test_a_member_who_manages_access_only_manages_the_members(self):
        self.client.force_login(self.manager)

        self.assertContains(self.client.get(self.album_page), f'href="{self.url}?next={self.album_page}"')
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertIsNone(response.context['form'])
        self.assertNotContains(response, 'name="name"')
        self.assertContains(response, 'You need the Manage settings permission on this album to edit its details')
        self.assertFalse(response.context['access'].can_set_stewards)

    def test_the_steward_box_of_a_member_who_manages_access_looks_locked_like_the_other_boxes(self):
        # Disabled, the box keeps the dimmed look of the permissions they cannot grant instead of looking checkable.
        self.client.force_login(self.manager)

        response = self.client.get(self.url)

        steward_boxes = re.findall(r'<input type="checkbox" name="stewards"[^>]*>', response.content.decode())
        self.assertTrue(steward_boxes)
        for box in steward_boxes:
            self.assertIn('disabled', box)
            self.assertIn('disabled:opacity-50', box)

    def test_a_member_who_manages_access_changes_neither_the_details_nor_the_stewards(self):
        response = self.post(self.manager, members=[self.member, self.manager], stewards=[self.member], name='Hacked')

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, ORIGINAL_ALBUM_NAME)
        # The steward was neither removed with their chip nor replaced.
        self.assertEqual(list(self.album.stewards.all()), [self.album_steward])

    def test_old_members_link_opens_the_members_section(self):
        self.client.force_login(self.album_steward)

        response = self.client.get(reverse('manage_album_members', args=[self.album.album_id]), {'next': self.album_page})

        self.assertRedirects(response, f'{self.url}?next=%2Falbums%2F{self.album.album_id}%2F#members', fetch_redirect_response=False)


class TestSubAlbumMembersJoinParentAlbums(TestCase):
    """On the settings page of a sub-album, a project administrator adds any member of the project: they also become a member
    of the parent albums they are not a member of yet, without any permission. The others keep the rule of the parent album."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.project_steward = User.objects.create_user(username='project-steward', password=PASSWORD)
        cls.root = User.objects.create_superuser(username='root', password=PASSWORD)
        cls.parent_steward = User.objects.create_user(username='parent-steward', password=PASSWORD)
        cls.member = User.objects.create_user(username='member', password=PASSWORD)
        cls.candidate = User.objects.create_user(username='candidate', password=PASSWORD)
        cls.stranger = User.objects.create_user(username='stranger', password=PASSWORD)

        cls.project = Project.objects.create(name='Project A', ethics_number='ETH-001')
        cls.project.stewards.add(cls.project_steward)
        for user in (cls.parent_steward, cls.member, cls.candidate):
            ProjectMembership.objects.create(project=cls.project, user=user)
        cls.acquisition = Album.objects.create(name='Acquisition', category=Album.Category.ACQUISITION, project=cls.project)
        cls.algorithm = Album.objects.create(name='Algorithm', category=Album.Category.ALGO, project=cls.project, parent=cls.acquisition)
        cls.review = Album.objects.create(name='Review', category=Album.Category.HUMAN, project=cls.project, parent=cls.algorithm)
        AlbumMembership.objects.create(album=cls.acquisition, user=cls.member, can_download=True)
        # Administers Algorithm and its sub-album Review, not the project.
        cls.algorithm.stewards.add(cls.parent_steward)
        cls.review.stewards.add(cls.parent_steward)

    def url(self, album: Album) -> str:
        return reverse('edit_album', args=[album.album_id])

    def post(self, user, album: Album, **overrides):
        self.client.force_login(user)
        return self.client.post(self.url(album), album_settings_data(album, **overrides))

    def memberships(self, user) -> dict[str, set[str]]:
        rows = AlbumMembership.objects.filter(user=user).select_related('album')
        return {m.album.name: {name for name in AlbumMembership.GRANTABLE_PERMISSIONS if getattr(m, name)} for m in rows}

    def test_a_project_administrator_adds_a_member_of_the_project_who_joins_the_parent_albums(self):
        for user in (self.project_steward, self.root):
            AlbumMembership.objects.filter(user=self.candidate).delete()
            with self.subTest(user=user.username):
                response = self.post(user, self.review, members=[self.parent_steward, self.candidate], permissions={self.candidate: ['can_download']})

                self.assertEqual(response.status_code, HTTPStatus.FOUND)
                self.assertEqual(self.memberships(self.candidate), {'Review': {'can_download'}, 'Algorithm': set(), 'Acquisition': set()})

    def test_a_membership_of_a_parent_album_is_kept_as_it_is(self):
        self.post(self.project_steward, self.review, members=[self.parent_steward, self.member])

        self.assertEqual(self.memberships(self.member), {'Review': set(), 'Algorithm': set(), 'Acquisition': {'can_download'}})
        self.assertEqual(AlbumMembership.objects.filter(album=self.acquisition, user=self.member).count(), 1)

    def test_a_steward_of_a_parent_album_gets_no_membership_there(self):
        # parent-steward stewards Algorithm: only Acquisition, which they do not see, gets a membership.
        self.review.stewards.remove(self.parent_steward)

        self.post(self.project_steward, self.review, members=[self.parent_steward], stewards=[])

        self.assertEqual(self.memberships(self.parent_steward), {'Review': set(), 'Acquisition': set()})

    def test_the_member_already_there_joins_nothing(self):
        AlbumMembership.objects.create(album=self.review, user=self.candidate)

        self.post(self.project_steward, self.review, members=[self.parent_steward, self.candidate], permissions={self.candidate: ['can_export']})

        self.assertEqual(self.memberships(self.candidate), {'Review': {'can_export'}})

    def test_someone_who_is_not_a_member_of_the_project_is_still_refused(self):
        # Not offered by the picker at all.
        response = self.post(self.project_steward, self.review, members=[self.parent_steward, self.stranger])

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertNotIn(self.stranger, response.context['access'].fields['members'].queryset)
        self.assertFalse(AlbumMembership.objects.filter(user=self.stranger).exists())

    def test_an_album_steward_keeps_the_rule_of_the_parent_album(self):
        # Not offered by the picker: only the members of Algorithm are.
        response = self.post(self.parent_steward, self.review, members=[self.parent_steward, self.candidate])

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertFalse(AlbumMembership.objects.filter(user=self.candidate).exists())

    def test_the_page_offers_the_members_of_the_project_and_names_the_parent_albums(self):
        self.client.force_login(self.project_steward)

        response = self.client.get(self.url(self.review))

        self.assertIn(self.candidate, response.context['access'].fields['members'].queryset)
        self.assertContains(response, 'id="joins-parent-albums"')
        self.assertContains(response, '(Acquisition › Algorithm)')

    def test_the_page_says_it_in_french(self):
        self.client.force_login(self.project_steward)
        # LocaleMiddleware leaves French active in this thread, for the next tests.
        self.addCleanup(translation.deactivate)

        response = self.client.get(self.url(self.review), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'devient aussi membre des albums parents (Acquisition › Algorithm)')

    def test_the_page_says_nothing_more_to_an_album_steward_nor_on_a_root_album(self):
        for user, album in ((self.parent_steward, self.review), (self.project_steward, self.acquisition)):
            with self.subTest(user=user.username, album=album.name):
                self.client.force_login(user)

                response = self.client.get(self.url(album))

                self.assertNotContains(response, 'id="joins-parent-albums"')
        self.client.force_login(self.parent_steward)
        self.assertNotIn(self.candidate, self.client.get(self.url(self.review)).context['access'].fields['members'].queryset)
