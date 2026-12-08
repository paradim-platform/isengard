"""Tests for the REST API v1 (django-ninja).

Coverage:
- UserToken model (create_token, is_expired, is_invalid, is_valid_token)
- UserTokenAuth (valid token, expired token, revoked token, missing header: every call needs a token)
- /api/v1/albums/ (list, detail, series; lists are paginated)
- /api/v1/projects/ (list, detail)
- members and personal tokens are not exposed; album tokens are tested in test_album_tokens
"""

import hashlib
import secrets
from datetime import timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, ProjectMembership
from apps.albums.models.project import Project
from apps.albums.models.token import default_expiration_date
from apps.albums.models.user_token import UserToken
from apps.core.models import Series, Study

User = get_user_model()

# ─── Helpers ──────────────────────────────────────────────────────────────────


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _make_user_token(user, **kwargs) -> tuple[UserToken, str]:
    """Create a UserToken and return (instance, raw_token)."""
    raw = secrets.token_hex(32)
    token = UserToken.objects.create(
        hash_token=_sha256(raw),
        name=kwargs.get('name', 'Test token'),
        description=kwargs.get('description', ''),
        expiration_date=kwargs.get('expiration_date', default_expiration_date()),
        status=kwargs.get('status', UserToken.Status.ACTIVE),
        user=user,
    )
    return token, raw


def _auth_header(raw: str) -> dict:
    return {'HTTP_AUTHORIZATION': f'Bearer {raw}'}


# ─── UserToken model tests ────────────────────────────────────────────────────


class TestUserTokenModel(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='token_user', password='x')
        cls.project = Project.objects.create(name='Model Test Project')

    def test_create_token_returns_raw(self):
        token, raw = UserToken.create_token(self.user, name='My token')
        self.assertIsNotNone(raw)
        self.assertEqual(len(raw), 64)  # secrets.token_hex(32) => 64-char hex
        self.assertEqual(token.hash_token, _sha256(raw))

    def test_token_expires_in_a_month_by_default(self):
        token, _ = UserToken.create_token(self.user, name='Default expiry')
        self.assertAlmostEqual(token.expiration_date, default_expiration_date(), delta=timedelta(minutes=1))
        self.assertFalse(token.is_expired)
        self.assertFalse(token.is_invalid)
        self.assertTrue(token.is_valid_token)

    def test_token_not_expired_with_future_expiry(self):
        token, _ = UserToken.create_token(self.user, name='Future', expiration_date=timezone.now() + timedelta(days=30))
        self.assertFalse(token.is_expired)

    def test_token_expired_with_past_expiry(self):
        token, _ = UserToken.create_token(self.user, name='Expired', expiration_date=timezone.now() - timedelta(seconds=1))
        self.assertTrue(token.is_expired)
        self.assertTrue(token.is_invalid)
        self.assertFalse(token.is_valid_token)

    def test_token_invalid_when_revoked(self):
        token, _ = _make_user_token(self.user, status=UserToken.Status.REVOKED)
        self.assertFalse(token.is_expired)
        self.assertTrue(token.is_invalid)


# ─── Base test case with API fixtures ─────────────────────────────────────────


class BaseApiTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='owner', password='x')
        cls.other = User.objects.create_user(username='other', password='x')
        cls.project = Project.objects.create(name='API Test Project')
        cls.project.stewards.add(cls.owner)

        cls.public_album = Album.objects.create(name='Public Album', description='', public=True, category='acquisition', project=cls.project)
        cls.private_album = Album.objects.create(name='Private Album', description='', public=False, category='acquisition', project=cls.project)
        cls.public_album.stewards.add(cls.owner)
        cls.private_album.stewards.add(cls.owner)

        cls.owner_token, cls.owner_raw = _make_user_token(cls.owner)
        cls.other_token, cls.other_raw = _make_user_token(cls.other)

    def auth(self, raw: str) -> dict:
        return _auth_header(raw)


# ─── Albums list/detail/series ────────────────────────────────────────────────


class TestAlbumsEndpoints(BaseApiTest):
    def test_anonymous_caller_answers_401(self):
        """Public albums are public to the signed-in users of the institution, not to the Internet: no token, no answer."""
        response = self.client.get('/api/v1/albums/')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.json(), {'detail': 'Unauthorized'})
        self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')

    def test_list_albums_as_another_user_shows_public_only(self):
        response = self.client.get('/api/v1/albums/', **self.auth(self.other_raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        names = [a['name'] for a in response.json()['items']]
        self.assertIn('Public Album', names)
        self.assertNotIn('Private Album', names)

    def test_list_albums_as_steward_shows_all(self):
        response = self.client.get('/api/v1/albums/', **self.auth(self.owner_raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        names = [a['name'] for a in response.json()['items']]
        self.assertIn('Public Album', names)
        self.assertIn('Private Album', names)

    def test_get_album_detail_public(self):
        response = self.client.get(f'/api/v1/albums/{self.public_album.album_id}/', **self.auth(self.other_raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()['album_id'], self.public_album.album_id)

    def test_get_album_detail_private_returns_404_to_a_user_without_access(self):
        response = self.client.get(f'/api/v1/albums/{self.private_album.album_id}/', **self.auth(self.other_raw))
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_get_album_detail_private_visible_to_steward(self):
        response = self.client.get(f'/api/v1/albums/{self.private_album.album_id}/', **self.auth(self.owner_raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_list_series_empty(self):
        response = self.client.get(f'/api/v1/albums/{self.public_album.album_id}/series/', **self.auth(self.other_raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json(), {'items': [], 'count': 0})

    def test_list_series_of_private_album_returns_404_to_a_user_without_access(self):
        response = self.client.get(f'/api/v1/albums/{self.private_album.album_id}/series/', **self.auth(self.other_raw))
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(response.json(), {'detail': 'Album not found'})

    def test_get_nonexistent_album_returns_404(self):
        response = self.client.get('/api/v1/albums/NOTFOUND/', **self.auth(self.owner_raw))
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)


class TestAlbumsPagination(BaseApiTest):
    """PERF-6 (#118): the list endpoints return one page at a time, with the total ``count``."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for i in range(3):
            Album.objects.create(name=f'Extra Album {i}', public=True, category='acquisition', project=cls.project)
        study = Study.objects.create(orthanc_id='study-orthanc', uid='1.2.3')
        cls.public_album.series.set(Series.objects.create(orthanc_id=f'series-orthanc-{i}', uid=f'1.2.3.{i}', modality='CT', study=study) for i in range(5))

    def test_list_albums_returns_the_requested_page_and_the_total_count(self):
        response = self.client.get('/api/v1/albums/', {'limit': 2, 'offset': 1}, **self.auth(self.owner_raw))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        data = response.json()
        self.assertEqual(data['count'], 5)
        self.assertEqual([a['name'] for a in data['items']], ['Extra Album 1', 'Extra Album 2'])

    def test_list_albums_count_only_covers_visible_albums(self):
        response = self.client.get('/api/v1/albums/', **self.auth(self.other_raw))

        self.assertEqual(response.json()['count'], 4)

    def test_list_series_returns_the_requested_page_and_the_total_count(self):
        response = self.client.get(f'/api/v1/albums/{self.public_album.album_id}/series/', {'limit': 2, 'offset': 2}, **self.auth(self.other_raw))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        data = response.json()
        self.assertEqual(data['count'], 5)
        self.assertEqual([s['uid'] for s in data['items']], ['1.2.3.2', '1.2.3.3'])

    def test_limit_above_the_maximum_is_refused(self):
        response = self.client.get('/api/v1/albums/', {'limit': 1001}, **self.auth(self.owner_raw))

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_number_of_queries_does_not_depend_on_the_page_size(self):
        url = f'/api/v1/albums/{self.public_album.album_id}/series/'
        with CaptureQueriesContext(connection) as small_page:
            self.client.get(url, {'limit': 1})
        with CaptureQueriesContext(connection) as large_page:
            self.client.get(url, {'limit': 5})

        self.assertEqual(len(large_page), len(small_page))

    def test_openapi_documents_the_paginated_responses(self):
        schema = self.client.get('/api/v1/openapi.json').json()

        for path in ('/api/v1/albums/', '/api/v1/albums/{album_id}/series/'):
            operation = schema['paths'][path]['get']
            self.assertLessEqual({'limit', 'offset'}, {p['name'] for p in operation['parameters']}, path)
            response_schema = operation['responses']['200']['content']['application/json']['schema']
            self.assertIn('$ref', response_schema)
        self.assertEqual(set(schema['components']['schemas']['PagedAlbumOut']['properties']), {'items', 'count'})
        self.assertEqual(set(schema['components']['schemas']['PagedSeriesOut']['properties']), {'items', 'count'})


# ─── Authentication ────────────────────────────────────────────────────────────


class TestApiAuth(BaseApiTest):
    def test_valid_token_authenticates(self):
        response = self.client.get('/api/v1/albums/', **self.auth(self.owner_raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertIn('Private Album', [a['name'] for a in response.json()['items']])

    def test_invalid_token_returns_401(self):
        response = self.client.get('/api/v1/albums/', HTTP_AUTHORIZATION='Bearer wrong')
        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)

    def test_malformed_header_returns_401(self):
        response = self.client.get('/api/v1/projects/', HTTP_AUTHORIZATION='Token abc')
        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)

    def test_expired_token_returns_401(self):
        token, raw = _make_user_token(self.owner, name='Expired', expiration_date=timezone.now() - timedelta(seconds=1))
        response = self.client.get('/api/v1/albums/', **_auth_header(raw))
        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)

    def test_revoked_token_returns_401(self):
        token, raw = _make_user_token(self.owner, name='Revoked', status=UserToken.Status.REVOKED)
        response = self.client.get('/api/v1/albums/', **_auth_header(raw))
        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)


# ─── Albums: counts, project, filter ──────────────────────────────────────────


class TestAlbumContent(BaseApiTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.other_project = Project.objects.create(name='Other Project', public=True)
        cls.other_album = Album.objects.create(name='Other Public Album', public=True, category='acquisition', project=cls.other_project)
        first, second = Study.objects.create(orthanc_id='study-1', uid='1.1'), Study.objects.create(orthanc_id='study-2', uid='1.2')
        cls.public_album.series.set(
            [
                Series.objects.create(orthanc_id='series-1', uid='1.1.1', modality='CT', study=first),
                Series.objects.create(orthanc_id='series-2', uid='1.1.2', modality='CT', study=first),
                Series.objects.create(orthanc_id='series-3', uid='1.2.1', modality='MR', study=second),
            ]
        )

    def test_detail_has_the_project_and_the_number_of_studies_and_series(self):
        response = self.client.get(f'/api/v1/albums/{self.public_album.album_id}/', **self.auth(self.other_raw))

        data = response.json()
        self.assertEqual((data['project_id'], data['project_name']), (self.project.id, 'API Test Project'))
        self.assertEqual((data['study_count'], data['series_count']), (2, 3))

    def test_counts_are_not_inflated_by_the_memberships_of_the_caller(self):
        group = Group.objects.create(name='Readers')
        self.owner.groups.add(group)
        AlbumMembership.objects.create(album=self.public_album, user=self.owner)
        AlbumMembership.objects.create(album=self.public_album, group=group)

        response = self.client.get('/api/v1/albums/', **self.auth(self.owner_raw))

        album = next(a for a in response.json()['items'] if a['album_id'] == self.public_album.album_id)
        self.assertEqual((album['study_count'], album['series_count']), (2, 3))

    def test_list_filtered_by_project(self):
        response = self.client.get('/api/v1/albums/', {'project': self.other_project.id}, **self.auth(self.owner_raw))

        self.assertEqual([a['name'] for a in response.json()['items']], ['Other Public Album'])

    def test_project_filter_does_not_widen_visibility(self):
        response = self.client.get('/api/v1/albums/', {'project': self.project.id}, **self.auth(self.other_raw))

        self.assertEqual([a['name'] for a in response.json()['items']], ['Public Album'])


# ─── Sub-albums ───────────────────────────────────────────────────────────────


class TestSubAlbums(BaseApiTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.sub_album = Album.objects.create(name='Results', category='algorithm', project=cls.project, parent=cls.private_album)
        study = Study.objects.create(orthanc_id='study-1', uid='1.1')
        cls.private_album.series.add(Series.objects.create(orthanc_id='ct', uid='1.1.1', modality='CT', study=study))
        cls.sub_album.series.add(Series.objects.create(orthanc_id='seg', uid='1.1.2', modality='SEG', study=study))
        # Steward of the sub-album only: does not see its parent.
        cls.sub_album.stewards.add(cls.other)

    def test_series_of_a_sub_album_include_the_parent_series(self):
        response = self.client.get(f'/api/v1/albums/{self.sub_album.album_id}/series/', **self.auth(self.owner_raw))

        self.assertEqual([(s['uid'], s['inherited']) for s in response.json()['items']], [('1.1.1', True), ('1.1.2', False)])

    def test_a_parent_the_caller_cannot_see_lends_nothing_and_is_not_revealed(self):
        series = self.client.get(f'/api/v1/albums/{self.sub_album.album_id}/series/', **self.auth(self.other_raw)).json()
        album = self.client.get(f'/api/v1/albums/{self.sub_album.album_id}/', **self.auth(self.other_raw)).json()

        self.assertEqual([s['uid'] for s in series['items']], ['1.1.2'])
        self.assertIsNone(album['parent_album_id'])

    def test_albums_carry_their_parent_and_count_their_own_series(self):
        album = self.client.get(f'/api/v1/albums/{self.sub_album.album_id}/', **self.auth(self.owner_raw)).json()
        project = self.client.get(f'/api/v1/projects/{self.project.id}/', **self.auth(self.owner_raw)).json()

        self.assertEqual((album['parent_album_id'], album['series_count']), (self.private_album.album_id, 1))
        parents = {a['album_id']: a['parent_album_id'] for a in project['albums']}
        self.assertEqual(parents[self.sub_album.album_id], self.private_album.album_id)
        self.assertIsNone(parents[self.private_album.album_id])


# ─── Projects ─────────────────────────────────────────────────────────────────


class TestProjectEndpoints(BaseApiTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.member = User.objects.create_user(username='member', password='x')
        cls.member_token, cls.member_raw = _make_user_token(cls.member)
        ProjectMembership.objects.create(project=cls.project, user=cls.member)
        cls.member_album = Album.objects.create(name='Member Album', category='acquisition', project=cls.project)
        AlbumMembership.objects.create(album=cls.member_album, user=cls.member)
        cls.hidden_project = Project.objects.create(name='Hidden Project')
        Album.objects.create(name='Hidden Album', category='acquisition', project=cls.hidden_project)

    def _projects(self, raw: str) -> dict:
        response = self.client.get('/api/v1/projects/', **self.auth(raw))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        return {p['name']: [a['name'] for a in p['albums']] for p in response.json()['items']}

    def test_steward_sees_their_project_with_all_its_albums(self):
        self.assertEqual(self._projects(self.owner_raw), {'API Test Project': ['Member Album', 'Private Album', 'Public Album']})

    def test_member_only_sees_the_albums_of_the_project_they_see(self):
        self.assertEqual(self._projects(self.member_raw), {'API Test Project': ['Member Album', 'Public Album']})

    def test_anonymous_caller_answers_401(self):
        Project.objects.filter(pk=self.project.pk).update(public=True)

        response = self.client.get('/api/v1/projects/')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.json(), {'detail': 'Unauthorized'})
        self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')

    def test_user_without_access_sees_nothing(self):
        self.assertEqual(self._projects(self.other_raw), {})

    def test_list_is_paginated(self):
        response = self.client.get('/api/v1/projects/', {'limit': 1}, **self.auth(self.owner_raw))

        self.assertEqual(response.json()['count'], 1)

    def test_number_of_queries_does_not_depend_on_the_number_of_projects(self):
        # A first request refreshes the token's last_used, which the measured ones then skip.
        self.client.get('/api/v1/projects/', **self.auth(self.owner_raw))
        with CaptureQueriesContext(connection) as one_project:
            self.client.get('/api/v1/projects/', **self.auth(self.owner_raw))
        for i in range(3):
            Album.objects.create(name=f'Extra {i}', category='acquisition', project=Project.objects.create(name=f'Extra {i}')).project.stewards.add(self.owner)
        with CaptureQueriesContext(connection) as four_projects:
            self.client.get('/api/v1/projects/', **self.auth(self.owner_raw))

        self.assertEqual(len(four_projects), len(one_project))

    def test_detail(self):
        response = self.client.get(f'/api/v1/projects/{self.project.id}/', **self.auth(self.member_raw))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()['name'], 'API Test Project')
        self.assertEqual([a['album_id'] for a in response.json()['albums']], [self.member_album.album_id, self.public_album.album_id])

    def test_detail_of_a_project_the_caller_does_not_see_returns_404(self):
        for raw in (self.member_raw, self.other_raw):
            with self.subTest(raw=raw):
                response = self.client.get(f'/api/v1/projects/{self.hidden_project.id}/', **self.auth(raw))
                self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
                self.assertEqual(response.json(), {'detail': 'Project not found'})


# ─── Read-only ────────────────────────────────────────────────────────────────


class TestApiScope(BaseApiTest):
    """The personal tokens and the stewards are managed from the web pages only. The writes are the
    album tokens (test_album_tokens), albums and sub-albums (test_sub_albums, test_album_management), copies
    (test_series_copy), duplicates (test_album_duplicate) and members (test_album_members)."""

    def test_management_endpoints_do_not_exist(self):
        album = self.private_album.album_id
        for method, url in (
            ('get', f'/api/v1/albums/{album}/stewards/'),
            ('post', f'/api/v1/albums/{album}/stewards/'),
            ('get', '/api/v1/profile/tokens/'),
            ('post', '/api/v1/profile/tokens/'),
            ('delete', f'/api/v1/profile/tokens/{self.owner_token.id}/'),
        ):
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url, **self.auth(self.owner_raw))
                self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_openapi_writes(self):
        schema = self.client.get('/api/v1/openapi.json').json()

        writes = {(method, path) for path, operations in schema['paths'].items() for method in operations if method != 'get'}
        self.assertEqual(
            writes,
            {
                ('post', '/api/v1/albums/{album_id}/tokens/'),
                ('delete', '/api/v1/albums/{album_id}/tokens/{token_id}/'),
                ('delete', '/api/v1/album-tokens/self/'),
                ('post', '/api/v1/albums/{album_id}/sub-albums/'),
                ('post', '/api/v1/albums/{album_id}/copy/'),
                ('post', '/api/v1/albums/{album_id}/duplicate/'),
                ('patch', '/api/v1/albums/{album_id}/'),
                ('post', '/api/v1/projects/{project_id}/albums/'),
                ('post', '/api/v1/albums/{album_id}/members/'),
                ('patch', '/api/v1/albums/{album_id}/members/{user_id}/'),
                ('delete', '/api/v1/albums/{album_id}/members/{user_id}/'),
            },
        )


class TestCountersAndDatesInTheApi(TestCase):
    """DB-03: the series give their counters once checked against Orthanc; albums and projects their last activity."""

    @classmethod
    def setUpTestData(cls):
        from django.utils import timezone

        from apps.albums.models import UserToken

        User = get_user_model()
        cls.user = User.objects.create_user(username='counters-api')
        cls.project = Project.objects.create(name='Counters API', public=True)
        cls.album = Album.objects.create(name='Counters album', category='acquisition', project=cls.project, public=True)
        study = Study.objects.create(orthanc_id='capi-st', uid='7.1')
        cls.checked = Series.objects.create(orthanc_id='capi-1', uid='7.1.1', modality='CT', study=study, instance_count=12, size_bytes=3400, counters_synced_at=timezone.now())
        cls.unchecked = Series.objects.create(orthanc_id='capi-2', uid='7.1.2', modality='CT', study=study, instance_count=3)
        cls.album.series.add(cls.checked, cls.unchecked)
        _, raw = UserToken.create_token(cls.user, name='counters')
        cls.headers = {'Authorization': f'Bearer {raw}'}

    def test_series_counters_once_checked(self):
        items = {item['uid']: item for item in self.client.get(f'/api/v1/albums/{self.album.album_id}/series/', headers=self.headers).json()['items']}
        self.assertEqual((items['7.1.1']['instance_count'], items['7.1.1']['size_bytes']), (12, 3400))
        self.assertIsNotNone(items['7.1.1']['counters_synced_at'])
        self.assertEqual((items['7.1.2']['instance_count'], items['7.1.2']['size_bytes'], items['7.1.2']['counters_synced_at']), (None, None, None))

    def test_last_activity_dates(self):
        from asgiref.sync import async_to_sync

        from apps.albums.services.activity import touch_album

        self.assertIsNone(self.client.get(f'/api/v1/albums/{self.album.album_id}/', headers=self.headers).json()['last_ingestion_at'])
        async_to_sync(touch_album)(self.album)
        self.assertIsNotNone(self.client.get(f'/api/v1/albums/{self.album.album_id}/', headers=self.headers).json()['last_ingestion_at'])
        projects = self.client.get('/api/v1/projects/', headers=self.headers).json()['items']
        self.assertIsNotNone(next(p for p in projects if p['name'] == 'Counters API')['last_activity_at'])
