"""The nginx directives that send the external viewer's frames straight from Orthanc (apps/external_viewer/nginx.py), written at start-up."""

import io
import re
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import resolve

from apps.dicomweb import nginx as dicomweb_nginx
from apps.external_viewer import nginx
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_OFF, EXTERNAL_VIEWER_ON, EXTERNAL_VIEWER_ORIGIN

ORTHANC_SETTINGS = {'ORTHANC_URL': 'http://orthanc.test:8042', 'ORTHANC_USERNAME': 'user', 'ORTHANC_PASSWORD': 'secret'}
FRAMES_ON = {**ORTHANC_SETTINGS, 'NGINX_FRAMES': True}

ALBUM = 'AbCd1234'
STUDY, SERIES, INSTANCE = '1.2.840.1', '1.2.840.1.2', '1.2.840.1.2.3'
FRAMES_URI = f'/dicomweb/{ALBUM}/wado/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/frames/1'


def _directives(conf: str) -> list[str]:
    return [line.strip() for line in conf.splitlines() if line.strip() and not line.strip().startswith('#')]


@override_settings(ORTHANC=FRAMES_ON, EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class TestServerConf(SimpleTestCase):
    def setUp(self):
        self.conf = nginx.server_conf()

    def frames_location(self) -> re.Pattern:
        """The frames location's regex, in Python's syntax for named groups."""
        regex = re.search(r'^location ~ "(\S+)" \{$', self.conf, re.MULTILINE).group(1)
        return re.compile(regex.replace('(?<', '(?P<'))

    def test_the_frames_of_an_instance_of_an_album_are_matched(self):
        match = self.frames_location().match(FRAMES_URI.replace('/frames/1', '/frames/1,2,10'))

        self.assertEqual(match.groupdict(), {'viewer_album': ALBUM, 'dicomweb_study': STUDY, 'dicomweb_series': SERIES, 'dicomweb_instance': INSTANCE, 'dicomweb_frames': '1,2,10'})

    def test_nothing_but_an_album_id_uids_and_frame_numbers_is_matched(self):
        for uri in (
            FRAMES_URI.replace(f'/{ALBUM}/', '/AbCd123/'),
            FRAMES_URI.replace(f'/{ALBUM}/', '/AbCd12345/'),
            FRAMES_URI.replace(f'/{ALBUM}/', '/AbCd-234/'),
            FRAMES_URI.replace('/wado/', '/qido/'),
            FRAMES_URI + '/',
            FRAMES_URI.replace('/frames/1', '/frames/a'),
            FRAMES_URI.replace(STUDY, '1..2'),
            FRAMES_URI.replace('/frames/1', '/metadata'),
            f'/dicomweb/{ALBUM}/frames-authorization/studies/{STUDY}/series/{SERIES}',
            f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/frames/1',
        ):
            with self.subTest(uri=uri):
                self.assertIsNone(self.frames_location().match(uri))

    def test_frames_come_from_the_dicomweb_plugin_with_orthanc_credentials(self):
        directives = _directives(self.conf)
        self.assertIn(
            'proxy_pass "http://orthanc_dicomweb/dicom-web/studies/$dicomweb_study/series/$dicomweb_series/instances/$dicomweb_instance/frames/$dicomweb_frames";',
            directives,
        )
        self.assertIn('proxy_set_header Authorization "Basic dXNlcjpzZWNyZXQ=";', directives)
        # OPTIONS too: nginx would otherwise switch the preflight to the limit_except block, which doesn't inherit its answer.
        self.assertIn('limit_except GET OPTIONS { deny all; }', directives)

    def test_nginx_asks_django_about_the_album_and_series_before_any_frame(self):
        directives = _directives(self.conf)
        self.assertIn('auth_request /_viewer_frames_authz;', directives)
        authz = next(d for d in directives if d.startswith('proxy_pass http://127.0.0.1:8000/'))
        path = authz.removeprefix('proxy_pass http://127.0.0.1:8000').removesuffix(';')
        match = resolve(path.replace('$viewer_album', ALBUM).replace('$dicomweb_study', STUDY).replace('$dicomweb_series', SERIES))

        self.assertEqual(match.url_name, 'external-viewer-frames-authorization')
        self.assertEqual(match.kwargs, {'album_id': ALBUM, 'study_uid': STUDY, 'series_uid': SERIES})

    def test_django_answer_is_kept_for_each_jwt_album_and_series_only(self):
        self.assertIn('proxy_cache_key "$http_authorization|$viewer_album|$dicomweb_study|$dicomweb_series";', _directives(self.conf))

    def test_any_refusal_or_failure_goes_to_django(self):
        directives = _directives(self.conf)
        self.assertIn('error_page 400 401 403 404 406 500 502 503 504 = @dicomweb_django;', directives)
        self.assertIn('proxy_intercept_errors on;', directives)

    def test_external_viewer_may_read_the_frames_and_their_timing(self):
        directives = _directives(self.conf)
        self.assertIn(f'add_header Access-Control-Allow-Origin "{EXTERNAL_VIEWER_ORIGIN}" always;', directives)
        self.assertIn(f'add_header Timing-Allow-Origin "{EXTERNAL_VIEWER_ORIGIN}" always;', directives)

    def test_only_isengard_cors_headers_reach_the_viewer(self):
        # Preprod's Orthanc sits behind an nginx adding Access-Control-Allow-Origin: *: with Isengard's, the browser saw two.
        directives = _directives(self.conf)
        self.assertIn('proxy_hide_header Access-Control-Allow-Origin;', directives)
        self.assertIn('proxy_hide_header Timing-Allow-Origin;', directives)

    def test_the_preflight_of_each_frame_is_answered_by_nginx(self):
        # A browser sends one before every frame URL (the Authorization header is not "simple"): Django would see each frame.
        preflight = re.search(r'if \(\$request_method = OPTIONS\) \{(.*?)\n    \}', self.conf, re.DOTALL).group(1)

        self.assertIn('return 204;', preflight)
        self.assertIn(f'add_header Access-Control-Allow-Origin "{EXTERNAL_VIEWER_ORIGIN}" always;', preflight)
        self.assertIn('add_header Access-Control-Allow-Headers "Authorization, Accept, Content-Type" always;', preflight)
        self.assertIn('add_header Access-Control-Max-Age "600" always;', preflight)


class TestOff(SimpleTestCase):
    def test_off_while_nginx_frames_or_the_external_viewer_is_off(self):
        for orthanc, viewer in ((ORTHANC_SETTINGS, EXTERNAL_VIEWER_ON), (FRAMES_ON, EXTERNAL_VIEWER_OFF)):
            with self.subTest(nginx_frames=orthanc.get('NGINX_FRAMES', False), viewer=bool(viewer['URL'])), override_settings(ORTHANC=orthanc, EXTERNAL_VIEWER=viewer):
                self.assertEqual(_directives(nginx.server_conf()), [])


@override_settings(ORTHANC=FRAMES_ON, EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class TestCommand(SimpleTestCase):
    def test_writes_the_external_viewer_frames_after_the_album_token_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            call_command('write_nginx_dicomweb_conf', directory, stdout=io.StringIO())

            self.assertEqual((Path(directory) / dicomweb_nginx.SERVER_CONF).read_text(), dicomweb_nginx.server_conf() + nginx.server_conf())
