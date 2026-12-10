"""ARCH-1 (#106): every HTML endpoint, for every kind of user, and every identifier the client sends.

Expected answers (TEST-1, #108):
- anonymous: redirected to the login page;
- signed in but not allowed to see the album or project: 404, so that its existence is not revealed;
- allowed to see it, but without the required permission: 403;
- holding the permission (directly, through a group, as a steward or as a superuser): served.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import URLResolver, get_resolver, reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership, Token
from apps.albums.models.user_token import UserToken
from apps.albums.services.access import ADMIN
from apps.albums.tests.settings_data import album_settings_data, project_settings_data
from apps.core.models import Series, Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON

User = get_user_model()

LOGIN = 'login'
PROJECT_VIEW = 'project_view'
PROJECT_ADMIN = 'project_admin'
ALBUM_VIEW = 'album_view'

ANONYMOUS, OUTSIDER, MEMBER, DIRECT, GROUP_MEMBER, ALBUM_STEWARD, PROJECT_STEWARD, SUPERUSER = (
    'anonymous',
    'outsider',
    'member',
    'direct',
    'group_member',
    'album_steward',
    'project_steward',
    'superuser',
)
ALL_PERMISSIONS = dict.fromkeys(AlbumMembership.GRANTABLE_PERMISSIONS, True)

SERVED, LOGIN_REDIRECT, NOT_FOUND, FORBIDDEN = 'served', 'login redirect', '404', '403'


def expected_answer(actor: str, requirement: str) -> str:
    if actor == ANONYMOUS:
        return LOGIN_REDIRECT
    if requirement == LOGIN or actor == SUPERUSER:
        return SERVED
    if actor == OUTSIDER:
        return NOT_FOUND
    if requirement in (PROJECT_VIEW, ALBUM_VIEW):
        return SERVED
    if requirement == PROJECT_ADMIN:
        return SERVED if actor == PROJECT_STEWARD else FORBIDDEN
    if requirement == ADMIN:
        return SERVED if actor in (ALBUM_STEWARD, PROJECT_STEWARD) else FORBIDDEN
    return FORBIDDEN if actor == MEMBER else SERVED


@dataclass
class Endpoint:
    name: str
    requirement: str
    url: Callable[['AuthorizationTestCase'], str]
    method: str = 'get'
    data: Callable[['AuthorizationTestCase'], dict] = field(default=lambda t: {})


ENDPOINTS = [
    Endpoint('list_projects', LOGIN, lambda t: reverse('list_projects')),
    Endpoint('create_project', LOGIN, lambda t: reverse('create_project')),
    Endpoint('profile_tokens', LOGIN, lambda t: reverse('profile_tokens')),
    Endpoint('create_profile_token', LOGIN, lambda t: reverse('create_profile_token')),
    # The DICOMweb tokens the user created: their own only (test_profile_dicomweb_tokens.py).
    Endpoint('profile_dicomweb_tokens', LOGIN, lambda t: reverse('profile_dicomweb_tokens')),
    # Searches the albums the user sees only: an outsider gets an empty result, not a 404 (test_study_search.py).
    Endpoint('search_studies', LOGIN, lambda t: f'{reverse("search_studies")}?q=1.2'),
    Endpoint('list_project_albums', PROJECT_VIEW, lambda t: reverse('list_project_albums', args=[t.project.id])),
    Endpoint('edit_project', PROJECT_ADMIN, lambda t: reverse('edit_project', args=[t.project.id])),
    Endpoint('delete_project', PROJECT_ADMIN, lambda t: reverse('delete_project', args=[t.project.id]), 'post'),
    Endpoint('manage_project_members', PROJECT_ADMIN, lambda t: reverse('manage_project_members', args=[t.project.id])),
    Endpoint('create_album', PROJECT_ADMIN, lambda t: f'{reverse("create_album")}?project={t.project.id}'),
    Endpoint('album_studies', ALBUM_VIEW, lambda t: reverse('album_studies', args=[t.album.album_id])),
    # The "select all" of the album page: what the checkboxes of its rows carry, for every page.
    Endpoint('album_study_selection', ALBUM_VIEW, lambda t: reverse('album_study_selection', args=[t.album.album_id])),
    # The studies of a patient of the patient view (FEAT-07), loaded when its row is expanded.
    Endpoint('album_patient_studies', ALBUM_VIEW, lambda t: f'{reverse("album_patient_studies", args=[t.album.album_id])}?patient={t.study.patient_id}'),
    Endpoint('study_series', ALBUM_VIEW, lambda t: reverse('study_series', args=[t.album.album_id, t.study.orthanc_id])),
    Endpoint('open_viewer', ALBUM_VIEW, lambda t: reverse('open_viewer', args=[t.album.album_id, t.study.orthanc_id])),
    # The eye icon of a patient of the patient view: its studies together in the external viewer.
    Endpoint('open_patient_viewer', ALBUM_VIEW, lambda t: f'{reverse("open_patient_viewer", args=[t.album.album_id])}?patient={t.study.patient_id}'),
    # apps/external_viewer: the matrix runs with the external viewer configured (EXTERNAL_VIEWER_ON).
    Endpoint('launch_external_viewer', ALBUM_VIEW, lambda t: reverse('launch_external_viewer', args=[t.album.album_id])),
    Endpoint('study_tags', ALBUM_VIEW, lambda t: reverse('study_tags', args=[t.album.album_id, t.study.orthanc_id])),
    Endpoint('series_tags', ALBUM_VIEW, lambda t: reverse('series_tags', args=[t.album.album_id, t.series.orthanc_id])),
    Endpoint('series_tag_instances', ALBUM_VIEW, lambda t: reverse('series_tag_instances', args=[t.album.album_id, t.series.orthanc_id])),
    Endpoint('instance_tags', ALBUM_VIEW, lambda t: reverse('instance_tags', args=[t.album.album_id, t.series.orthanc_id, 'instance-matrix'])),
    # A bookmark of the user, which grants nothing: whoever sees the album may star it.
    Endpoint('favorite_album', ALBUM_VIEW, lambda t: reverse('favorite_album', args=[t.album.album_id]), 'post', lambda t: {'favorite': '1'}),
    Endpoint('album_storage', ALBUM_VIEW, lambda t: reverse('album_storage', args=[t.album.album_id])),
    Endpoint('get_copy_destination_albums', ALBUM_VIEW, lambda t: reverse('get_copy_destination_albums', args=[t.project.id, t.album.album_id])),
    # The settings page opens to whoever manages the settings or the members (test_settings_permission.py): the member holding
    # neither gets a 403, the others are served.
    Endpoint('edit_album', AlbumMembership.Permissions.CAN_MANAGE_MEMBERS, lambda t: reverse('edit_album', args=[t.album.album_id])),
    Endpoint('edit_album', AlbumMembership.Permissions.CAN_MANAGE_MEMBERS, lambda t: reverse('edit_album', args=[t.album.album_id]), 'post'),
    Endpoint('create_sub_album', AlbumMembership.Permissions.CAN_CREATE_SUBALBUM, lambda t: reverse('create_sub_album', args=[t.album.album_id])),
    Endpoint('delete_album', ADMIN, lambda t: reverse('delete_album', args=[t.album.album_id]), 'post'),
    Endpoint('freeze_album', ADMIN, lambda t: reverse('freeze_album', args=[t.album.album_id])),
    # A new album of the project: its stewards only, not those of the album (who see it, hence a 403).
    Endpoint('duplicate_album', PROJECT_ADMIN, lambda t: reverse('duplicate_album', args=[t.album.album_id])),
    Endpoint(
        'duplicate_album',
        PROJECT_ADMIN,
        lambda t: reverse('duplicate_album', args=[t.album.album_id]),
        'post',
        lambda t: {'name': 'Matrix Album copy', 'category': 'acquisition'},
    ),
    # Only reads the caller's own upload job, whatever the album.
    Endpoint('upload_progress', LOGIN, lambda t: reverse('upload_progress', args=[t.album.album_id, '00000000-0000-0000-0000-000000000000'])),
    Endpoint('upload_dicom', AlbumMembership.Permissions.CAN_UPLOAD, lambda t: reverse('upload_dicom', args=[t.album.album_id]), 'post'),
    Endpoint('cancel_upload', AlbumMembership.Permissions.CAN_UPLOAD, lambda t: reverse('cancel_upload', args=[t.album.album_id]), 'post'),
    Endpoint('upload_finish', AlbumMembership.Permissions.CAN_UPLOAD, lambda t: reverse('upload_finish', args=[t.album.album_id, '00000000-0000-0000-0000-000000000000']), 'post'),
    Endpoint(
        'download_series',
        AlbumMembership.Permissions.CAN_DOWNLOAD,
        lambda t: reverse('download_series', args=[t.album.album_id]),
        'post',
        lambda t: {'selected_series_orthanc_ids': t.series.orthanc_id},
    ),
    Endpoint('export_album_csv', AlbumMembership.Permissions.CAN_EXPORT, lambda t: reverse('export_album_csv', args=[t.album.album_id])),
    Endpoint('export_album_xlsx', AlbumMembership.Permissions.CAN_EXPORT, lambda t: reverse('export_album_xlsx', args=[t.album.album_id])),
    Endpoint(
        'copy_data_to_album',
        AlbumMembership.Permissions.CAN_COPY_DATA,
        lambda t: reverse('copy_data_to_album', args=[t.album.album_id]),
        'post',
        lambda t: {'selected_series': t.series.uid, 'album_transfer': t.album.album_id},
    ),
    Endpoint(
        'remove_series_from_album',
        AlbumMembership.Permissions.CAN_REMOVE,
        lambda t: f'{reverse("remove_series_from_album", args=[t.album.album_id])}?{urlencode({"selected_series": t.series.uid})}',
        'delete',
    ),
    Endpoint('manage_album_members', AlbumMembership.Permissions.CAN_MANAGE_MEMBERS, lambda t: reverse('manage_album_members', args=[t.album.album_id])),
    Endpoint('album_tokens', AlbumMembership.Permissions.CAN_CREATE_TOKEN, lambda t: reverse('album_tokens', args=[t.album.album_id])),
    Endpoint('create_token', AlbumMembership.Permissions.CAN_CREATE_TOKEN, lambda t: reverse('create_token', args=[t.album.album_id])),
    Endpoint('revoke_token', AlbumMembership.Permissions.CAN_CREATE_TOKEN, lambda t: reverse('revoke_token', args=[t.album.album_id, t.token.id]), 'post'),
]


class AuthorizationTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Matrix Project')
        cls.album = Album.objects.create(name='Matrix Album', category='acquisition', project=cls.project)
        cls.study = Study.objects.create(orthanc_id='study-matrix', uid='1.2.3', patient_id='PAT-MATRIX')
        cls.series = Series.objects.create(orthanc_id='series-matrix', uid='1.2.3.1', modality='CT', study=cls.study)
        cls.album.series.add(cls.series)

        # Another project and album, which only the superuser sees: the source of the foreign identifiers.
        cls.other_project = Project.objects.create(name='Other Project')
        cls.other_album = Album.objects.create(name='Other Album', category='acquisition', project=cls.other_project)
        cls.foreign_study = Study.objects.create(orthanc_id='study-foreign', uid='1.2.9')
        cls.foreign_series = Series.objects.create(orthanc_id='series-foreign', uid='1.2.9.1', modality='MR', study=cls.foreign_study)
        cls.other_album.series.add(cls.foreign_series)

        cls.users = {name: User.objects.create_user(username=name, password='x') for name in (OUTSIDER, MEMBER, DIRECT, GROUP_MEMBER, ALBUM_STEWARD, PROJECT_STEWARD)}
        cls.users[SUPERUSER] = User.objects.create_superuser(username=SUPERUSER, password='x')
        cls.users[ANONYMOUS] = None

        cls.project.stewards.add(cls.users[PROJECT_STEWARD])
        cls.album.stewards.add(cls.users[ALBUM_STEWARD])
        team = Group.objects.create(name='team')
        cls.users[GROUP_MEMBER].groups.add(team)
        ProjectMembership.objects.create(project=cls.project, group=team)
        AlbumMembership.objects.create(album=cls.album, group=team, **ALL_PERMISSIONS)
        for name in (MEMBER, DIRECT, ALBUM_STEWARD):
            ProjectMembership.objects.create(project=cls.project, user=cls.users[name])
        AlbumMembership.objects.create(album=cls.album, user=cls.users[MEMBER])
        AlbumMembership.objects.create(album=cls.album, user=cls.users[DIRECT], **ALL_PERMISSIONS)

        target = User.objects.create_user(username='target', password='x')
        cls.target_project_membership = ProjectMembership.objects.create(project=cls.project, user=target)
        cls.target_membership = AlbumMembership.objects.create(album=cls.album, user=target)
        cls.foreign_membership = AlbumMembership.objects.create(album=cls.other_album, user=target)
        cls.foreign_project_membership = ProjectMembership.objects.create(project=cls.other_project, user=target)
        cls.token = Token.objects.create(hash_token='matrix', description='matrix', album=cls.album, created_by=cls.users[PROJECT_STEWARD])
        cls.foreign_token = Token.objects.create(hash_token='foreign', description='foreign', album=cls.other_album, created_by=target)
        cls.foreign_user_token, _ = UserToken.create_token(user=target, name='foreign')

    def setUp(self):
        async def archive(series_orthanc_ids):
            yield b'archive'

        for target, kwargs in (
            ('apps.core.services.orthanc.stream_archive', {'new': archive}),
            ('apps.core.services.orthanc.series_instances', {'new': AsyncMock(return_value=[{'ID': 'instance-matrix'}])}),
            ('apps.core.services.dicom_header.read_instance_header', {'new': AsyncMock(return_value={})}),
            ('apps.core.services.orthanc.render_thumbnail', {'new': AsyncMock(return_value=b'img')}),
            ('apps.core.services.orthanc.series_statistics', {'new': AsyncMock(return_value={'CountInstances': 1, 'DicomDiskSize': '10'})}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def request(self, actor: str | None, method: str, url: str, data: dict | None = None):
        """The request of ``actor`` (a key of ``users``), rolled back so that it changes nothing for the next one."""
        # A server error must fail the assertions instead of being raised into the test.
        client = Client(raise_request_exception=False)
        if self.users.get(actor) is not None:
            client.force_login(self.users[actor])
        with transaction.atomic():
            response = getattr(client, method)(url, data or {})
            transaction.set_rollback(True)
        response.close()
        return response

    def answer(self, response) -> str:
        if response.status_code == 302 and response.url.startswith(reverse('account_login')):
            return LOGIN_REDIRECT
        if response.status_code == 404:
            return NOT_FOUND
        if response.status_code == 403:
            return FORBIDDEN
        self.assertLess(response.status_code, 500)
        return SERVED


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class TestAuthorizationMatrix(AuthorizationTestCase):
    def test_every_endpoint_for_every_kind_of_user(self):
        for endpoint in ENDPOINTS:
            for actor in self.users:
                with self.subTest(endpoint=endpoint.name, actor=actor):
                    response = self.request(actor, endpoint.method, endpoint.url(self), endpoint.data(self))

                    self.assertEqual(self.answer(response), expected_answer(actor, endpoint.requirement))

    def test_every_album_and_project_route_is_in_the_matrix(self):
        routes = {p.name for p in get_resolver('apps.albums.urls').url_patterns} - {'index', 'revoke_profile_token', 'revoke_profile_dicomweb_token'}

        self.assertEqual(routes - {e.name for e in ENDPOINTS}, set())


class TestSignedThumbnail(AuthorizationTestCase):
    """PERF-06: the public thumbnail route (config/urls.py) serves only the signed URL the series list of a study issued, and
    only to the session it was issued to. Whoever sees the album gets a working URL; nobody else gets one, nor uses another's."""

    def test_every_kind_of_user(self):
        series_url = reverse('study_series', args=[self.album.album_id, self.study.orthanc_id])
        issued = {}
        for actor in self.users:
            with self.subTest(actor=actor):
                client = Client(raise_request_exception=False)
                if self.users[actor] is not None:
                    client.force_login(self.users[actor])
                response = client.get(series_url)
                if expected_answer(actor, ALBUM_VIEW) != SERVED:
                    self.assertNotEqual(self.answer(response), SERVED)
                    continue
                url = response.context['series'][0].thumbnail_url
                self.assertEqual(self.answer(client.get(url)), SERVED)
                issued[actor] = url
        # A URL issued to one session is refused to every other one, signed in or not.
        url = issued[DIRECT]
        for actor in self.users:
            if actor != DIRECT:
                with self.subTest(stolen_by=actor):
                    self.assertEqual(self.answer(self.request(actor, 'get', url)), FORBIDDEN)


class TestFrozenAlbum(AuthorizationTestCase):
    """A frozen album: adding or removing series is refused to everyone, superusers and stewards included."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.album.frozen_at = timezone.now()
        cls.album.save()

    def test_writes_are_forbidden_to_everyone(self):
        writes = [
            ('post', reverse('upload_dicom', args=[self.album.album_id]), {}),
            ('post', reverse('cancel_upload', args=[self.album.album_id]), {}),
            ('post', reverse('upload_finish', args=[self.album.album_id, '00000000-0000-0000-0000-000000000000']), {}),
            ('delete', f'{reverse("remove_series_from_album", args=[self.album.album_id])}?{urlencode({"selected_series": self.series.uid})}', {}),
            ('post', reverse('copy_data_to_album', args=[self.album.album_id]), {'selected_series': self.series.uid, 'album_transfer': self.album.album_id}),
        ]
        for actor in (SUPERUSER, PROJECT_STEWARD, ALBUM_STEWARD, DIRECT, GROUP_MEMBER):
            for method, url, data in writes:
                with self.subTest(actor=actor, url=url):
                    self.assertEqual(self.answer(self.request(actor, method, url, data)), FORBIDDEN)

    def test_reads_are_served(self):
        for actor in (SUPERUSER, ALBUM_STEWARD, DIRECT):
            with self.subTest(actor=actor):
                self.assertEqual(self.answer(self.request(actor, 'get', reverse('album_studies', args=[self.album.album_id]))), SERVED)


class TestForeignIdentifiers(AuthorizationTestCase):
    """Identifiers sent by the client, that belong to another album or project, are refused by a user holding every permission."""

    def assert_refused(self, method: str, url: str, data: dict | None = None, answer: str = NOT_FOUND):
        self.assertEqual(self.answer(self.request(DIRECT, method, url, data)), answer)

    def test_series_uid_of_another_album_is_not_copied(self):
        # A destination the user may copy to: the foreign series is what is refused.
        destination = Album.objects.create(name='Copy destination', category='acquisition', project=self.project)
        AlbumMembership.objects.create(album=destination, user=self.users[DIRECT], can_upload=True)

        self.assert_refused('post', reverse('copy_data_to_album', args=[self.album.album_id]), {'selected_series': self.foreign_series.uid, 'album_transfer': destination.album_id})
        self.assertFalse(destination.series.exists())

    def test_copy_destination_must_be_visible(self):
        self.assert_refused('post', reverse('copy_data_to_album', args=[self.album.album_id]), {'selected_series': self.series.uid, 'album_transfer': self.other_album.album_id})

    def test_copy_destination_requires_can_upload(self):
        destination = Album.objects.create(name='Read-only destination', category='acquisition', project=self.project)
        AlbumMembership.objects.create(album=destination, user=self.users[DIRECT], can_download=True)

        self.assert_refused(
            'post', reverse('copy_data_to_album', args=[self.album.album_id]), {'selected_series': self.series.uid, 'album_transfer': destination.album_id}, FORBIDDEN
        )
        self.assertFalse(destination.series.exists())

    def test_orthanc_id_of_another_album_is_not_downloaded(self):
        self.assert_refused('post', reverse('download_series', args=[self.album.album_id]), {'selected_series_orthanc_ids': self.foreign_series.orthanc_id})

    def test_series_uid_of_another_album_is_not_removed(self):
        url = reverse('remove_series_from_album', args=[self.album.album_id])
        self.assert_refused('delete', f'{url}?{urlencode({"selected_series": f"{self.series.uid},{self.foreign_series.uid}"})}')

        self.assertTrue(self.album.series.filter(pk=self.series.pk).exists())

    def test_study_of_another_album_is_not_shown(self):
        self.assert_refused('get', reverse('study_series', args=[self.album.album_id, self.foreign_study.orthanc_id]))

    def test_viewer_does_not_open_a_study_of_another_album(self):
        self.assert_refused('get', reverse('open_viewer', args=[self.album.album_id, self.foreign_study.orthanc_id]))

    def test_viewer_of_a_patient_does_not_open_their_studies_of_another_album(self):
        self.foreign_study.patient_id = 'PAT-FOREIGN'
        self.foreign_study.save()

        self.assert_refused('get', f'{reverse("open_patient_viewer", args=[self.album.album_id])}?patient=PAT-FOREIGN')

    def test_tags_of_a_series_of_another_album_are_not_shown(self):
        self.assert_refused('get', reverse('study_tags', args=[self.album.album_id, self.foreign_study.orthanc_id]))
        self.assert_refused('get', f'{reverse("study_tags", args=[self.album.album_id, self.study.orthanc_id])}?series={self.foreign_series.orthanc_id}')
        self.assert_refused('get', reverse('series_tags', args=[self.album.album_id, self.foreign_series.orthanc_id]))
        self.assert_refused('get', reverse('series_tag_instances', args=[self.album.album_id, self.foreign_series.orthanc_id]))
        self.assert_refused('get', reverse('instance_tags', args=[self.album.album_id, self.foreign_series.orthanc_id, 'instance-matrix']))

    def test_thumbnail_of_a_series_of_another_album_is_not_served(self):
        # No page issues its URL to this user, and one forged without the signature is refused.
        url = f'{reverse("series_thumbnail", args=[self.foreign_series.orthanc_id, 1])}?e=9999999999&s=forged'
        self.assert_refused('get', url, answer=FORBIDDEN)

    def test_token_of_another_album_is_not_revoked(self):
        self.assert_refused('post', reverse('revoke_token', args=[self.album.album_id, self.foreign_token.id]))

        self.foreign_token.refresh_from_db()
        self.assertTrue(self.foreign_token.is_valid_token)

    def test_membership_of_another_album_is_not_updated(self):
        data = album_settings_data(self.album, groups=[*self.album.memberships.filter(group__isnull=False), self.foreign_membership])
        data['group_can_upload'] = [self.foreign_membership.pk]

        # A user holding every permission, but not an admin: the foreign id is not a row of this album's table.
        response = self.request(DIRECT, 'post', reverse('edit_album', args=[self.album.album_id]), data)

        self.assertEqual(response.status_code, 400)

        self.foreign_membership.refresh_from_db()
        self.assertFalse(self.foreign_membership.can_upload)
        self.assertTrue(self.album.memberships.filter(user=self.users[MEMBER]).exists())

    def test_membership_of_another_project_is_not_kept_nor_revoked(self):
        self.client.force_login(self.users[PROJECT_STEWARD])
        data = project_settings_data(self.project, groups=[*self.project.memberships.filter(group__isnull=False), self.foreign_project_membership])

        response = self.client.post(reverse('edit_project', args=[self.project.id]), data)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(ProjectMembership.objects.filter(pk=self.foreign_project_membership.pk).exists())

    def test_album_is_not_created_in_a_project_the_user_does_not_administer(self):
        self.client.force_login(self.users[PROJECT_STEWARD])

        response = self.client.post(reverse('create_album'), {'project': self.other_project.id, 'name': 'Intruder', 'category': 'acquisition'})

        self.assertEqual(response.status_code, 404)
        self.assertFalse(Album.objects.filter(name='Intruder').exists())

    def test_dicomweb_token_of_another_user_is_not_revoked(self):
        self.assert_refused('post', reverse('revoke_profile_dicomweb_token', args=[self.foreign_token.id]))

        self.foreign_token.refresh_from_db()
        self.assertTrue(self.foreign_token.is_valid_token)

    def test_personal_token_of_another_user_is_not_revoked(self):
        self.assert_refused('post', reverse('revoke_profile_token', args=[self.foreign_user_token.id]))

        self.foreign_user_token.refresh_from_db()
        self.assertEqual(self.foreign_user_token.status, UserToken.Status.ACTIVE)


def _public_routes(patterns, prefix='') -> set[str]:
    routes = set()
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            routes |= _public_routes(pattern.url_patterns, prefix + str(pattern.pattern))
        elif not getattr(pattern.callback, 'login_required', True):
            routes.add(prefix + str(pattern.pattern))
    return routes


class TestLoginRequiredByDefault(TestCase):
    """LoginRequiredMiddleware protects every view; the public endpoints are an explicit, closed list."""

    # api/viewer-config, .well-known/dicomweb-launch and dicomweb/: the external viewer's configuration (launchToken), its discovery
    # document and DICOMweb (JWT), apps/external_viewer; every route
    # under dicomweb/ refuses a request without the JWT (test_every_route_requires_the_jwt). thumbnails/: a series thumbnail by its
    # signed URL, bound to the session it was issued to (TestSignedThumbnail). .well-known/security.txt: where to report a
    # vulnerability, read without an account (apps.core.tests.test_security_txt).
    PUBLIC_PREFIXES = (
        'accounts/',
        'i18n/',
        'api/v1/',
        'api/dicomweb/',
        'api/viewer-config',
        '.well-known/dicomweb-launch',
        '.well-known/security.txt',
        'dicomweb/',
        'thumbnails/',
        'health/',
        'admin/login/',
        '__reload__/',
    )
    # The OpenID Connect provider's endpoints called by the applications. The authorization page sends an anonymous user to
    # the login page itself (django-oauth-toolkit's LoginRequiredMixin, see apps.core.tests.test_oidc).
    PUBLIC_OIDC_ROUTES = {'o/authorize/', 'o/token/', 'o/revoke_token/', 'o/^\\.well-known/openid-configuration/?$', 'o/.well-known/jwks.json', 'o/userinfo/'}

    def test_only_the_listed_endpoints_are_public(self):
        public = _public_routes(get_resolver().url_patterns)

        self.assertEqual({route for route in public if not route.startswith(self.PUBLIC_PREFIXES)}, self.PUBLIC_OIDC_ROUTES)
        for prefix in ('accounts/', 'api/v1/', 'api/dicomweb/', 'api/viewer-config', '.well-known/dicomweb-launch', '.well-known/security.txt', 'dicomweb/', 'health/'):
            with self.subTest(prefix=prefix):
                self.assertTrue(any(route.startswith(prefix) for route in public))

    def test_a_view_without_any_decorator_requires_a_session(self):
        response = self.client.get(reverse('index'))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('account_login')))

    def test_token_authenticated_apis_answer_401_instead_of_redirecting(self):
        for url, headers in (('/api/v1/projects/', {'HTTP_AUTHORIZATION': 'Bearer wrong'}), ('/api/v1/albums/', {}), ('/api/dicomweb/studies', {})):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, **headers).status_code, 401)

    def test_public_endpoints_are_served_without_a_session(self):
        # The REST API itself answers 401 without a token (test above); its reference is public.
        for url in ('/api/v1/openapi.json', '/api/v1/docs/', '/api/dicomweb/', '/api/dicomweb/openapi.json', '/api/dicomweb/docs/', reverse('account_login')):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
