"""The nginx directives that send the DICOMweb frames straight from Orthanc (apps/dicomweb/nginx.py), written at start-up."""

import io
import logging
import re
import stat
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import resolve

from apps.dicomweb import nginx
from apps.dicomweb.api.wado import authorize_frames

ORTHANC_SETTINGS = {'ORTHANC_URL': 'http://orthanc.test:8042', 'ORTHANC_USERNAME': 'user', 'ORTHANC_PASSWORD': 'secret'}
ON = {**ORTHANC_SETTINGS, 'NGINX_FRAMES': True}

STUDY, SERIES, INSTANCE = '1.2.840.1', '1.2.840.1.2', '1.2.840.1.2.3'


def _directives(conf: str) -> list[str]:
    return [line.strip() for line in conf.splitlines() if line.strip() and not line.strip().startswith('#')]


@override_settings(ORTHANC=ON)
class TestServerConf(SimpleTestCase):
    def setUp(self):
        self.conf = nginx.server_conf()

    def frames_location(self) -> re.Pattern:
        """The frames location's regex, in Python's syntax for named groups."""
        regex = re.search(r'^location ~ "(\S+)" \{$', self.conf, re.MULTILINE).group(1)
        return re.compile(regex.replace('(?<', '(?P<'))

    def test_the_frames_of_an_instance_are_matched(self):
        for frames in ('1', '1,2,10'):
            with self.subTest(frames=frames):
                match = self.frames_location().match(f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/frames/{frames}')
                self.assertEqual(match.groupdict(), {'dicomweb_study': STUDY, 'dicomweb_series': SERIES, 'dicomweb_instance': INSTANCE, 'dicomweb_frames': frames})

    def test_nothing_but_uids_and_frame_numbers_reaches_orthanc(self):
        base = f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}'
        for uri in (
            f'{base}/frames/1/',
            f'{base}/frames/1,',
            f'{base}/frames/a',
            f'{base}/frames/1/rendered',
            f'{base}/metadata',
            f'/api/dicomweb/studies/1..2/series/{SERIES}/instances/{INSTANCE}/frames/1',
            f'/api/dicomweb/studies/.1/series/{SERIES}/instances/{INSTANCE}/frames/1',
            f'/api/dicomweb/studies/{STUDY}/series/{SERIES}./instances/{INSTANCE}/frames/1',
            f'/api/dicomweb/studies/{STUDY}%2F/series/{SERIES}/instances/{INSTANCE}/frames/1',
            f'/api/dicomweb/frames-authorization/studies/{STUDY}/series/{SERIES}',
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
        self.assertIn('proxy_set_header Cookie "";', directives)
        self.assertIn('limit_except GET { deny all; }', directives)

    def test_nginx_asks_django_about_the_series_before_any_frame(self):
        directives = _directives(self.conf)
        self.assertIn('auth_request /_dicomweb_authz;', directives)
        authz = next(d for d in directives if d.startswith('proxy_pass http://127.0.0.1:8000/'))
        path = authz.removeprefix('proxy_pass http://127.0.0.1:8000').removesuffix(';')
        match = resolve(path.replace('$dicomweb_study', STUDY).replace('$dicomweb_series', SERIES))

        self.assertEqual(match.func, authorize_frames)
        self.assertEqual(match.kwargs, {'study_uid': STUDY, 'series_uid': SERIES})

    def test_django_answer_is_kept_for_each_token_and_series_only(self):
        self.assertIn('proxy_cache_key "$http_authorization|$dicomweb_study|$dicomweb_series";', _directives(self.conf))

    def test_cors_headers_of_orthanc_never_reach_the_client(self):
        # Orthanc behind a proxy of its own may add some (Access-Control-Allow-Origin: *): CORS on Isengard's URLs is Isengard's.
        directives = _directives(self.conf)
        for header in (
            'Access-Control-Allow-Origin',
            'Access-Control-Allow-Credentials',
            'Access-Control-Allow-Methods',
            'Access-Control-Allow-Headers',
            'Access-Control-Expose-Headers',
            'Access-Control-Max-Age',
            'Timing-Allow-Origin',
        ):
            with self.subTest(header=header):
                self.assertIn(f'proxy_hide_header {header};', directives)

    def test_frames_are_gzipped_by_nginx_at_the_fastest_level(self):
        # Orthanc stores them uncompressed and never compresses a multipart answer itself.
        directives = _directives(self.conf)
        for directive in ('gzip on;', 'gzip_comp_level 1;', 'gzip_proxied any;', 'gzip_vary on;', 'gzip_types *;'):
            with self.subTest(directive=directive):
                self.assertIn(directive, directives)

    def test_any_refusal_or_failure_goes_to_django(self):
        directives = _directives(self.conf)
        self.assertIn('error_page 400 401 403 404 406 500 502 503 504 = @dicomweb_django;', directives)
        self.assertIn('proxy_intercept_errors on;', directives)
        self.assertIn('location @dicomweb_django {', directives)


@override_settings(ORTHANC=ON)
class TestHttpConf(SimpleTestCase):
    def test_keeps_django_answers_in_memory_only(self):
        """Their key holds the client's token: never written to disk."""
        cache_path = next(d for d in _directives(nginx.http_conf()) if d.startswith('proxy_cache_path'))
        self.assertTrue(cache_path.startswith('proxy_cache_path /dev/shm/'))
        self.assertIn('keys_zone=dicomweb_authz:', cache_path)

    def test_declares_orthanc_upstream(self):
        self.assertIn('upstream orthanc_dicomweb {', _directives(nginx.http_conf()))


@override_settings(ORTHANC=ORTHANC_SETTINGS)
class TestOff(SimpleTestCase):
    def test_off_by_default_every_frame_goes_to_django(self):
        self.assertEqual(_directives(nginx.http_conf()), _directives(nginx.access_log_conf()))
        self.assertEqual(_directives(nginx.server_conf()), [])


def _access_loggable(conf: str, status: int, uri: str) -> str:
    """The value nginx gives $access_loggable for a request: that of the first regex of the map that matches, else the default."""
    entries = re.findall(r'^\s*"~(.+)"\s+(\S+);$', conf, re.MULTILINE)
    return next((value for regex, value in entries if re.search(regex, f'{status} {uri}')), re.search(r'^\s*default\s+(\S+);$', conf, re.MULTILINE)[1])


class TestAccessLog(SimpleTestCase):
    """A viewer asks for every frame of a series, one request each: their lines in nginx's access log only at LOG_LEVEL=DEBUG."""

    FRAMES = (
        f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/frames/1',
        f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/frames/1,2,3',
        f'/dicomweb/Ab12Cd34/wado/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/frames/7',
    )
    OTHERS = (
        f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/metadata',
        f'/api/dicomweb/studies/{STUDY}/series/{SERIES}/instances/{INSTANCE}/rendered',
        f'/api/dicomweb/frames-authorization/studies/{STUDY}/series/{SERIES}',
        '/albums/Ab12Cd34/',
    )

    def _conf(self, level: int) -> str:
        previous = nginx.logger.level
        nginx.logger.setLevel(level)
        try:
            return nginx.access_log_conf()
        finally:
            nginx.logger.setLevel(previous)

    def test_frames_answered_are_not_logged_at_info(self):
        conf = self._conf(logging.INFO)
        for uri in self.FRAMES:
            for status in (200, 206, 304):
                with self.subTest(uri=uri, status=status):
                    self.assertEqual(_access_loggable(conf, status, uri), '0')

    def test_frames_answered_are_logged_at_debug(self):
        conf = self._conf(logging.DEBUG)
        for uri in self.FRAMES:
            with self.subTest(uri=uri):
                self.assertEqual(_access_loggable(conf, 200, uri), '1')

    def test_frames_that_fail_are_always_logged(self):
        conf = self._conf(logging.INFO)
        for status in (400, 401, 403, 404, 406, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.assertEqual(_access_loggable(conf, status, self.FRAMES[0]), '1')

    def test_other_requests_are_always_logged(self):
        conf = self._conf(logging.INFO)
        for uri in self.OTHERS:
            with self.subTest(uri=uri):
                self.assertEqual(_access_loggable(conf, 200, uri), '1')

    def test_defined_whether_nginx_sends_the_frames_or_not(self):
        """docker/nginx.conf's access_log reads $access_loggable: dicomweb_http.conf always defines it."""
        for orthanc in (ORTHANC_SETTINGS, ON):
            with self.subTest(nginx_frames=orthanc.get('NGINX_FRAMES', False)), override_settings(ORTHANC=orthanc):
                self.assertIn('map "$status $uri" $access_loggable {', _directives(nginx.http_conf()))


@override_settings(ORTHANC=ON)
class TestCommand(SimpleTestCase):
    def test_writes_both_files_for_the_container_user_only(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'nginx'
            call_command('write_nginx_dicomweb_conf', str(target), stdout=io.StringIO())

            for name, content in ((nginx.HTTP_CONF, nginx.http_conf()), (nginx.SERVER_CONF, nginx.server_conf())):
                with self.subTest(name=name):
                    path = target / name
                    self.assertEqual(path.read_text(), content)
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
