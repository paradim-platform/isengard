"""The members chips field of the settings pages is the stewards' picker: same labels, same order, same Tom Select.

Groups are not offered for now: a member is a user.
"""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.albums.forms.access import AlbumAccessForm, ProjectAccessForm
from apps.albums.forms.fields import user_label
from apps.albums.forms.project import ProjectForm
from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.tests.settings_data import project_settings_data

User = get_user_model()


class TestUserPicker(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.zoe = User.objects.create_user(username='a_zoe', password='x', first_name='Zoé', last_name='Martin', email='zoe@example.com')
        cls.bob = User.objects.create_user(username='z_bob', password='x', first_name='Bob', last_name='Nguyen')

        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=cls.project)

    def setUp(self):
        self.client.force_login(self.steward)

    def test_user_label_shows_the_name_and_the_email(self):
        self.assertEqual(user_label(self.zoe), 'Zoé Martin - zoe@example.com')
        self.assertEqual(user_label(self.bob), 'Bob Nguyen')
        self.assertEqual(user_label(self.steward), 'steward')

    def test_members_field_matches_the_stewards_field(self):
        steward_field = ProjectForm(instance=self.project).fields['stewards']
        members_field = ProjectAccessForm(project=self.project).fields['members']

        self.assertEqual([label for _, label in members_field.choices], [label for _, label in steward_field.choices])
        self.assertIn('data-user-picker', members_field.widget.attrs)
        self.assertIn('data-user-picker', steward_field.widget.attrs)

    def test_members_are_ordered_by_name(self):
        users = list(ProjectAccessForm(project=self.project).fields['members'].queryset)

        self.assertLess(users.index(self.bob), users.index(self.zoe))

    def test_settings_page_loads_the_picker_once(self):
        response = self.client.get(reverse('edit_project', args=[self.project.id]))

        self.assertContains(response, 'vendor/tom-select-2.4.3.complete.min.js', count=1)
        self.assertContains(response, '<select name="members"', count=1)
        self.assertNotContains(response, '<select name="stewards"')

    def test_the_typed_search_is_cleared_once_a_user_is_picked(self):
        # Tom Select keeps it by default: after picking a member, the field still read what was typed to find them.
        for url in (reverse('edit_project', args=[self.project.id]), reverse('edit_album', args=[self.album.album_id])):
            with self.subTest(url=url):
                content = self.client.get(url).content.decode()
                picker = content[content.index('new TomSelect(select') :]
                picker = picker[: picker.index('</script>')]
                self.assertIn("onItemAdd: function () {\n                    this.setTextboxValue('');", picker)
                self.assertIn('this.refreshOptions(false);', picker)

    def test_album_picker_offers_the_project_members_and_stewards_only(self):
        ProjectMembership.objects.create(project=self.project, user=self.zoe)
        AlbumMembership.objects.create(album=self.album, user=self.steward)

        response = self.client.get(reverse('edit_album', args=[self.album.album_id]))

        self.assertContains(response, 'vendor/tom-select-2.4.3.complete.min.js', count=1)
        self.assertCountEqual(response.context['access'].fields['members'].queryset, [self.steward, self.zoe])
        self.assertContains(response, 'Zoé Martin - zoe@example.com')


class TestNoGroups(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=cls.project)
        cls.group = Group.objects.create(name='Radiology')

    def setUp(self):
        self.client.force_login(self.steward)

    def test_access_forms_only_offer_users(self):
        self.assertNotIn('group', ProjectAccessForm(project=self.project).fields)
        self.assertNotIn('group', AlbumAccessForm(album=self.album, is_admin=True, grantable=frozenset()).fields)

    def test_pages_have_no_group_choice(self):
        for url in (reverse('edit_project', args=[self.project.id]), reverse('edit_album', args=[self.album.album_id])):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertNotContains(response, 'name="group"')
                self.assertNotContains(response, 'name="groups"')

    def test_a_group_cannot_be_added(self):
        response = self.client.post(reverse('edit_project', args=[self.project.id]), project_settings_data(self.project, groups=[self.group.pk]))

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertFalse(self.project.memberships.filter(group=self.group).exists())

    def test_a_group_membership_created_before_is_still_listed_as_a_group(self):
        ProjectMembership.objects.create(project=self.project, group=self.group)

        response = self.client.get(reverse('edit_project', args=[self.project.id]))

        self.assertContains(response, 'Radiology')
        self.assertContains(response, '<span class="kind-badge ml-2">Group</span>', html=True)

    def test_a_group_membership_created_before_is_kept_on_save(self):
        membership = ProjectMembership.objects.create(project=self.project, group=self.group)

        self.client.post(reverse('edit_project', args=[self.project.id]), project_settings_data(self.project))

        self.assertTrue(ProjectMembership.objects.filter(pk=membership.pk).exists())
