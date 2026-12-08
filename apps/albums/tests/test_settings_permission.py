"""The Manage settings permission of an album (``can_manage_settings``): its holder edits the details of the album on its
settings page and through ``PATCH /api/v1/albums/{id}/``, without managing its members nor its stewards."""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.models.user_token import UserToken
from apps.albums.tests.settings_data import album_settings_data

User = get_user_model()

SETTINGS = AlbumMembership.Permissions.CAN_MANAGE_SETTINGS
MEMBERS = AlbumMembership.Permissions.CAN_MANAGE_MEMBERS


class SettingsPermissionTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Project A', ethics_number='ETH-001')
        cls.album = Album.objects.create(name='Original', description='Before', category=Album.Category.ACQUISITION, project=cls.project)
        Album.objects.create(name='Taken', category=Album.Category.ACQUISITION, project=cls.project)

        cls.album_steward = User.objects.create_user(username='album-steward', password='x')
        cls.editor = User.objects.create_user(username='editor', password='x')
        cls.manager = User.objects.create_user(username='manager', password='x')
        cls.both = User.objects.create_user(username='both', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.candidate = User.objects.create_user(username='candidate', password='x')
        cls.album.stewards.add(cls.album_steward)
        for user in (cls.album_steward, cls.editor, cls.manager, cls.both, cls.member, cls.candidate):
            ProjectMembership.objects.create(project=cls.project, user=user)
        AlbumMembership.objects.create(album=cls.album, user=cls.editor, can_manage_settings=True, can_download=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.manager, can_manage_members=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.both, can_manage_settings=True, can_manage_members=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.member, can_upload=True)

        cls.url = reverse('edit_album', args=[cls.album.album_id])
        cls.album_page = reverse('album_studies', args=[cls.album.album_id])

    def post(self, user, **overrides):
        self.client.force_login(user)
        return self.client.post(f'{self.url}?next={self.album_page}', album_settings_data(self.album, **overrides))

    def memberships(self) -> dict[str, set[str]]:
        return {
            membership.user.username: {name for name in AlbumMembership.GRANTABLE_PERMISSIONS if getattr(membership, name)}
            for membership in self.album.memberships.select_related('user')
        }


class TestSettingsPage(SettingsPermissionTestCase):
    def test_the_holder_gets_the_details_without_the_access_table(self):
        self.client.force_login(self.editor)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.context['form'].instance, self.album)
        self.assertIsNone(response.context['access'])
        self.assertContains(response, 'name="name"')
        self.assertNotContains(response, 'name="members"')
        self.assertNotContains(response, 'name="stewards"')
        self.assertContains(response, 'You need the Manage members permission on this album to manage its members')
        # The keywords picker (keyword_picker.js) is built on Tom Select, loaded without the access table too.
        self.assertContains(response, 'tom-select-')

    def test_the_holder_saves_the_details(self):
        response = self.post(self.editor, name='Renamed', description='After', category=Album.Category.HUMAN, keywords='CT, lung', license='CC0')

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        self.album.refresh_from_db()
        self.assertEqual((self.album.name, self.album.description, self.album.category, self.album.license), ('Renamed', 'After', Album.Category.HUMAN, 'CC0'))
        self.assertCountEqual(self.album.keywords.values_list('name', flat=True), ['CT', 'lung'])

    def test_the_holder_changes_neither_the_members_nor_the_stewards(self):
        before = self.memberships()

        response = self.post(
            self.editor,
            members=[self.editor, self.candidate],
            stewards=[self.editor],
            permissions={self.editor: list(AlbumMembership.GRANTABLE_PERMISSIONS), self.candidate: ['can_download']},
            name='Renamed',
        )

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        self.assertEqual(self.memberships(), before)
        self.assertEqual(list(self.album.stewards.all()), [self.album_steward])
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, 'Renamed')

    def test_an_invalid_detail_answers_400(self):
        response = self.post(self.editor, name='Taken')

        self.assertContains(response, 'An album with this name already exists in this project.', status_code=HTTPStatus.BAD_REQUEST)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, 'Original')

    def test_a_member_managing_the_members_only_does_not_edit_the_details(self):
        self.client.force_login(self.manager)

        response = self.client.get(self.url)

        self.assertIsNone(response.context['form'])
        self.assertIsNotNone(response.context['access'])
        self.assertContains(response, 'You need the Manage settings permission on this album to edit its details')

        response = self.post(self.manager, name='Hacked')

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, 'Original')

    def test_a_member_holding_both_edits_the_details_and_the_members(self):
        members = [self.editor, self.manager, self.both, self.member, self.candidate]

        response = self.post(self.both, name='Renamed', members=members, permissions={self.candidate: ['can_manage_settings']})

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, 'Renamed')
        self.assertEqual(self.memberships()['candidate'], {'can_manage_settings'})

    def test_a_member_holding_neither_is_refused(self):
        self.client.force_login(self.member)

        self.assertEqual(self.client.get(self.url).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.post(self.member, name='Hacked').status_code, HTTPStatus.FORBIDDEN)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, 'Original')

    def test_a_group_membership_grants_it(self):
        team = Group.objects.create(name='team')
        self.member.groups.add(team)
        AlbumMembership.objects.create(album=self.album, group=team, can_manage_settings=True)

        response = self.post(self.member, name='By the team')

        self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
        self.album.refresh_from_db()
        self.assertEqual(self.album.name, 'By the team')

    def test_the_holder_neither_deletes_nor_freezes_the_album(self):
        self.client.force_login(self.editor)

        self.assertEqual(self.client.post(reverse('delete_album', args=[self.album.album_id])).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.client.get(reverse('freeze_album', args=[self.album.album_id])).status_code, HTTPStatus.FORBIDDEN)
        self.assertTrue(Album.objects.filter(pk=self.album.pk).exists())


class TestLockedAlbums(SettingsPermissionTestCase):
    def test_the_holder_keeps_the_category_of_a_frozen_album_or_a_folder(self):
        for category, frozen_at in ((Album.Category.SNAPSHOT, timezone.now()), (Album.Category.FOLDER, None)):
            with self.subTest(category=category):
                Album.objects.filter(pk=self.album.pk).update(category=category, frozen_at=frozen_at)
                self.album.refresh_from_db()

                response = self.post(self.editor, category=Album.Category.HUMAN, description='Page')
                self.assertRedirects(response, self.album_page, fetch_redirect_response=False)
                token = UserToken.create_token(self.editor, name=f'{category} token')[1]
                response = self.client.patch(
                    f'/api/v1/albums/{self.album.album_id}/', {'category': 'human', 'description': 'API'}, content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {token}'
                )
                self.assertEqual(response.status_code, HTTPStatus.OK)

                self.album.refresh_from_db()
                self.assertEqual((self.album.category, self.album.description), (category, 'API'))


class TestGrantingIt(SettingsPermissionTestCase):
    def test_it_is_a_column_of_the_access_table(self):
        self.client.force_login(self.album_steward)

        response = self.client.get(self.url)

        self.assertIn('Manage settings', [str(label) for label in response.context['permission_labels']])
        rows = {row['label']: row for row in response.context['rows']}
        self.assertEqual([perm['name'] for perm in rows['editor']['perms'] if perm['checked']], ['can_download', 'can_manage_settings'])

    def test_an_administrator_grants_and_revokes_it(self):
        self.post(self.album_steward, permissions={self.member: ['can_upload', 'can_manage_settings'], self.editor: ['can_download']})

        self.assertEqual(self.memberships()['member'], {'can_upload', 'can_manage_settings'})
        self.assertEqual(self.memberships()['editor'], {'can_download'})

    def test_a_member_managing_the_members_without_it_cannot_grant_it(self):
        self.client.force_login(self.manager)
        cell = next(perm for perm in self.client.get(self.url).context['rows'][0]['perms'] if perm['name'] == SETTINGS)
        self.assertFalse(cell['grantable'])

        self.post(self.manager, permissions={self.member: ['can_upload', 'can_manage_settings'], self.editor: ['can_download']})

        self.assertEqual(self.memberships()['member'], {'can_upload'})
        # Nor revoke it.
        self.assertEqual(self.memberships()['editor'], {'can_download', 'can_manage_settings'})


class TestSettingsButtons(SettingsPermissionTestCase):
    def test_the_album_page_opens_the_settings_to_the_holder(self):
        for user in (self.editor, self.manager, self.album_steward):
            with self.subTest(user=user.username):
                self.client.force_login(user)

                self.assertContains(self.client.get(self.album_page), f'href="{self.url}?next={self.album_page}"')

    def test_the_album_page_locks_the_settings_to_a_member_holding_neither(self):
        self.client.force_login(self.member)

        response = self.client.get(self.album_page)

        self.assertNotContains(response, f'href="{self.url}')
        self.assertContains(response, 'You need the Manage settings or Manage members permission on this album')

    def test_the_album_list_pencil_opens_the_settings_but_the_trash_stays_locked(self):
        delete_url = reverse('delete_album', args=[self.album.album_id])
        list_url = reverse('list_project_albums', args=[self.project.id])
        for user, opens in ((self.editor, True), (self.manager, True), (self.member, False)):
            with self.subTest(user=user.username):
                self.client.force_login(user)

                response = self.client.get(list_url)

                if opens:
                    self.assertContains(response, f'href="{self.url}"')
                else:
                    self.assertNotContains(response, f'href="{self.url}"')
                self.assertNotContains(response, f'formaction="{delete_url}"')

        self.client.force_login(self.album_steward)
        response = self.client.get(list_url)
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, f'formaction="{delete_url}"')


class TestApiUpdate(SettingsPermissionTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.raw = {user.username: UserToken.create_token(user, name=f'{user.username} token')[1] for user in (cls.editor, cls.manager, cls.member, cls.album_steward)}

    def patch(self, username: str, **payload):
        return self.client.patch(f'/api/v1/albums/{self.album.album_id}/', payload, content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {self.raw[username]}')

    def test_the_holder_changes_the_details(self):
        response = self.patch('editor', description='By the editor', keywords=['CT'])

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()['description'], 'By the editor')
        self.album.refresh_from_db()
        self.assertEqual(self.album.description, 'By the editor')

    def test_an_administrator_still_changes_them(self):
        self.assertEqual(self.patch('album-steward', description='By the steward').status_code, HTTPStatus.OK)

    def test_a_member_without_it_is_refused(self):
        for username in ('manager', 'member'):
            with self.subTest(username=username):
                self.assertEqual(self.patch(username, description='Changed').status_code, HTTPStatus.FORBIDDEN)
        self.album.refresh_from_db()
        self.assertEqual(self.album.description, 'Before')

    def test_the_album_list_filters_on_it(self):
        for username, expected in (('editor', [self.album.album_id]), ('manager', [])):
            with self.subTest(username=username):
                response = self.client.get('/api/v1/albums/', {'permission': 'can_manage_settings'}, HTTP_AUTHORIZATION=f'Bearer {self.raw[username]}')

                self.assertEqual(response.status_code, HTTPStatus.OK)
                self.assertEqual([album['album_id'] for album in response.json()['items']], expected)
