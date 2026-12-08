from http import HTTPStatus

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.tests.settings_data import project_settings_data


class TestProjects(TestCase):
    @classmethod
    def setUpTestData(cls):

        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.selected_project = Project.objects.create(name='Selected Project')
        cls.selected_project.stewards.add(cls.steward)
        cls.other_project = Project.objects.create(name='Other Project')
        cls.other_project.stewards.add(cls.steward)
        cls.first_parent_album = Album.objects.create(
            name='Parent Album 1',
            project=cls.selected_project,
        )
        cls.second_parent_album = Album.objects.create(
            name='Parent Album 2',
            project=cls.selected_project,
        )

        Album.objects.create(
            name='Sub Album 1',
            parent=cls.first_parent_album,
            project=cls.selected_project,
        )
        Album.objects.create(
            name='Sub Album 2',
            parent=cls.first_parent_album,
            project=cls.selected_project,
        )
        Album.objects.create(
            name='Sub Album 3',
            parent=cls.second_parent_album,
            project=cls.selected_project,
        )

        Album.objects.create(
            name='Other Project Album',
            project=cls.other_project,
        )

    def setUp(self):
        self.client.force_login(self.steward)

    def test_album_can_belong_to_only_one_project(self):
        first_project = Project.objects.create(name='Project A')
        first_project.stewards.add(self.steward)
        second_project = Project.objects.create(name='Project B')
        second_project.stewards.add(self.steward)
        album = Album.objects.create(
            name='Movable Album',
            project=first_project,
        )

        album.project = second_project
        album.save()
        album.refresh_from_db()

        self.assertEqual(album.project, second_project)
        self.assertEqual(first_project.albums.count(), 0)
        self.assertEqual(second_project.albums.count(), 1)

    def test_project_can_have_multiple_parent_albums_with_sub_albums(self):
        parent_albums = Album.objects.filter(project=self.selected_project, parent__isnull=True).order_by('name')

        self.assertEqual(parent_albums.count(), 2)
        self.assertEqual(self.first_parent_album.album_set.count(), 2)
        self.assertEqual(self.second_parent_album.album_set.count(), 1)

    def test_list_project_albums_returns_404_for_unknown_project(self):
        url = reverse('list_project_albums', args=[999])

        response = self.client.get(url)

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_search_filters_projects_by_name(self):
        self.client.force_login(self.steward)
        response = self.client.get(reverse('list_projects'), {'search': 'Selected'})

        self.assertEqual(response.status_code, HTTPStatus.OK)
        names = [p.name for p in response.context['projects']]
        self.assertEqual(names, ['Selected Project'])

    def test_visibility_filter_returns_only_public(self):
        self.client.force_login(self.steward)
        public_project = Project.objects.create(name='Public One', public=True)
        public_project.stewards.add(self.steward)

        response = self.client.get(reverse('list_projects'), {'visibility': 'public'})

        projects = list(response.context['projects'])
        self.assertEqual(projects, [public_project])

    def test_sort_by_albums_descending(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('list_projects'), {'sort': '-albums'})

        projects = list(response.context['projects'])
        self.assertEqual(projects, [self.selected_project, self.other_project])

    def test_admin_column_shows_album_stewards(self):
        """The Admin column lists each album's stewards (= admins): an album may
        have several, a steward without an email is not dropped, and an album
        without any steward shows "none"."""
        proj_steward = User.objects.create_user(username='proj_steward', password='x', email='steward@example.com')
        admin_a = User.objects.create_user(
            username='admin_a',
            password='x',
            email='a@example.com',
            first_name='Alice',
            last_name='Martin',
        )
        admin_b = User.objects.create_user(username='bob', password='x', first_name='Bob', last_name='Nguyen')
        project = Project.objects.create(name='Admin Column Project')
        project.stewards.add(proj_steward)

        multi = Album.objects.create(name='Multi Steward Album', project=project)
        multi.stewards.add(admin_a, admin_b)
        Album.objects.create(name='No Steward Album', project=project)

        self.client.force_login(proj_steward)
        response = self.client.get(reverse('list_project_albums', args=[project.id]))

        stewards_by_album = {album.name: list(album.stewards.all()) for album in response.context['albums']}
        self.assertEqual(stewards_by_album['Multi Steward Album'], [admin_a, admin_b])
        self.assertEqual(stewards_by_album['No Steward Album'], [])

        self.assertContains(response, 'Alice Martin')
        self.assertContains(response, '&lt;a@example.com&gt;')
        self.assertContains(response, 'Bob Nguyen')


class TestAdminColumnVisibility(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.album_admin = User.objects.create_user(
            username='viewer_admin',
            password='x',
            email='va@example.com',
            first_name='Val',
            last_name='Doe',
        )
        cls.project = Project.objects.create(name='Public Admin Project', public=True)
        cls.album = Album.objects.create(name='Public Album', project=cls.project, public=True)
        cls.album.stewards.add(cls.album_admin)

        cls.group = Group.objects.create(name='viewer-team')
        ProjectMembership.objects.create(project=cls.project, group=cls.group)
        AlbumMembership.objects.create(album=cls.album, group=cls.group)

    def _assert_sees_admin_column(self, viewer):
        self.client.force_login(viewer)

        response = self.client.get(reverse('list_project_albums', args=[self.project.id]))

        # The header is a sort link (see the sortable_th tag).
        self.assertContains(response, 'sort=admin')
        stewards_by_album = {album.name: list(album.stewards.all()) for album in response.context['albums']}
        self.assertEqual(stewards_by_album['Public Album'], [self.album_admin])
        self.assertContains(response, 'Val Doe')
        self.assertContains(response, '&lt;va@example.com&gt;')

    def test_outsider_sees_admin_column(self):
        """An authenticated user with no tie to the project, who reaches the page
        only because the project and the album are public."""
        outsider = User.objects.create_user(username='outsider', password='x')

        self._assert_sees_admin_column(outsider)

    def test_project_member_sees_admin_column(self):
        project_member = User.objects.create_user(username='project_member', password='x')
        ProjectMembership.objects.create(project=self.project, user=project_member)

        self._assert_sees_admin_column(project_member)

    def test_group_member_sees_admin_column(self):
        group_member = User.objects.create_user(username='group_member', password='x')
        group_member.groups.add(self.group)

        self._assert_sees_admin_column(group_member)

    def test_album_member_sees_admin_column(self):
        album_member = User.objects.create_user(username='album_member', password='x')
        ProjectMembership.objects.create(project=self.project, user=album_member)
        AlbumMembership.objects.create(album=self.album, user=album_member)

        self._assert_sees_admin_column(album_member)

    def test_album_steward_sees_admin_column(self):
        self._assert_sees_admin_column(self.album_admin)

    def test_project_steward_sees_admin_column(self):
        project_steward = User.objects.create_user(username='viewer_project_steward', password='x')
        self.project.stewards.add(project_steward)

        self._assert_sees_admin_column(project_steward)

    def test_superuser_sees_admin_column(self):
        superuser = User.objects.create_superuser(username='viewer_superuser', password='x')

        self._assert_sees_admin_column(superuser)


class TestEditProjectAccess(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.superuser = User.objects.create_superuser(username='admin', password='x')

        cls.project = Project.objects.create(name='Stewarded Project', public=True)
        cls.project.stewards.add(cls.steward)
        cls.edit_url = reverse('edit_project', args=[cls.project.id])

    def _project_list_as(self, user):
        self.client.force_login(user)
        response = self.client.get(reverse('list_projects'))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        return response

    def test_steward_sees_edit_button(self):
        self.assertContains(self._project_list_as(self.steward), self.edit_url)

    def test_superuser_sees_edit_button(self):
        self.assertContains(self._project_list_as(self.superuser), self.edit_url)

    def test_simple_member_does_not_see_edit_button(self):
        self.assertNotContains(self._project_list_as(self.member), self.edit_url)

    def test_steward_can_open_edit_page(self):
        self.client.force_login(self.steward)

        self.assertEqual(self.client.get(self.edit_url).status_code, HTTPStatus.OK)

    def test_superuser_can_open_edit_page(self):
        self.client.force_login(self.superuser)

        self.assertEqual(self.client.get(self.edit_url).status_code, HTTPStatus.OK)

    def test_non_admin_cannot_open_edit_page(self):
        self.client.force_login(self.member)

        self.assertEqual(self.client.get(self.edit_url).status_code, HTTPStatus.FORBIDDEN)

    def test_non_admin_cannot_post_edit(self):
        self.client.force_login(self.member)

        response = self.client.post(self.edit_url, {'name': 'Hacked', 'description': ''})

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, 'Stewarded Project')


class TestEditProjectReturnPage(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.member = User.objects.create_user(username='member', password='x')

        cls.project = Project.objects.create(name='Stewarded Project', public=True)
        cls.project.stewards.add(cls.steward)
        cls.edit_url = reverse('edit_project', args=[cls.project.id])
        cls.project_page = reverse('list_project_albums', args=[cls.project.id])

    def payload(self, **overrides):
        return {'name': 'Renamed Project', 'description': '', 'public': 'on', 'members': [self.steward.pk], 'stewards': [self.steward.pk], 'ethics_number': '', **overrides}

    def test_project_page_links_to_edit_and_back_for_a_steward(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.project_page)

        self.assertContains(response, f'href="{self.edit_url}?next={self.project_page}"')

    def test_project_page_locks_the_edit_button_for_a_member(self):
        self.client.force_login(self.member)

        response = self.client.get(self.project_page)

        self.assertNotContains(response, f'href="{self.edit_url}')
        self.assertContains(response, 'Only project stewards can edit this project')

    def test_post_redirects_to_next(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.edit_url, self.payload(next=self.project_page))

        self.assertRedirects(response, self.project_page)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, 'Renamed Project')

    def test_post_without_next_redirects_to_the_project_list(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.edit_url, self.payload())

        self.assertRedirects(response, reverse('list_projects'))

    def test_form_keeps_next_and_cancels_to_it(self):
        self.client.force_login(self.steward)

        response = self.client.get(self.edit_url, {'next': self.project_page})

        self.assertContains(response, f'<input type="hidden" name="next" value="{self.project_page}">', html=True)
        self.assertContains(response, f'href="{self.project_page}"')

    def test_external_next_is_ignored(self):
        self.client.force_login(self.steward)

        response = self.client.post(self.edit_url, self.payload(next='https://evil.example/'))

        self.assertRedirects(response, reverse('list_projects'))


class TestProjectSettingsPage(TestCase):
    """The details and the access table of a project (stewards and members) are one form of ``edit_project``."""

    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.newcomer = User.objects.create_user(username='newcomer', password='x')
        cls.member = User.objects.create_user(username='member', password='x')

        cls.project = Project.objects.create(name='Settings Project')
        cls.project.stewards.add(cls.steward)
        cls.membership = ProjectMembership.objects.create(project=cls.project, user=cls.member)

        cls.project_page = reverse('list_project_albums', args=[cls.project.id])
        cls.settings_url = reverse('edit_project', args=[cls.project.id])

    def setUp(self):
        self.client.force_login(self.steward)

    def post(self, **overrides):
        return self.client.post(f'{self.settings_url}?next={self.project_page}', project_settings_data(self.project, **overrides))

    def test_project_page_has_one_settings_button(self):
        response = self.client.get(self.project_page)

        self.assertContains(response, f'href="{self.settings_url}?next={self.project_page}"')
        self.assertNotContains(response, reverse('manage_project_members', args=[self.project.id]))

    def test_the_table_has_a_row_per_person_with_the_steward_flag(self):
        response = self.client.get(self.settings_url, {'next': self.project_page})

        self.assertTemplateUsed(response, 'edit_project.html')
        self.assertNotIn('stewards', response.context['form'].fields)
        self.assertEqual([(row['label'], row['is_steward']) for row in response.context['rows']], [('member', False), ('steward', True)])
        self.assertContains(response, 'id="members"')

    def test_adding_a_chip_adds_a_member(self):
        response = self.post(members=[self.steward, self.member, self.newcomer])

        self.assertRedirects(response, self.project_page, fetch_redirect_response=False)
        self.assertTrue(self.project.memberships.filter(user=self.newcomer).exists())

    def test_checking_steward_makes_a_member_steward(self):
        self.post(stewards=[self.steward, self.member])

        self.assertCountEqual(self.project.stewards.all(), [self.steward, self.member])

    def test_the_trash_removes_the_member_and_their_album_access(self):
        album = Album.objects.create(name='Album', project=self.project)
        AlbumMembership.objects.create(album=album, user=self.member)

        self.post(members=[self.steward])

        self.assertFalse(ProjectMembership.objects.filter(pk=self.membership.pk).exists())
        self.assertFalse(AlbumMembership.objects.filter(album=album, user=self.member).exists())

    def test_a_project_keeps_at_least_one_steward(self):
        response = self.post(stewards=[])

        self.assertContains(response, 'A project needs at least one steward.', status_code=HTTPStatus.BAD_REQUEST)
        self.assertEqual(list(self.project.stewards.all()), [self.steward])

    def test_old_members_link_opens_the_members_section(self):
        response = self.client.get(reverse('manage_project_members', args=[self.project.id]), {'next': self.project_page})

        self.assertRedirects(response, f'{self.settings_url}?next=%2Fprojects%2F{self.project.id}%2F#members', fetch_redirect_response=False)

    def test_an_external_next_is_not_followed(self):
        response = self.client.get(reverse('manage_project_members', args=[self.project.id]), {'next': 'https://evil.example/'})

        self.assertRedirects(response, f'{self.settings_url}?next=%2Fprojects%2F#members', fetch_redirect_response=False)
