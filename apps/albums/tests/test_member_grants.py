"""SEC-17 (#124): a member who manages access can only grant the permissions they hold themselves."""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.access import grantable_permissions
from apps.albums.tests.settings_data import album_settings_data

User = get_user_model()


class MemberGrantsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.manager = User.objects.create_user(username='manager', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.candidate = User.objects.create_user(username='candidate', password='x')

        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        for user in (cls.manager, cls.member, cls.candidate):
            ProjectMembership.objects.create(project=cls.project, user=user)

        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=cls.project)
        cls.manager_membership = AlbumMembership.objects.create(
            album=cls.album,
            user=cls.manager,
            can_manage_members=True,
            can_upload=True,
        )
        cls.member_membership = AlbumMembership.objects.create(album=cls.album, user=cls.member, can_download=True)

        # The members and their permissions are the access table of the album's settings page.
        cls.settings_url = reverse('edit_album', args=[cls.album.album_id])

    def post(self, user, **overrides):
        self.client.force_login(user)
        return self.client.post(self.settings_url, album_settings_data(self.album, **overrides))


class TestGrantablePermissions(MemberGrantsTestCase):
    async def test_admin_can_grant_every_permission(self):
        self.assertEqual(await grantable_permissions(self.steward, self.album), set(AlbumMembership.GRANTABLE_PERMISSIONS))

    async def test_member_can_grant_only_the_permissions_they_hold(self):
        self.assertEqual(await grantable_permissions(self.manager, self.album), {'can_manage_members', 'can_upload'})

    async def test_permissions_held_through_a_group_count(self):
        group = await Group.objects.acreate(name='downloaders')
        await self.manager.groups.aadd(group)
        await AlbumMembership.objects.acreate(album=self.album, group=group, can_download=True)

        self.assertEqual(
            await grantable_permissions(self.manager, self.album),
            {'can_manage_members', 'can_upload', 'can_download', 'can_access_metadata'},
        )


class TestAddMemberWeb(MemberGrantsTestCase):
    def members_with(self, *users):
        return [self.manager, self.member, *users]

    def test_manager_cannot_grant_a_permission_they_do_not_hold(self):
        self.post(self.manager, members=self.members_with(self.candidate), permissions={self.candidate: ['can_upload', 'can_download']})

        membership = AlbumMembership.objects.get(album=self.album, user=self.candidate)
        self.assertTrue(membership.can_upload)
        self.assertFalse(membership.can_download)

    def test_table_disables_the_permissions_the_manager_does_not_hold(self):
        self.client.force_login(self.manager)

        rows = self.client.get(self.settings_url).context['rows']

        grantable = {perm['name']: perm['grantable'] for perm in rows[0]['perms']}
        self.assertTrue(grantable['can_upload'])
        self.assertFalse(grantable['can_download'])
        self.assertFalse(grantable['can_create_token'])

    def test_admin_can_grant_any_permission(self):
        self.post(self.steward, members=self.members_with(self.candidate), permissions={self.candidate: ['can_download', 'can_create_token']})

        membership = AlbumMembership.objects.get(album=self.album, user=self.candidate)
        self.assertTrue(membership.can_download)
        self.assertTrue(membership.can_create_token)


class TestUpdateMemberWeb(MemberGrantsTestCase):
    def test_manager_cannot_grant_themselves_new_permissions(self):
        response = self.post(self.manager, permissions={self.manager: ['can_manage_members', 'can_upload', 'can_download', 'can_create_token']})

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.manager_membership.refresh_from_db()
        self.assertFalse(self.manager_membership.can_download)
        self.assertFalse(self.manager_membership.can_create_token)

    def test_manager_does_not_revoke_permissions_they_do_not_hold(self):
        self.post(self.manager, permissions={self.member: ['can_upload']})

        self.member_membership.refresh_from_db()
        self.assertTrue(self.member_membership.can_upload)
        self.assertTrue(self.member_membership.can_download)

    def test_admin_can_set_any_permission(self):
        self.post(self.steward, permissions={self.member: ['can_create_token']})

        self.member_membership.refresh_from_db()
        self.assertTrue(self.member_membership.can_create_token)
        self.assertFalse(self.member_membership.can_download)
