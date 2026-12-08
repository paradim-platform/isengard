"""REST API v1: creating a root album, changing an album's details, the series of a study, the album tokens, and ``/me/``."""

from datetime import timedelta
from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Keyword, Project, ProjectMembership, Token
from apps.albums.models.user_token import UserToken
from apps.api.tests.oauth import create_access_token, register_application
from apps.core.models import Series, Study

User = get_user_model()


class ApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Managed Project')
        cls.other_project = Project.objects.create(name='Other Project')
        cls.album = Album.objects.create(name='Source', category='acquisition', project=cls.project, description='Before')
        cls.album.keywords.set([Keyword.objects.create(name='MRI')])

        cls.project_steward = User.objects.create_user(username='steward', password='x', email='steward@example.org', first_name='Sam', last_name='Steward')
        cls.album_steward = User.objects.create_user(username='album_steward', password='x')
        cls.manager = User.objects.create_user(username='manager', password='x')
        cls.member = User.objects.create_user(username='member', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        cls.root = User.objects.create_superuser(username='root', password='x')
        cls.project.stewards.add(cls.project_steward)
        cls.album.stewards.add(cls.album_steward)
        for user in (cls.album_steward, cls.manager, cls.member):
            ProjectMembership.objects.create(project=cls.project, user=user)
        AlbumMembership.objects.create(album=cls.album, user=cls.manager, can_manage_members=True, can_create_token=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.member, can_download=True)

        cls.raw = {user.username: UserToken.create_token(user, name=f'{user.username} token')[1] for user in User.objects.all()}
        cls.application = register_application('job-manager')

    def auth(self, username: str) -> dict:
        return {'HTTP_AUTHORIZATION': f'Bearer {self.raw[username]}'}

    @staticmethod
    def bearer(raw: str) -> dict:
        return {'HTTP_AUTHORIZATION': f'Bearer {raw}'}


class TestCreateAlbum(ApiTestCase):
    def create(self, headers: dict, project: Project | None = None, **payload):
        body = {'name': 'Cohort 2026', 'category': 'acquisition'} | payload
        return self.client.post(f'/api/v1/projects/{(project or self.project).id}/albums/', body, content_type='application/json', **headers)

    def test_a_project_steward_creates_a_root_album_and_becomes_its_steward(self):
        response = self.create(
            self.auth('steward'),
            description='**Glioma** cohort',
            keywords=['brain', 'mri'],
            license='CC BY 4.0',
            reference='10.1234/abcd',
            contact_email='team@example.org',
        )

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        body = response.json()
        album = Album.objects.get(album_id=body['album_id'])
        self.assertEqual((album.project, album.parent, album.category), (self.project, None, Album.Category.ACQUISITION))
        self.assertEqual(list(album.stewards.all()), [self.project_steward])
        # An existing keyword is reused, whatever its case.
        self.assertEqual(sorted(body['keywords']), ['MRI', 'brain'])
        self.assertEqual(Keyword.objects.filter(name__iexact='mri').count(), 1)
        self.assertEqual((body['license'], body['reference'], body['contact_email']), ('CC BY 4.0', '10.1234/abcd', 'team@example.org'))
        self.assertIsNone(body['parent_album_id'])

    def test_only_the_project_stewards_create_one(self):
        for username in ('album_steward', 'manager', 'member'):
            with self.subTest(username=username):
                self.assertEqual(self.create(self.auth(username)).status_code, HTTPStatus.FORBIDDEN)
        self.assertFalse(Album.objects.filter(name='Cohort 2026').exists())

    def test_a_project_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.create(self.auth('steward'), project=self.other_project).status_code, HTTPStatus.NOT_FOUND)

    def test_a_superuser_who_is_not_a_project_steward_is_not_made_steward(self):
        response = self.create(self.auth('root'))

        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertFalse(Album.objects.get(album_id=response.json()['album_id']).stewards.exists())

    def test_a_name_taken_in_the_project_answers_409(self):
        self.assertEqual(self.create(self.auth('steward'), name='Source').status_code, HTTPStatus.CONFLICT)

    def test_invalid_payloads_answer_422(self):
        for payload in ({'category': 'snapshot'}, {'name': ''}, {'contact_email': 'not an email'}, {'keywords': ['x' * 65]}, {'keywords': [f'k{i}' for i in range(21)]}):
            with self.subTest(payload=payload):
                self.assertEqual(self.create(self.auth('steward'), **payload).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.assertEqual(self.project.albums.count(), 1)

    def test_an_application_needs_the_albums_write_scope(self):
        _, read_only = create_access_token(self.project_steward, self.application, scope='albums:read')
        _, writer = create_access_token(self.project_steward, self.application, scope='albums:read albums:write')

        self.assertEqual(self.create(self.bearer(read_only)).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.create(self.bearer(writer)).status_code, HTTPStatus.CREATED)

    def test_anonymous_caller_answers_401(self):
        self.assertEqual(self.create({}).status_code, HTTPStatus.UNAUTHORIZED)


class TestUpdateAlbum(ApiTestCase):
    def patch(self, headers: dict, album: Album | None = None, **payload):
        return self.client.patch(f'/api/v1/albums/{(album or self.album).album_id}/', payload, content_type='application/json', **headers)

    def test_an_administrator_changes_the_details_sent_and_keeps_the_others(self):
        for username in ('album_steward', 'steward', 'root'):
            with self.subTest(username=username):
                response = self.patch(self.auth(username), description=f'By {username}', license='CC0')

                self.assertEqual(response.status_code, HTTPStatus.OK)
                self.album.refresh_from_db()
                self.assertEqual((self.album.description, self.album.license, self.album.name, self.album.category), (f'By {username}', 'CC0', 'Source', 'acquisition'))
                self.assertEqual(response.json()['keywords'], ['MRI'])

    def test_the_keywords_are_replaced(self):
        response = self.patch(self.auth('album_steward'), keywords=['CT', 'lung'])

        self.assertEqual(sorted(response.json()['keywords']), ['CT', 'lung'])
        self.assertEqual(sorted(self.album.keywords.values_list('name', flat=True)), ['CT', 'lung'])

    def test_a_member_without_manage_settings_is_refused(self):
        for username in ('manager', 'member'):
            with self.subTest(username=username):
                self.assertEqual(self.patch(self.auth(username), description='Changed').status_code, HTTPStatus.FORBIDDEN)
        self.album.refresh_from_db()
        self.assertEqual(self.album.description, 'Before')

    def test_an_album_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.patch(self.auth('outsider'), description='Changed').status_code, HTTPStatus.NOT_FOUND)

    def test_a_name_taken_in_the_project_answers_409(self):
        Album.objects.create(name='Taken', category='acquisition', project=self.project)

        self.assertEqual(self.patch(self.auth('album_steward'), name='Taken').status_code, HTTPStatus.CONFLICT)

    def test_invalid_changes_answer_422(self):
        for payload in ({'category': 'snapshot'}, {'name': ''}, {'name': None}, {'contact_email': 'nope'}):
            with self.subTest(payload=payload):
                self.assertEqual(self.patch(self.auth('album_steward'), **payload).status_code, HTTPStatus.UNPROCESSABLE_ENTITY)
        self.album.refresh_from_db()
        self.assertEqual((self.album.name, self.album.category), ('Source', 'acquisition'))

    def test_a_frozen_album_keeps_the_snapshot_category(self):
        frozen = Album.objects.create(name='Frozen', category='snapshot', project=self.project, frozen_at=timezone.now())

        response = self.patch(self.auth('steward'), album=frozen, category='human', description='Frozen in 2026')

        self.assertEqual(response.status_code, HTTPStatus.OK)
        frozen.refresh_from_db()
        self.assertEqual((frozen.category, frozen.description), ('snapshot', 'Frozen in 2026'))

    def test_an_application_needs_the_albums_write_scope(self):
        _, raw = create_access_token(self.album_steward, self.application, scope='albums:read album-tokens:write')

        self.assertEqual(self.patch(self.bearer(raw), description='Changed').status_code, HTTPStatus.FORBIDDEN)


class TestStudySeries(ApiTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.study = Study.objects.create(orthanc_id='study-1', uid='1.2.3', patient_id='P1')
        cls.ct = Series.objects.create(orthanc_id='series-ct', uid='1.2.3.1', modality='CT', description='Chest', study=cls.study)
        cls.seg = Series.objects.create(orthanc_id='series-seg', uid='1.2.3.2', modality='SEG', description='Lungs', study=cls.study)
        cls.elsewhere = Series.objects.create(orthanc_id='series-other', uid='1.2.3.3', modality='MR', study=cls.study)
        cls.album.series.add(cls.ct)
        cls.results = Album.objects.create(name='Results', category='algorithm', project=cls.project, parent=cls.album)
        cls.results.series.add(cls.seg)
        AlbumMembership.objects.create(album=cls.results, user=cls.member)
        hidden = Album.objects.create(name='Hidden', category='acquisition', project=cls.project)
        hidden.series.add(cls.elsewhere)

    def series(self, album: Album, study_uid: str = '1.2.3', username: str = 'member', **params):
        return self.client.get(f'/api/v1/albums/{album.album_id}/studies/{study_uid}/series/', params, **self.auth(username))

    def test_lists_the_series_of_the_study_the_album_shows(self):
        response = self.series(self.album)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual([(item['uid'], item['study_uid'], item['inherited']) for item in response.json()], [('1.2.3.1', '1.2.3', False)])

    def test_a_sub_album_shows_the_series_of_its_parents_unless_own(self):
        self.assertEqual([(item['uid'], item['inherited']) for item in self.series(self.results).json()], [('1.2.3.1', True), ('1.2.3.2', False)])
        self.assertEqual([item['uid'] for item in self.series(self.results, own='true').json()], ['1.2.3.2'])

    def test_a_study_the_album_does_not_show_answers_404(self):
        Study.objects.create(orthanc_id='study-2', uid='9.9.9')

        for uid in ('9.9.9', 'unknown'):
            with self.subTest(uid=uid):
                self.assertEqual(self.series(self.album, study_uid=uid).status_code, HTTPStatus.NOT_FOUND)

    def test_an_album_the_caller_does_not_see_answers_404(self):
        self.assertEqual(self.series(self.album, username='outsider').status_code, HTTPStatus.NOT_FOUND)


class TestListAlbumTokens(ApiTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        now = timezone.now()
        cls.active = Token.objects.create(
            hash_token='a' * 64, description='Active', album=cls.album, created_by=cls.manager, can_read=True, expiration_date=now + timedelta(days=5)
        )
        cls.expired = Token.objects.create(
            hash_token='b' * 64, description='Expired', album=cls.album, created_by=cls.manager, can_write=True, expiration_date=now - timedelta(days=1)
        )
        cls.revoked = Token.objects.create(
            hash_token='c' * 64, description='Revoked', album=cls.album, created_by=cls.manager, can_read=True, status=Token.Status.REVOKED, expiration_date=now + timedelta(days=5)
        )
        other = Album.objects.create(name='Other', category='acquisition', project=cls.project)
        Token.objects.create(hash_token='d' * 64, description='Other album', album=other, created_by=cls.manager, can_read=True, expiration_date=now + timedelta(days=5))

    def tokens(self, username: str = 'manager', **params):
        return self.client.get(f'/api/v1/albums/{self.album.album_id}/tokens/', params, **self.auth(username))

    def test_lists_the_active_tokens_of_the_album(self):
        response = self.tokens()

        self.assertEqual(response.status_code, HTTPStatus.OK)
        body = response.json()
        self.assertEqual(body['count'], 1)
        (token,) = body['items']
        self.assertEqual((token['id'], token['description'], token['state'], token['created_by'], token['study_uid']), (self.active.id, 'Active', 'ACTIVE', 'manager', None))
        # Never the value, nor its digest.
        self.assertNotIn('token', token)
        self.assertNotIn('hash_token', token)
        self.assertNotIn('a' * 64, response.content.decode())

    def test_inactive_adds_the_expired_and_revoked_tokens(self):
        body = self.tokens(inactive='true').json()

        self.assertEqual({item['description']: item['state'] for item in body['items']}, {'Active': 'ACTIVE', 'Expired': 'EXPIRED', 'Revoked': 'REVOKED'})

    def test_requires_can_create_token(self):
        self.assertEqual(self.tokens('member').status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.tokens('outsider').status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self.tokens('album_steward').status_code, HTTPStatus.OK)

    def test_an_application_needs_the_album_tokens_write_scope(self):
        _, read_only = create_access_token(self.manager, self.application, scope='albums:read')
        _, writer = create_access_token(self.manager, self.application, scope='albums:read album-tokens:write')
        url = f'/api/v1/albums/{self.album.album_id}/tokens/'

        self.assertEqual(self.client.get(url, **self.bearer(read_only)).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.client.get(url, **self.bearer(writer)).status_code, HTTPStatus.OK)


class TestMe(ApiTestCase):
    def test_a_personal_token(self):
        response = self.client.get('/api/v1/me/', **self.auth('steward'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        body = response.json()
        token = UserToken.objects.get(user=self.project_steward)
        self.assertEqual(
            {key: body[key] for key in ('id', 'username', 'email', 'first_name', 'last_name', 'is_superuser')},
            {'id': self.project_steward.pk, 'username': 'steward', 'email': 'steward@example.org', 'first_name': 'Sam', 'last_name': 'Steward', 'is_superuser': False},
        )
        self.assertEqual((body['token']['kind'], body['token']['name'], body['token']['scopes']), ('personal', 'steward token', None))
        self.assertEqual(body['token']['expires_at'][:19], token.expiration_date.isoformat()[:19])

    def test_an_access_token_gives_its_application_and_scopes(self):
        _, raw = create_access_token(self.member, self.application, scope='openid albums:read albums:write')

        body = self.client.get('/api/v1/me/', **self.bearer(raw)).json()

        self.assertEqual(body['username'], 'member')
        self.assertEqual((body['token']['kind'], body['token']['name'], body['token']['scopes']), ('application', 'job-manager', ['albums:read', 'albums:write', 'openid']))

    def test_anonymous_caller_answers_401(self):
        self.assertEqual(self.client.get('/api/v1/me/').status_code, HTTPStatus.UNAUTHORIZED)
