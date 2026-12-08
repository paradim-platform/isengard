"""REST API v1: the members of an album (``/api/v1/albums/{album_id}/members/``), with the rules of the settings page."""

from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.models.user_token import UserToken
from apps.api.tests.oauth import create_access_token, register_application

User = get_user_model()


class MembersApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Members Project')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        cls.sub_album = Album.objects.create(name='Results', category='algorithm', project=cls.project, parent=cls.album)

        cls.steward = User.objects.create_user(username='steward', password='x')
        # Manages the members and holds can_download, but not can_upload: grants and revokes can_download only.
        cls.manager = User.objects.create_user(username='manager', password='x', email='manager@example.org')
        cls.member = User.objects.create_user(username='member', password='x', email='Member@Example.org')
        cls.candidate = User.objects.create_user(username='candidate', password='x', email='candidate@example.org')
        cls.stranger = User.objects.create_user(username='stranger', password='x')  # not a member of the project
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.root = User.objects.create_superuser(username='root', password='x')

        cls.album.stewards.add(cls.steward)
        for user in (cls.steward, cls.manager, cls.member, cls.candidate, cls.outsider):
            ProjectMembership.objects.create(project=cls.project, user=user)
        AlbumMembership.objects.create(album=cls.album, user=cls.manager, can_manage_members=True, can_download=True)
        cls.membership = AlbumMembership.objects.create(album=cls.album, user=cls.member, can_upload=True)
        legacy = Group.objects.create(name='radiologists')
        AlbumMembership.objects.create(album=cls.album, group=legacy, can_download=True)

        cls.raw = {user.username: UserToken.create_token(user, name=user.username)[1] for user in User.objects.all()}
        cls.application = register_application('job-manager')

    def auth(self, username: str) -> dict:
        return {'HTTP_AUTHORIZATION': f'Bearer {self.raw[username]}'}

    def url(self, album: Album | None = None, user: User | None = None) -> str:
        base = f'/api/v1/albums/{(album or self.album).album_id}/members/'
        return f'{base}{user.pk}/' if user else base

    def add(self, username: str, user: str, permissions: list[str], album: Album | None = None, headers: dict | None = None):
        body = {'user': user, 'permissions': permissions}
        return self.client.post(self.url(album), body, content_type='application/json', **(headers if headers is not None else self.auth(username)))

    def change(self, username: str, user: User, grant=(), revoke=(), album: Album | None = None, headers: dict | None = None):
        body = {'grant': list(grant), 'revoke': list(revoke)}
        return self.client.patch(self.url(album, user), body, content_type='application/json', **(headers if headers is not None else self.auth(username)))

    def granted(self, user: User, album: Album | None = None) -> set[str]:
        membership = AlbumMembership.objects.get(album=album or self.album, user=user)
        return {name for name in AlbumMembership.GRANTABLE_PERMISSIONS if getattr(membership, name)}


class TestListMembers(MembersApiTestCase):
    def test_lists_the_stewards_then_the_members_then_the_groups(self):
        response = self.client.get(self.url(), **self.auth('manager'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        rows = [(row['user']['username'] if row['user'] else None, row['group'], row['steward'], row['permissions']) for row in response.json()]
        self.assertEqual(rows[0], ('steward', None, True, list(AlbumMembership.GRANTABLE_PERMISSIONS)))
        self.assertIn(('manager', None, False, ['can_download', 'can_access_metadata', 'can_manage_members']), rows)
        self.assertIn(('member', None, False, ['can_upload']), rows)
        self.assertIn((None, 'radiologists', False, ['can_download', 'can_access_metadata']), rows)
        self.assertEqual(len(rows), 4)

    def test_requires_can_manage_members(self):
        self.assertEqual(self.client.get(self.url(), **self.auth('member')).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.client.get(self.url(), **self.auth('outsider')).status_code, HTTPStatus.NOT_FOUND)


class TestAddMember(MembersApiTestCase):
    def test_a_manager_adds_a_member_of_the_project_with_the_permissions_they_hold(self):
        response = self.add('manager', 'candidate', ['can_download'])

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        body = response.json()
        self.assertEqual(
            (body['user']['id'], body['user']['username'], body['steward'], body['permissions']),
            (self.candidate.pk, 'candidate', False, ['can_download', 'can_access_metadata']),
        )
        self.assertEqual(self.granted(self.candidate), {'can_download'})

    def test_the_user_is_found_by_email_whatever_its_case(self):
        response = self.add('steward', 'CANDIDATE@example.org', [])

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(self.granted(self.candidate), set())

    def test_a_manager_may_not_grant_a_permission_they_do_not_hold(self):
        response = self.add('manager', 'candidate', ['can_download', 'can_upload'])

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self.assertIn('can_upload', response.json()['detail'])
        self.assertFalse(AlbumMembership.objects.filter(album=self.album, user=self.candidate).exists())

    def test_an_administrator_grants_any_permission(self):
        for username in ('steward', 'root'):
            AlbumMembership.objects.filter(user=self.candidate).delete()
            with self.subTest(username=username):
                self.assertEqual(self.add(username, 'candidate', list(AlbumMembership.GRANTABLE_PERMISSIONS)).status_code, HTTPStatus.CREATED)
                self.assertEqual(self.granted(self.candidate), set(AlbumMembership.GRANTABLE_PERMISSIONS))

    def test_the_user_must_be_a_member_of_the_project(self):
        response = self.add('steward', 'stranger', ['can_download'])

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(response.json()['detail'], "'stranger' must first be a member of the project.")

    def test_a_member_of_a_sub_album_must_be_a_member_of_its_parent(self):
        # Whoever manages the members of the sub-album without administering the project.
        AlbumMembership.objects.create(album=self.sub_album, user=self.manager, can_manage_members=True)

        response = self.add('manager', 'candidate', [], album=self.sub_album)

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(response.json()['detail'], "'candidate' must first be a member of the parent album.")
        self.assertFalse(AlbumMembership.objects.filter(user=self.candidate).exists())
        self.assertEqual(self.add('manager', 'member', [], album=self.sub_album).status_code, HTTPStatus.CREATED)

    def test_a_member_or_a_steward_already_answers_409(self):
        for user in ('member', 'steward'):
            with self.subTest(user=user):
                self.assertEqual(self.add('root', user, ['can_download']).status_code, HTTPStatus.CONFLICT)
        self.assertEqual(self.granted(self.member), {'can_upload'})

    def test_an_unknown_user_answers_422(self):
        self.assertEqual(self.add('steward', 'nobody@example.org', []).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_no_one_grants_upload_or_remove_on_a_frozen_album(self):
        frozen = Album.objects.create(
            name='Frozen',
            category='snapshot',
            project=self.project,
            frozen_at=timezone.now(),
        )
        frozen.stewards.add(self.steward)

        self.assertEqual(self.add('root', 'candidate', ['can_upload'], album=frozen).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(self.add('root', 'candidate', ['can_download'], album=frozen).status_code, HTTPStatus.CREATED)

    def test_requires_can_manage_members(self):
        self.assertEqual(self.add('member', 'candidate', []).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.add('outsider', 'candidate', []).status_code, HTTPStatus.NOT_FOUND)
        self.assertFalse(AlbumMembership.objects.filter(album=self.album, user=self.candidate).exists())

    def test_an_unknown_permission_answers_422(self):
        self.assertEqual(self.add('steward', 'candidate', ['is_admin']).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_an_application_needs_the_album_members_write_scope(self):
        _, albums_writer = create_access_token(self.steward, self.application, scope='albums:read albums:write album-tokens:write')
        _, members_writer = create_access_token(self.steward, self.application, scope='albums:read album-members:write')

        self.assertEqual(self.add('', 'candidate', [], headers={'HTTP_AUTHORIZATION': f'Bearer {albums_writer}'}).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.add('', 'candidate', [], headers={'HTTP_AUTHORIZATION': f'Bearer {members_writer}'}).status_code, HTTPStatus.CREATED)

    def test_anonymous_caller_answers_401(self):
        self.assertEqual(self.add('', 'candidate', [], headers={}).status_code, HTTPStatus.UNAUTHORIZED)


class TestAddMemberJoinsParentAlbums(MembersApiTestCase):
    """A project administrator adds a member of the project to a sub-album: they become a member of its parent albums too,
    without any permission. The others keep the rule of the parent album."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.project_steward = User.objects.create_user(username='project-steward', password='x')
        cls.project.stewards.add(cls.project_steward)
        cls.raw['project-steward'] = UserToken.create_token(cls.project_steward, name='project-steward')[1]
        cls.review = Album.objects.create(name='Review', category='human', project=cls.project, parent=cls.sub_album)

    def memberships(self, user: User) -> dict[str, set[str]]:
        rows = AlbumMembership.objects.filter(user=user).select_related('album')
        return {m.album.name: {name for name in AlbumMembership.GRANTABLE_PERMISSIONS if getattr(m, name)} for m in rows}

    def test_a_project_administrator_adds_a_member_of_the_project_to_a_sub_album(self):
        for username in ('project-steward', 'root'):
            AlbumMembership.objects.filter(user=self.candidate).delete()
            with self.subTest(username=username):
                response = self.add(username, 'candidate', ['can_download'], album=self.review)

                self.assertEqual(response.status_code, HTTPStatus.CREATED)
                self.assertEqual(response.json()['permissions'], ['can_download', 'can_access_metadata'])
                self.assertEqual(self.memberships(self.candidate), {'Review': {'can_download'}, 'Results': set(), 'Album': set()})

    def test_a_membership_of_a_parent_album_is_kept_as_it_is(self):
        response = self.add('project-steward', 'member', [], album=self.review)

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(self.memberships(self.member), {'Review': set(), 'Results': set(), 'Album': {'can_upload'}})
        self.assertEqual(AlbumMembership.objects.filter(album=self.album, user=self.member).count(), 1)

    def test_a_steward_of_a_parent_album_gets_no_membership_there(self):
        response = self.add('project-steward', 'steward', [], album=self.sub_album)

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertEqual(self.memberships(self.steward), {'Results': set()})

    def test_the_user_must_still_be_a_member_of_the_project(self):
        response = self.add('project-steward', 'stranger', [], album=self.review)

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(response.json()['detail'], "'stranger' must first be a member of the project.")
        self.assertFalse(AlbumMembership.objects.filter(user=self.stranger).exists())

    def test_a_refused_permission_joins_no_parent_album(self):
        AlbumMembership.objects.create(album=self.review, user=self.candidate)

        self.assertEqual(self.add('project-steward', 'candidate', [], album=self.review).status_code, HTTPStatus.CONFLICT)
        self.assertEqual(self.memberships(self.candidate), {'Review': set()})

    def test_a_root_album_joins_nothing_more(self):
        self.assertEqual(self.add('project-steward', 'candidate', [], album=self.album).status_code, HTTPStatus.CREATED)
        self.assertEqual(self.memberships(self.candidate), {'Album': set()})

    def test_the_new_member_sees_the_parent_albums(self):
        self.add('project-steward', 'candidate', [], album=self.review)

        response = self.client.get('/api/v1/albums/', **self.auth('candidate'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertLessEqual({'Album', 'Results', 'Review'}, {album['name'] for album in response.json()['items']})


class TestChangePermissions(MembersApiTestCase):
    def test_grants_and_revokes_keeping_the_others(self):
        response = self.change('steward', self.member, grant=['can_download', 'can_export'], revoke=['can_upload'])

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()['permissions'], ['can_download', 'can_access_metadata', 'can_export'])
        self.assertEqual(self.granted(self.member), {'can_download', 'can_export'})

    def test_a_manager_grants_and_revokes_only_the_permissions_they_hold(self):
        self.assertEqual(self.change('manager', self.member, grant=['can_download']).status_code, HTTPStatus.OK)
        self.assertEqual(self.change('manager', self.member, revoke=['can_download']).status_code, HTTPStatus.OK)
        # can_upload: held by the member, not by the manager.
        self.assertEqual(self.change('manager', self.member, revoke=['can_upload']).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.change('manager', self.member, grant=['can_remove']).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.granted(self.member), {'can_upload'})

    def test_revoking_every_permission_keeps_the_member(self):
        self.assertEqual(self.change('steward', self.member, revoke=['can_upload']).status_code, HTTPStatus.OK)

        self.assertEqual(self.granted(self.member), set())
        self.assertEqual(self.client.get(f'/api/v1/albums/{self.album.album_id}/', **self.auth('member')).status_code, HTTPStatus.OK)

    def test_a_permission_both_granted_and_revoked_answers_422(self):
        self.assertEqual(self.change('steward', self.member, grant=['can_download'], revoke=['can_download']).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_a_user_who_is_not_a_member_answers_422_a_steward_409(self):
        self.assertEqual(self.change('root', self.candidate, grant=['can_download']).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(self.change('root', self.steward, revoke=['can_download']).status_code, HTTPStatus.CONFLICT)
        self.assertFalse(AlbumMembership.objects.filter(album=self.album, user=self.candidate).exists())

    def test_an_unknown_user_answers_404(self):
        self.assertEqual(self.client.patch(f'{self.url()}99999/', {'grant': []}, content_type='application/json', **self.auth('steward')).status_code, HTTPStatus.NOT_FOUND)

    def test_the_membership_of_another_album_is_not_touched(self):
        other = Album.objects.create(name='Other', category='acquisition', project=self.project)
        AlbumMembership.objects.create(album=other, user=self.candidate, can_upload=True)

        self.assertEqual(self.change('steward', self.candidate, revoke=['can_upload']).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(self.granted(self.candidate, album=other), {'can_upload'})

    def test_requires_can_manage_members(self):
        self.assertEqual(self.change('member', self.member, grant=['can_download']).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.change('outsider', self.member, grant=['can_download']).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self.granted(self.member), {'can_upload'})

    def test_an_application_needs_the_album_members_write_scope(self):
        _, raw = create_access_token(self.steward, self.application, scope='albums:read albums:write')

        response = self.change('', self.member, grant=['can_download'], headers={'HTTP_AUTHORIZATION': f'Bearer {raw}'})

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.granted(self.member), {'can_upload'})


class TestRemoveMember(MembersApiTestCase):
    def remove(self, username: str, user: User, album: Album | None = None, headers: dict | None = None):
        return self.client.delete(self.url(album, user), **(headers if headers is not None else self.auth(username)))

    def test_removes_the_member_from_the_album_and_its_sub_albums(self):
        AlbumMembership.objects.create(album=self.sub_album, user=self.member, can_download=True)
        deeper = Album.objects.create(name='Corrections', category='human', project=self.project, parent=self.sub_album)
        AlbumMembership.objects.create(album=deeper, user=self.member)

        response = self.remove('steward', self.member)

        self.assertEqual(response.status_code, HTTPStatus.NO_CONTENT)
        self.assertFalse(AlbumMembership.objects.filter(user=self.member).exists())
        self.assertEqual(self.client.get(f'/api/v1/albums/{self.album.album_id}/', **self.auth('member')).status_code, HTTPStatus.NOT_FOUND)
        # Still a member of the project.
        self.assertTrue(ProjectMembership.objects.filter(project=self.project, user=self.member).exists())

    def test_the_memberships_of_the_parent_and_of_other_albums_are_kept(self):
        AlbumMembership.objects.create(album=self.sub_album, user=self.member)
        other = Album.objects.create(name='Other', category='acquisition', project=self.project)
        AlbumMembership.objects.create(album=other, user=self.member, can_upload=True)

        self.assertEqual(self.remove('root', self.member, album=self.sub_album).status_code, HTTPStatus.NO_CONTENT)

        self.assertEqual(set(AlbumMembership.objects.filter(user=self.member).values_list('album__name', flat=True)), {'Album', 'Other'})

    def test_a_manager_removes_a_member_whatever_their_permissions(self):
        # As the trash of the settings page: the manager does not hold can_upload, which the member holds.
        self.assertEqual(self.remove('manager', self.member).status_code, HTTPStatus.NO_CONTENT)
        self.assertFalse(AlbumMembership.objects.filter(album=self.album, user=self.member).exists())

    def test_a_steward_answers_409_and_stays(self):
        self.assertEqual(self.remove('root', self.steward).status_code, HTTPStatus.CONFLICT)
        self.assertTrue(self.album.stewards.filter(pk=self.steward.pk).exists())

    def test_a_user_who_is_not_a_member_answers_404(self):
        self.assertEqual(self.remove('steward', self.candidate).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self.client.delete(f'{self.url()}99999/', **self.auth('steward')).status_code, HTTPStatus.NOT_FOUND)

    def test_an_inactive_member_can_be_removed(self):
        User.objects.filter(pk=self.member.pk).update(is_active=False)

        self.assertEqual(self.remove('steward', self.member).status_code, HTTPStatus.NO_CONTENT)

    def test_requires_can_manage_members(self):
        self.assertEqual(self.remove('member', self.member).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.remove('outsider', self.member).status_code, HTTPStatus.NOT_FOUND)
        self.assertTrue(AlbumMembership.objects.filter(album=self.album, user=self.member).exists())

    def test_an_application_needs_the_album_members_write_scope(self):
        _, albums_writer = create_access_token(self.steward, self.application, scope='albums:read albums:write')
        _, members_writer = create_access_token(self.steward, self.application, scope='albums:read album-members:write')

        self.assertEqual(self.remove('', self.member, headers={'HTTP_AUTHORIZATION': f'Bearer {albums_writer}'}).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.remove('', self.member, headers={'HTTP_AUTHORIZATION': f'Bearer {members_writer}'}).status_code, HTTPStatus.NO_CONTENT)

    def test_anonymous_caller_answers_401(self):
        self.assertEqual(self.remove('', self.member, headers={}).status_code, HTTPStatus.UNAUTHORIZED)
        self.assertTrue(AlbumMembership.objects.filter(album=self.album, user=self.member).exists())
