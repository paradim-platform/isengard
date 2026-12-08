from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.tests.settings_data import album_settings_data

PASSWORD = 'password123'

STEWARD_USERNAME = 'steward'
MEMBER_USERNAME = 'member'
DIRECT_MEMBER_USERNAME = 'direct-member'
OUTSIDER_USERNAME = 'outsider'
SUPERUSER_USERNAME = 'admin'
ALBUM_STEWARD_USERNAME = 'album-steward'
CHILD_STEWARD_USERNAME = 'child-steward'


class AlbumVisibilityTestCase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.steward = User.objects.create_user(username=STEWARD_USERNAME, password=PASSWORD)
        self.member = User.objects.create_user(username=MEMBER_USERNAME, password=PASSWORD)
        self.direct_member = User.objects.create_user(username=DIRECT_MEMBER_USERNAME, password=PASSWORD)
        self.outsider = User.objects.create_user(username=OUTSIDER_USERNAME, password=PASSWORD)
        self.superuser = User.objects.create_superuser(username=SUPERUSER_USERNAME, password=PASSWORD)

        self.group = Group.objects.create(name='radiology-team')
        self.member.groups.add(self.group)

        self.project = Project.objects.create(name='Project A', ethics_number='ETH-001')
        self.project.stewards.add(self.steward)

        self.private_album = Album.objects.create(
            name='Private album',
            category=Album.Category.ACQUISITION,
            project=self.project,
        )
        self.public_album = Album.objects.create(
            name='Public album',
            category=Album.Category.ACQUISITION,
            project=self.project,
            public=True,
        )
        self.branch_parent = Album.objects.create(
            name='Branch parent',
            category=Album.Category.ACQUISITION,
            project=self.project,
        )
        self.branch_child = Album.objects.create(
            name='Branch child',
            category=Album.Category.HUMAN,
            project=self.project,
            parent=self.branch_parent,
        )
        self.branch_sibling = Album.objects.create(
            name='Branch sibling',
            category=Album.Category.HUMAN,
            project=self.project,
            parent=self.branch_parent,
        )
        self.direct_user_album = Album.objects.create(
            name='Direct user album',
            category=Album.Category.ALGO,
            project=self.project,
        )

        AlbumMembership.objects.create(album=self.private_album, group=self.group)
        AlbumMembership.objects.create(album=self.branch_child, group=self.group)
        AlbumMembership.objects.create(album=self.direct_user_album, user=self.direct_member)

        ProjectMembership.objects.create(project=self.project, group=self.group)
        ProjectMembership.objects.create(project=self.project, user=self.direct_member)


class TestAlbumVisibleTo(AlbumVisibilityTestCase):
    def test_group_member_sees_shared_album(self):
        self.assertIn(self.private_album, Album.objects.visible_to(self.member))

    def test_user_member_sees_shared_album(self):
        self.assertIn(self.direct_user_album, Album.objects.visible_to(self.direct_member))

    def test_outsider_does_not_see_private_album(self):
        self.assertNotIn(self.private_album, Album.objects.visible_to(self.outsider))

    def test_everyone_sees_public_album(self):
        self.assertIn(self.public_album, Album.objects.visible_to(self.outsider))

    def test_album_steward_sees_their_album_without_being_project_steward(self):
        album_steward = get_user_model().objects.create_user(username=ALBUM_STEWARD_USERNAME, password=PASSWORD)
        self.private_album.stewards.add(album_steward)

        self.assertIn(self.private_album, Album.objects.visible_to(album_steward))

    def test_steward_sees_every_album_of_their_project(self):
        self.assertIn(self.private_album, Album.objects.visible_to(self.steward))

    def test_superuser_sees_everything(self):
        self.assertIn(self.private_album, Album.objects.visible_to(self.superuser))

    def test_group_member_does_not_see_parent_of_shared_child(self):
        """Access to a child no longer extends to its parent: a member of a
        sub-album is expected to be a member of the parent already."""
        visible_albums = Album.objects.visible_to(self.member)

        self.assertIn(self.branch_child, visible_albums)
        self.assertNotIn(self.branch_parent, visible_albums)

    def test_group_member_does_not_see_sibling_of_shared_child(self):
        self.assertNotIn(self.branch_sibling, Album.objects.visible_to(self.member))

    def test_album_shared_with_two_groups_is_not_duplicated(self):
        other_group = Group.objects.create(name='other-team')
        self.member.groups.add(other_group)
        AlbumMembership.objects.create(album=self.private_album, group=other_group)

        count = Album.objects.visible_to(self.member).filter(pk=self.private_album.pk).count()

        self.assertEqual(count, 1)


class TestAlbumViewsPermissions(AlbumVisibilityTestCase):
    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertIn('login', response.url)

    def test_outsider_cannot_open_project_page(self):
        self.client.login(username=OUTSIDER_USERNAME, password=PASSWORD)

        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_member_sees_project_in_projects_list(self):
        self.client.login(username=MEMBER_USERNAME, password=PASSWORD)

        response = self.client.get(reverse('list_projects'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertContains(response, 'Project A')

    def test_outsider_gets_404_on_private_album_studies(self):
        self.client.login(username=OUTSIDER_USERNAME, password=PASSWORD)

        response = self.client.get(reverse('album_studies', args=[self.private_album.album_id]))

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_group_member_does_not_see_parent_of_shared_child(self):
        """Access to a child no longer extends to its parent: a member of a
        sub-album is expected to be a member of the parent already."""
        visible_albums = Album.objects.visible_to(self.member)

        self.assertIn(self.branch_child, visible_albums)
        self.assertNotIn(self.branch_parent, visible_albums)

    def test_revoking_parent_membership_cascades_to_subalbums(self):
        AlbumMembership.objects.create(album=self.branch_parent, group=self.group)
        parent_membership = AlbumMembership.objects.get(album=self.branch_parent, group=self.group)
        self.client.login(username='steward', password=PASSWORD)

        # The trash of the group's row of the access table: the group is no longer kept.
        groups = self.branch_parent.memberships.filter(group__isnull=False).exclude(pk=parent_membership.pk)
        response = self.client.post(reverse('edit_album', args=[self.branch_parent.album_id]), album_settings_data(self.branch_parent, groups=groups))

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertFalse(AlbumMembership.objects.filter(album=self.branch_child, group=self.group).exists())


class TestAlbumListEditButton(AlbumVisibilityTestCase):
    """The edit pencil only shows for the album's admins.

    The `edit_album` view stays the real barrier (403): this checks that the page
    doesn't offer a link that would fail.
    """

    def setUp(self):
        super().setUp()
        self.url = reverse('list_project_albums', args=[self.project.id])
        self.private_album_edit_url = reverse('edit_album', args=[self.private_album.album_id])
        self.public_album_edit_url = reverse('edit_album', args=[self.public_album.album_id])

    def test_project_steward_sees_edit_button_on_every_album(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.url)

        self.assertContains(response, self.private_album_edit_url)
        self.assertContains(response, self.public_album_edit_url)

    def test_read_only_member_sees_the_album(self):
        self.client.force_login(self.member)

        response = self.client.get(self.url)

        self.assertContains(response, self.private_album.name)

    def test_read_only_member_does_not_see_edit_button(self):
        self.client.force_login(self.member)

        response = self.client.get(self.url)

        self.assertNotContains(response, self.private_album_edit_url)

    def test_public_album_does_not_expose_edit_button_to_non_admin(self):
        self.client.force_login(self.member)

        response = self.client.get(self.url)

        self.assertContains(response, self.public_album.name)
        self.assertNotContains(response, self.public_album_edit_url)

    def test_album_steward_sees_edit_button_only_on_their_own_album(self):
        album_steward = get_user_model().objects.create_user(username=ALBUM_STEWARD_USERNAME, password=PASSWORD)
        self.private_album.stewards.add(album_steward)
        ProjectMembership.objects.create(project=self.project, user=album_steward)
        self.client.force_login(album_steward)

        response = self.client.get(self.url)

        self.assertContains(response, self.private_album_edit_url)
        self.assertNotContains(response, self.public_album_edit_url)

    def test_superuser_sees_edit_button(self):
        self.client.force_login(self.superuser)

        response = self.client.get(self.url)

        self.assertContains(response, self.private_album_edit_url)
