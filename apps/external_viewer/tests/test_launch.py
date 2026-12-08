import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project
from apps.core.models import Study
from apps.external_viewer import launch
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON
from apps.external_viewer.tokens import decode_viewer_jwt


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class LaunchCacheTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='launcher', password='x')
        cls.album = Album.objects.create(name='Launch album', project=Project.objects.create(name='Launch project'))

    async def test_configuration_has_the_fixed_format(self):
        config = await launch.consume_launch(await launch.create_launch(self.user, self.album))

        root = f'https://isengard.example.org/dicomweb/{self.album.album_id}'
        self.assertEqual(config['dicomweb'], {'qidoRoot': f'{root}/qido', 'wadoRoot': f'{root}/wado'})
        self.assertEqual(set(config), {'dicomweb', 'authorization'})
        self.assertEqual(set(config['authorization']), {'token', 'type'})
        self.assertEqual(config['authorization']['type'], 'Bearer')
        self.assertEqual(decode_viewer_jwt(config['authorization']['token'])['context'], {'collection_id': self.album.album_id})

    async def scope_of_launch(self, user) -> str:
        config = await launch.consume_launch(await launch.create_launch(user, self.album))
        return decode_viewer_jwt(config['authorization']['token'])['scope']

    async def test_reader_gets_the_read_scope_only(self):
        reader = await User.objects.acreate(username='reader')
        await AlbumMembership.objects.acreate(album=self.album, user=reader, can_download=True)

        self.assertEqual(await self.scope_of_launch(reader), 'dicomweb.read')

    async def test_user_who_may_upload_also_gets_the_write_scope(self):
        uploader = await User.objects.acreate(username='uploader')
        await AlbumMembership.objects.acreate(album=self.album, user=uploader, can_upload=True)
        steward = await User.objects.acreate(username='steward')
        await self.album.stewards.aadd(steward)

        for user in (uploader, steward):
            with self.subTest(user=user.username):
                self.assertEqual(await self.scope_of_launch(user), 'dicomweb.read dicomweb.write')

    async def test_launch_of_one_study_reads_it_only_and_never_pushes(self):
        steward = await User.objects.acreate(username='study-steward')
        await self.album.stewards.aadd(steward)
        study = await Study.objects.acreate(orthanc_id='orthanc-study', uid='1.2.840.444444.1')

        config = await launch.consume_launch(await launch.create_launch(steward, self.album, [study.uid]))

        claims = decode_viewer_jwt(config['authorization']['token'])
        self.assertEqual(claims['context'], {'collection_id': self.album.album_id, 'study_uid': study.uid})
        self.assertEqual(claims['scope'], 'dicomweb.read')

    async def test_launch_of_several_studies_reads_them_only_and_never_pushes(self):
        steward = await User.objects.acreate(username='patient-steward')
        await self.album.stewards.aadd(steward)

        config = await launch.consume_launch(await launch.create_launch(steward, self.album, ['1.2.840.2', '1.2.840.1']))

        claims = decode_viewer_jwt(config['authorization']['token'])
        self.assertEqual(claims['context'], {'collection_id': self.album.album_id, 'study_uids': ['1.2.840.2', '1.2.840.1']})
        self.assertEqual(claims['scope'], 'dicomweb.read')

    async def test_launch_token_is_a_uuid4(self):
        launch_token = await launch.create_launch(self.user, self.album)

        self.assertEqual(uuid.UUID(launch_token).version, 4)

    async def test_launch_token_is_used_once(self):
        launch_token = await launch.create_launch(self.user, self.album)

        self.assertIsNotNone(await launch.consume_launch(launch_token))
        self.assertIsNone(await launch.consume_launch(launch_token))

    def test_launch_token_waits_launch_ttl(self):
        async_to_sync(launch.create_launch)(self.user, self.album)

        with connection.cursor() as cursor:
            cursor.execute('SELECT expires FROM external_viewer_launch_cache')
            (expires,) = cursor.fetchone()
        if isinstance(expires, str):  # SQLite returns the text of the timestamp, in UTC
            expires = datetime.fromisoformat(expires)
        if timezone.is_naive(expires):
            expires = expires.replace(tzinfo=UTC)
        self.assertAlmostEqual((expires - timezone.now()).total_seconds(), 60, delta=5)

    async def test_unknown_or_malformed_launch_token_gives_nothing(self):
        for launch_token in (str(uuid.uuid4()), 'not-a-uuid', '', None, '../../etc'):
            with self.subTest(launch_token=launch_token):
                self.assertIsNone(await launch.consume_launch(launch_token))

    async def test_launch_token_is_read_in_any_uuid_spelling(self):
        launch_token = await launch.create_launch(self.user, self.album)

        self.assertIsNotNone(await launch.consume_launch(launch_token.upper()))

    @override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, 'LAUNCH_TTL': timedelta(seconds=-1)})
    async def test_expired_launch_token_gives_nothing(self):
        self.assertIsNone(await launch.consume_launch(await launch.create_launch(self.user, self.album)))


class ExternalViewerUrlTests(SimpleTestCase):
    def test_issuer_and_launch_token_are_added_to_the_query_string(self):
        iss = 'iss=https%3A%2F%2Fisengard.example.org'
        cases = {
            'https://viewer.example.org/': f'https://viewer.example.org/?{iss}&launchToken=abc',
            'https://viewer.example.org': f'https://viewer.example.org/?{iss}&launchToken=abc',
            'https://viewer.example.org/app/?lang=fr': f'https://viewer.example.org/app/?lang=fr&{iss}&launchToken=abc',
        }
        for url, expected in cases.items():
            with self.subTest(url=url), override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, 'URL': url}):
                self.assertEqual(launch.external_viewer_url('abc'), expected)

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    def test_study_is_added_as_study_instance_uids(self):
        self.assertEqual(
            launch.external_viewer_url('abc', study_uids=['1.2.840.1']),
            'https://viewer.example.org/?iss=https%3A%2F%2Fisengard.example.org&launchToken=abc&StudyInstanceUIDs=1.2.840.1',
        )

    @override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
    def test_studies_are_added_comma_separated_in_their_order(self):
        # The OHIF parameter: one value, the UIDs separated by commas (urlencode writes them %2C), the current study first.
        url = launch.external_viewer_url('abc', study_uids=['1.2.840.2', '1.2.840.1'])

        self.assertTrue(url.endswith('&StudyInstanceUIDs=1.2.840.2%2C1.2.840.1'))
        self.assertEqual(parse_qs(urlsplit(url).query)['StudyInstanceUIDs'], ['1.2.840.2,1.2.840.1'])

    @override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, 'PUBLIC_URL': 'https://isengard.example.org/'})
    def test_discovery_document_points_at_the_configuration_endpoint(self):
        self.assertEqual(
            launch.discovery_document(),
            {
                'issuer': 'https://isengard.example.org',
                'launch_endpoint': 'https://isengard.example.org/api/viewer-config',
                'scopes_supported': ['dicomweb.read', 'dicomweb.write'],
            },
        )

    def test_feature_needs_both_urls(self):
        for changes, expected in (({}, True), ({'URL': ''}, False), ({'PUBLIC_URL': ''}, False)):
            with self.subTest(changes=changes), override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, **changes}):
                self.assertIs(launch.enabled(), expected)
