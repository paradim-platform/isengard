from http import HTTPStatus

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, Project, ProjectMembership


class TestCreateProject(TestCase):
    def setUp(self):
        # Any signed-in user may create a project; the chosen steward is an ordinary user.
        self.admin = User.objects.create_superuser(username='admin', password='x')
        self.steward = User.objects.create_user(username='steward', password='x')
        self.client.force_login(self.admin)

    def test_get_renders_form(self):
        response = self.client.get(reverse('create_project'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, 'create_project.html')

    def test_post_creates_project_and_redirects(self):
        response = self.client.post(
            reverse('create_project'),
            {'name': 'New Project', 'description': 'A description', 'public': 'on', 'stewards': [self.steward.id], 'ethics_number': 'ETH-001'},
        )

        self.assertRedirects(response, reverse('list_projects'))

        project = Project.objects.get(name='New Project')
        self.assertEqual(project.description, 'A description')
        self.assertTrue(project.public)
        self.assertIn(self.steward, project.stewards.all())

    def test_post_accepts_a_2000_character_description(self):
        description = 'x' * 2000

        response = self.client.post(
            reverse('create_project'),
            {'name': 'Long Project', 'description': description, 'stewards': [self.steward.id], 'ethics_number': 'ETH-004'},
        )

        self.assertRedirects(response, reverse('list_projects'))
        self.assertEqual(Project.objects.get(name='Long Project').description, description)

    def test_post_rejects_a_description_over_2000_characters(self):
        response = self.client.post(
            reverse('create_project'),
            {'name': 'Too Long Project', 'description': 'x' * 2001, 'stewards': [self.steward.id], 'ethics_number': 'ETH-005'},
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertFalse(Project.objects.filter(name='Too Long Project').exists())

    def test_description_is_a_textarea(self):
        response = self.client.get(reverse('create_project'))

        self.assertContains(response, '<textarea name="description"')
        self.assertContains(response, 'maxlength="2000"')

    def test_post_defaults_to_private(self):
        self.client.post(
            reverse('create_project'),
            {'name': 'Private Project', 'stewards': [self.steward.id], 'ethics_number': 'ETH-002'},
        )

        project = Project.objects.get(name='Private Project')
        self.assertFalse(project.public)

    def test_post_without_name_is_rejected(self):
        response = self.client.post(reverse('create_project'), {'description': 'No name'})

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Project.objects.count(), 0)

    def test_post_with_duplicate_name_is_rejected(self):
        existing = Project.objects.create(name='Existing')
        existing.stewards.add(self.steward)

        response = self.client.post(
            reverse('create_project'),
            {'name': 'Existing', 'stewards': [self.steward.id], 'ethics_number': 'ETH-003'},
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(Project.objects.filter(name='Existing').count(), 1)

    def test_post_with_multiple_stewards(self):
        other = User.objects.create_user(username='steward2', password='x')

        self.client.post(
            reverse('create_project'),
            {'name': 'Multi', 'stewards': [self.steward.id, other.id], 'ethics_number': 'ETH-004'},
        )

        project = Project.objects.get(name='Multi')
        self.assertEqual(project.stewards.count(), 2)

    def test_creator_stewards_the_source_album(self):
        self.client.force_login(self.steward)

        self.client.post(
            reverse('create_project'),
            {'name': 'Sourced', 'stewards': [self.steward.id], 'ethics_number': 'ETH-006'},
        )

        source = Album.objects.get(project__name='Sourced')
        self.assertEqual(list(source.stewards.all()), [self.steward])
        # Already a project steward: no extra membership.
        self.assertFalse(ProjectMembership.objects.filter(project=source.project).exists())

    def test_source_album_of_public_project_is_public(self):
        self.client.post(
            reverse('create_project'),
            {'name': 'Open', 'public': 'on', 'stewards': [self.steward.id], 'ethics_number': 'ETH-008'},
        )

        self.assertTrue(Album.objects.get(project__name='Open').public)

    def test_source_album_of_private_project_is_private(self):
        self.client.post(
            reverse('create_project'),
            {'name': 'Closed', 'stewards': [self.steward.id], 'ethics_number': 'ETH-009'},
        )

        self.assertFalse(Album.objects.get(project__name='Closed').public)

    def test_creator_not_project_steward_joins_project_as_member(self):
        # The superuser creates the project for someone else: they still steward the source album,
        # and become a project member so that they stay a valid album steward and see the project.
        self.client.post(
            reverse('create_project'),
            {'name': 'Delegated', 'stewards': [self.steward.id], 'ethics_number': 'ETH-007'},
        )

        source = Album.objects.get(project__name='Delegated')
        self.assertEqual(list(source.stewards.all()), [self.admin])
        self.assertNotIn(self.admin, source.project.stewards.all())
        self.assertTrue(ProjectMembership.objects.filter(project=source.project, user=self.admin).exists())

    def test_regular_user_can_open_create_form(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('create_project'))

        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_regular_user_can_create_project(self):
        self.client.force_login(self.steward)

        response = self.client.post(
            reverse('create_project'),
            {'name': 'Regular', 'stewards': [self.steward.id], 'ethics_number': 'ETH-005'},
        )

        self.assertRedirects(response, reverse('list_projects'))
        self.assertTrue(Project.objects.filter(name='Regular').exists())

    def test_new_project_button_shown_for_regular_user(self):
        self.client.force_login(self.steward)

        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, reverse('create_project'))

    def test_new_project_button_shown_for_superuser(self):
        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, reverse('create_project'))
