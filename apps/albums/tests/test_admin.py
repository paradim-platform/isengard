"""ADM-01: the Django admin works on tables of real size (query budgets, no form listing a whole table) and acts through
the services of the application (deletion, revocation)."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, FavoriteAlbum, Project, ProjectMembership, Token, UploadJob, UserToken
from apps.core.models import Series, Study

User = get_user_model()

# The queries of a list page of the admin, whatever its number of rows (session, user, counts, rows, filters, prefetches).
QUERY_BUDGET = 10
ROWS = 55


class AdminTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser('root', 'root@example.com', 'pw')
        cls.users = User.objects.bulk_create([User(username=f'user{i:02d}', email=f'user{i:02d}@example.com') for i in range(ROWS)])
        cls.group = Group.objects.create(name='readers')
        cls.group.user_set.add(*cls.users[:10])
        cls.projects = [Project.objects.create(name=f'Project {i:02d}') for i in range(3)]
        for project in cls.projects:
            project.stewards.add(*cls.users[:3])
        cls.study = Study.objects.create(orthanc_id='adm-st', uid='5.1', patient_id='PATIENT-42')
        cls.series = Series.objects.bulk_create([Series(orthanc_id=f'adm-se{i}', uid=f'5.1.{i}', modality='CT', study=cls.study) for i in range(ROWS)])
        cls.albums = []
        for i in range(ROWS):
            album = Album.objects.create(name=f'Album {i:02d}', category='acquisition', project=cls.projects[i % 3])
            album.stewards.add(cls.users[i])
            album.series.add(cls.series[i])
            cls.albums.append(album)
        cls.sub_album = Album.objects.create(name='Sub-album', category='algorithm', project=cls.projects[0], parent=cls.albums[0])
        for user, album in zip(cls.users, cls.albums, strict=True):
            AlbumMembership.objects.create(album=album, user=user, can_download=True)
            ProjectMembership.objects.create(project=album.project, user=user)
            FavoriteAlbum.objects.create(user=user, album=album)
            Token.objects.create(description=f'token of {user.username}', album=album, created_by=user, hash_token=f'{user.pk:064d}', can_read=True)
            UserToken.objects.create(name=f'personal {user.username}', user=user, hash_token=f'{user.pk + 10_000:064d}')
            UploadJob.objects.create(album=album, user=user)

    def setUp(self):
        self.client.force_login(self.superuser)


class TestListBudgets(AdminTestCase):
    LISTS = (
        'albums_album',
        'albums_project',
        'albums_albummembership',
        'albums_projectmembership',
        'albums_favoritealbum',
        'albums_token',
        'albums_usertoken',
        'albums_uploadjob',
        'auth_user',
        'auth_group',
        'core_series',
        'core_study',
    )

    def test_every_list_holds_its_query_budget(self):
        for name in self.LISTS:
            with self.subTest(list=name):
                url = reverse(f'admin:{name}_changelist')
                self.client.get(url)  # warm-up: one-off lookups (content types) must not count
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertLessEqual(len(queries), QUERY_BUDGET, '\n'.join(query['sql'][:200] for query in queries.captured_queries))

    def test_album_list_shows_the_counters(self):
        response = self.client.get(reverse('admin:albums_album_changelist'), {'q': 'Album 00'})
        album = next(album for album in response.context['cl'].result_list if album.pk == self.albums[0].pk)
        self.assertEqual((album.study_count, album.series_count, album.child_album_count), (1, 1, 1))
        self.assertContains(response, reverse('album_studies', args=[self.albums[0].album_id]))


class TestAlbumForm(AdminTestCase):
    def test_lists_no_series_and_no_user(self):
        response = self.client.get(reverse('admin:albums_album_change', args=[self.albums[0].pk]))
        self.assertEqual(response.status_code, 200)
        form = response.context['adminform'].form
        self.assertNotIn('series', form.fields)
        # Stewards through an autocomplete: the page holds the chosen ones only, not every user.
        self.assertNotContains(response, f'>{self.users[30].username}<')
        # A read-only preview of the album's series, linked to their admin page.
        self.assertContains(response, reverse('admin:core_series_change', args=[self.series[0].pk]))
        self.assertContains(response, '1 series in all.')

    def test_parent_and_project_are_read_only_once_created(self):
        form = self.client.get(reverse('admin:albums_album_change', args=[self.sub_album.pk])).context['adminform'].form
        self.assertNotIn('parent', form.fields)
        self.assertNotIn('project', form.fields)

    def test_filters(self):
        url = reverse('admin:albums_album_changelist')
        self.assertEqual(list(self.client.get(url, {'level': 'sub'}).context['cl'].result_list), [self.sub_album])
        self.assertEqual(self.client.get(url, {'frozen': 'yes'}).context['cl'].result_count, 0)


class TestDeletionGoesThroughTheServices(AdminTestCase):
    def test_deleting_an_album_deletes_its_sub_albums_and_orphan_series(self):
        album = self.albums[0]
        response = self.client.post(reverse('admin:albums_album_delete', args=[album.pk]), {'post': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Album.objects.filter(pk__in=[album.pk, self.sub_album.pk]).exists())
        # The series no other album held is deleted from Isengard (its files stay in Orthanc).
        self.assertFalse(Series.objects.filter(pk=self.series[0].pk).exists())
        self.assertTrue(Series.objects.filter(pk=self.series[1].pk).exists())
        self.assertIsNotNone(Project.objects.get(pk=album.project_id).last_activity_at)

    def test_bulk_deletion_of_a_parent_and_its_sub_album(self):
        response = self.client.post(
            reverse('admin:albums_album_changelist'),
            {'action': 'delete_selected', '_selected_action': [self.albums[0].pk, self.sub_album.pk], 'post': 'yes'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Album.objects.filter(pk__in=[self.albums[0].pk, self.sub_album.pk]).exists())

    def test_deleting_a_project(self):
        project = self.projects[2]
        self.client.post(reverse('admin:albums_project_delete', args=[project.pk]), {'post': 'yes'})
        self.assertFalse(Album.objects.filter(project_id=project.pk).exists())
        self.assertFalse(Series.objects.filter(pk=self.series[2].pk).exists())


class TestTokenActions(AdminTestCase):
    def test_revoke_album_tokens(self):
        token = Token.objects.get(created_by=self.users[0])
        self.client.post(reverse('admin:albums_token_changelist'), {'action': 'revoke', '_selected_action': [token.pk]})
        self.assertEqual(Token.objects.get(pk=token.pk).status, Token.Status.REVOKED)
        self.assertEqual(Token.objects.filter(status=Token.Status.ACTIVE).count(), ROWS - 1)

    def test_revoke_personal_tokens(self):
        token = UserToken.objects.get(user=self.users[0])
        self.client.post(reverse('admin:albums_usertoken_changelist'), {'action': 'revoke', '_selected_action': [token.pk]})
        self.assertEqual(UserToken.objects.get(pk=token.pk).status, UserToken.Status.REVOKED)

    def test_state_filter(self):
        Token.objects.filter(created_by=self.users[1]).update(expiration_date=timezone.now() - timedelta(days=1))
        Token.objects.filter(created_by=self.users[2]).update(status=Token.Status.REVOKED)
        url = reverse('admin:albums_token_changelist')
        self.assertEqual(self.client.get(url, {'state': 'EXPIRED'}).context['cl'].result_count, 1)
        self.assertEqual(self.client.get(url, {'state': 'REVOKED'}).context['cl'].result_count, 1)
        self.assertEqual(self.client.get(url, {'state': 'ACTIVE'}).context['cl'].result_count, ROWS - 2)

    def test_tokens_are_not_created_here_and_their_hash_is_not_shown(self):
        self.assertEqual(self.client.get(reverse('admin:albums_token_add')).status_code, 403)
        token = Token.objects.get(created_by=self.users[0])
        self.assertNotContains(self.client.get(reverse('admin:albums_token_change', args=[token.pk])), token.hash_token)


class TestUserActions(AdminTestCase):
    def test_deactivate_and_revoke_tokens(self):
        user = self.users[0]
        self.client.post(reverse('admin:auth_user_changelist'), {'action': 'deactivate_and_revoke_tokens', '_selected_action': [user.pk, self.superuser.pk]})
        self.assertFalse(User.objects.get(pk=user.pk).is_active)
        self.assertTrue(User.objects.get(pk=self.superuser.pk).is_active)  # never oneself
        self.assertEqual(Token.objects.get(created_by=user).status, Token.Status.REVOKED)
        self.assertEqual(UserToken.objects.get(user=user).status, UserToken.Status.REVOKED)

    def test_user_page_shows_their_access(self):
        response = self.client.get(reverse('admin:auth_user_change', args=[self.users[0].pk]))
        self.assertContains(response, 'Album memberships')
        self.assertContains(response, self.albums[0].name)
        self.assertContains(response, f'personal {self.users[0].username}')

    def test_group_page_lists_its_members(self):
        response = self.client.get(reverse('admin:auth_group_change', args=[self.group.pk]))
        self.assertContains(response, self.users[0].username)


class TestUploadJobs(AdminTestCase):
    def test_only_jobs_older_than_a_day_are_deleted_as_orphans(self):
        old, recent = UploadJob.objects.filter(user__in=self.users[:2]).order_by('user__username')
        UploadJob.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))
        self.client.post(reverse('admin:albums_uploadjob_changelist'), {'action': 'delete_orphans', '_selected_action': [old.pk, recent.pk]})
        self.assertFalse(UploadJob.objects.filter(pk=old.pk).exists())
        self.assertTrue(UploadJob.objects.filter(pk=recent.pk).exists())


class TestSiteTitles(AdminTestCase):
    def test_header_and_way_back_to_the_application(self):
        response = self.client.get(reverse('admin:index'))
        self.assertContains(response, 'Isengard administration')
        self.assertEqual(response.context['site_url'], '/')


class TestAddPages(AdminTestCase):
    def test_every_add_page_opens(self):
        for name in ('albums_album', 'albums_project', 'albums_albummembership', 'albums_projectmembership', 'albums_favoritealbum', 'auth_group'):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(f'admin:{name}_add')).status_code, 200)
