"""REST API v1: album (DICOMweb) tokens created and revoked through the API, the album filters an application needs
(``?permission=``, ``?modality=``, study fields), and the access tokens of an application signed in with Isengard."""

from datetime import date, timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.models.user_token import UserToken
from apps.api.tests.oauth import create_access_token, register_application
from apps.core.crypto import sha256_hex
from apps.core.models import Series, Study

User = get_user_model()


class ApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Tokens Project')
        cls.album = Album.objects.create(name='Tokens Album', category='acquisition', project=cls.project)
        cls.other_album = Album.objects.create(name='Other Album', category='acquisition', project=cls.project)
        cls.read_only_album = Album.objects.create(name='Read-only Album', category='acquisition', project=cls.project)

        cls.alice = User.objects.create_user(username='alice', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        for user in (cls.alice, cls.member):
            ProjectMembership.objects.create(project=cls.project, user=user)
        AlbumMembership.objects.create(album=cls.album, user=cls.alice, can_upload=True, can_create_token=True)
        AlbumMembership.objects.create(album=cls.other_album, user=cls.alice, can_upload=True)
        AlbumMembership.objects.create(album=cls.read_only_album, user=cls.alice)
        AlbumMembership.objects.create(album=cls.album, user=cls.member, can_upload=True)

        _, cls.alice_raw = UserToken.create_token(cls.alice, name='alice')
        _, cls.member_raw = UserToken.create_token(cls.member, name='member')
        _, cls.outsider_raw = UserToken.create_token(cls.outsider, name='outsider')

        # An application its users signed in to with Isengard: it calls the API with their access tokens.
        cls.application = register_application('job-manager')
        cls.alice_access_token, cls.alice_access_raw = create_access_token(cls.alice, cls.application)
        _, cls.member_access_raw = create_access_token(cls.member, cls.application)

    @staticmethod
    def auth(raw: str) -> dict:
        return {'HTTP_AUTHORIZATION': f'Bearer {raw}'}

    def create_token(self, headers: dict, album: Album | None = None, **payload):
        body = {'description': 'job-manager: totalseg:1.0.0', 'can_write': True, 'expiration_date': (timezone.now() + timedelta(days=14)).isoformat()} | payload
        url = f'/api/v1/albums/{(album or self.album).album_id}/tokens/'
        return self.client.post(url, body, content_type='application/json', **headers)


class TestCreateAlbumToken(ApiTestCase):
    def test_creates_a_write_token_that_records_the_personal_token_of_the_call(self):
        response = self.create_token(self.auth(self.alice_raw))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        body = response.json()
        token = Token.objects.get(pk=body['id'])
        self.assertEqual(token.hash_token, sha256_hex(body['token']))
        self.assertEqual(token.album, self.album)
        self.assertEqual(token.created_by, self.alice)
        self.assertTrue(token.can_write)
        self.assertFalse(token.can_read)
        self.assertEqual(token.issued_through.name, 'alice')
        self.assertIsNone(token.issued_via)

    def test_requires_can_create_token(self):
        self.assertEqual(self.create_token(self.auth(self.member_raw)).status_code, HTTPStatus.FORBIDDEN)

    def test_album_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.create_token(self.auth(self.outsider_raw)).status_code, HTTPStatus.NOT_FOUND)

    def test_anonymous_caller_answers_401(self):
        self.assertEqual(self.create_token({}).status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_token_needs_a_permission(self):
        response = self.create_token(self.auth(self.alice_raw), can_write=False)

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertFalse(Token.objects.exists())

    def test_expiration_date_is_capped(self):
        for expiration_date in (timezone.now() - timedelta(days=1), timezone.now() + timedelta(days=400)):
            with self.subTest(expiration_date=expiration_date):
                response = self.create_token(self.auth(self.alice_raw), expiration_date=expiration_date.isoformat())

                self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_reading_a_sub_album_requires_download_on_its_parents(self):
        sub_album = Album.objects.create(name='Sub', category='algorithm', project=self.project, parent=self.album)
        AlbumMembership.objects.create(album=sub_album, user=self.alice, can_create_token=True)

        response = self.create_token(self.auth(self.alice_raw), album=sub_album, can_read=True)

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_the_album_token_page_shows_the_application_that_holds_the_token(self):
        self.create_token(self.auth(self.alice_access_raw))
        self.client.force_login(self.alice)

        response = self.client.get(reverse('album_tokens', args=[self.album.album_id]))

        self.assertContains(response, 'For alice, via job-manager')


class TestRevokeAlbumToken(ApiTestCase):
    def setUp(self):
        self.token_id = self.create_token(self.auth(self.alice_raw)).json()['id']

    def revoke(self, headers: dict, album: Album | None = None, token_id: int | None = None):
        return self.client.delete(f'/api/v1/albums/{(album or self.album).album_id}/tokens/{token_id or self.token_id}/', **headers)

    def test_revokes_the_token_and_again_changes_nothing(self):
        for _ in range(2):
            self.assertEqual(self.revoke(self.auth(self.alice_raw)).status_code, HTTPStatus.NO_CONTENT)

            self.assertEqual(Token.objects.get(pk=self.token_id).status, Token.Status.REVOKED)

    def test_requires_can_create_token(self):
        self.assertEqual(self.revoke(self.auth(self.member_raw)).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.revoke(self.auth(self.outsider_raw)).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self.revoke({}).status_code, HTTPStatus.UNAUTHORIZED)

    def test_token_of_another_album_is_not_revoked(self):
        AlbumMembership.objects.filter(album=self.other_album, user=self.alice).update(can_create_token=True)

        self.assertEqual(self.revoke(self.auth(self.alice_raw), album=self.other_album).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(Token.objects.get(pk=self.token_id).status, Token.Status.ACTIVE)


class TestAlbumFilters(ApiTestCase):
    def album_names(self, query: str, headers: dict) -> list[str]:
        response = self.client.get(f'/api/v1/albums/{query}', **headers)
        self.assertEqual(response.status_code, HTTPStatus.OK)
        return [album['name'] for album in response.json()['items']]

    def test_albums_where_the_caller_holds_every_permission_given(self):
        headers = self.auth(self.alice_raw)

        self.assertEqual(self.album_names('', headers), ['Other Album', 'Read-only Album', 'Tokens Album'])
        self.assertEqual(self.album_names('?permission=can_upload', headers), ['Other Album', 'Tokens Album'])
        self.assertEqual(self.album_names('?permission=can_upload&permission=can_create_token', headers), ['Tokens Album'])

    def test_anonymous_caller_answers_401(self):
        Album.objects.filter(pk=self.album.pk).update(public=True)

        response = self.client.get('/api/v1/albums/?permission=can_upload')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')

    def test_unknown_permission_is_refused(self):
        response = self.client.get('/api/v1/albums/?permission=can_fly', **self.auth(self.alice_raw))

        self.assertEqual(response.status_code, HTTPStatus.UNPROCESSABLE_ENTITY)

    def test_series_carry_their_study_and_filter_on_modality(self):
        study = Study.objects.create(orthanc_id='study-1', uid='1.2.3', date=date(2024, 5, 6))
        undated = Study.objects.create(orthanc_id='study-2', uid='1.2.4')
        self.album.series.add(
            Series.objects.create(orthanc_id='series-ct', uid='1.2.3.1', modality='CT', study=study),
            Series.objects.create(orthanc_id='series-mr', uid='1.2.3.2', modality='MR', study=study),
            Series.objects.create(orthanc_id='series-ct-2', uid='1.2.4.1', modality='CT', study=undated),
        )

        response = self.client.get(f'/api/v1/albums/{self.album.album_id}/series/?modality=CT', **self.auth(self.alice_raw))

        series = {item['uid']: (item['modality'], item['study_uid'], item['study_date']) for item in response.json()['items']}
        self.assertEqual(series, {'1.2.3.1': ('CT', '1.2.3', '2024-05-06'), '1.2.4.1': ('CT', '1.2.4', None)})


class TestAccessTokens(ApiTestCase):
    """The access token of an application signed in with Isengard: the user's own rights, limited by the token's scopes."""

    def test_the_application_sees_what_the_user_sees(self):
        response = self.client.get('/api/v1/albums/?permission=can_upload', **self.auth(self.member_access_raw))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual([album['name'] for album in response.json()['items']], ['Tokens Album'])

    def test_a_token_created_with_an_access_token_is_the_users_and_records_the_application(self):
        response = self.create_token(self.auth(self.alice_access_raw))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        token = Token.objects.get(pk=response.json()['id'])
        self.assertEqual(token.created_by, self.alice)
        self.assertEqual(token.issued_via, self.application)
        self.assertIsNone(token.issued_through)

    def test_the_users_permissions_apply(self):
        self.assertEqual(self.create_token(self.auth(self.member_access_raw)).status_code, HTTPStatus.FORBIDDEN)

    def test_revokes_with_the_album_tokens_scope(self):
        token_id = self.create_token(self.auth(self.alice_access_raw)).json()['id']

        response = self.client.delete(f'/api/v1/albums/{self.album.album_id}/tokens/{token_id}/', **self.auth(self.alice_access_raw))

        self.assertEqual(response.status_code, HTTPStatus.NO_CONTENT)
        self.assertEqual(Token.objects.get(pk=token_id).status, Token.Status.REVOKED)

    def test_every_call_requires_the_read_scope(self):
        _, raw = create_access_token(self.alice, self.application, scope='openid profile email')

        self.assertEqual(self.client.get('/api/v1/albums/', **self.auth(raw)).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.client.get('/api/v1/projects/', **self.auth(raw)).status_code, HTTPStatus.FORBIDDEN)

    def test_album_tokens_require_their_scope(self):
        _, raw = create_access_token(self.alice, self.application, scope='openid albums:read')
        token_id = self.create_token(self.auth(self.alice_raw)).json()['id']

        self.assertEqual(self.create_token(self.auth(raw)).status_code, HTTPStatus.FORBIDDEN)
        response = self.client.delete(f'/api/v1/albums/{self.album.album_id}/tokens/{token_id}/', **self.auth(raw))
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(Token.objects.filter(album=self.album).count(), 1)
        self.assertEqual(Token.objects.get(pk=token_id).status, Token.Status.ACTIVE)

    def test_an_expired_token_or_an_inactive_user_answers_401(self):
        _, expired_raw = create_access_token(self.alice, self.application, expires_in=timedelta(seconds=-1))
        User.objects.filter(pk=self.member.pk).update(is_active=False)

        for raw in (expired_raw, self.member_access_raw):
            with self.subTest(raw=raw):
                self.assertEqual(self.client.get('/api/v1/albums/', **self.auth(raw)).status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_revoked_token_answers_401(self):
        self.alice_access_token.revoke()

        self.assertEqual(self.client.get('/api/v1/albums/', **self.auth(self.alice_access_raw)).status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_token_without_a_user_answers_401(self):
        # Client credentials: the application alone, for no user.
        _, raw = create_access_token(None, self.application)

        self.assertEqual(self.client.get('/api/v1/albums/', **self.auth(raw)).status_code, HTTPStatus.UNAUTHORIZED)

    def test_the_delegation_header_is_ignored(self):
        response = self.client.get('/api/v1/albums/?permission=can_upload', HTTP_X_ACT_AS_USER='alice', **self.auth(self.member_access_raw))

        self.assertEqual([album['name'] for album in response.json()['items']], ['Tokens Album'])


class TestRevokeOwnToken(ApiTestCase):
    """``DELETE /api/v1/album-tokens/self/``: an album token revokes itself, with no user's token."""

    def setUp(self):
        body = self.create_token(self.auth(self.alice_access_raw)).json()
        self.token_id, self.raw = body['id'], body['token']

    def revoke_self(self, raw: str):
        return self.client.delete('/api/v1/album-tokens/self/', **self.auth(raw))

    def test_revokes_itself_and_stops_authenticating_on_dicomweb(self):
        response = self.revoke_self(self.raw)

        self.assertEqual(response.status_code, HTTPStatus.NO_CONTENT)
        self.assertEqual(Token.objects.get(pk=self.token_id).status, Token.Status.REVOKED)
        self.assertEqual(self.client.post('/api/dicomweb/studies', **self.auth(self.raw)).status_code, HTTPStatus.UNAUTHORIZED)

    def test_a_revoked_or_expired_token_answers_204_again(self):
        self.revoke_self(self.raw)
        self.assertEqual(self.revoke_self(self.raw).status_code, HTTPStatus.NO_CONTENT)

        _, expired_raw = self.create_expired_token()
        self.assertEqual(self.revoke_self(expired_raw).status_code, HTTPStatus.NO_CONTENT)

    def test_an_unknown_token_or_a_users_token_answers_401(self):
        for raw in ('unknown', self.alice_raw, self.alice_access_raw, ''):
            with self.subTest(raw=raw):
                self.assertEqual(self.revoke_self(raw).status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.client.delete('/api/v1/album-tokens/self/').status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(Token.objects.get(pk=self.token_id).status, Token.Status.ACTIVE)

    def create_expired_token(self) -> tuple[Token, str]:
        raw = 'expired-album-token'
        token = Token.objects.create(
            hash_token=sha256_hex(raw), description='expired', album=self.album, created_by=self.alice, can_write=True, expiration_date=timezone.now() - timedelta(days=1)
        )
        return token, raw
