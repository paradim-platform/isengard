"""The DICOMweb routes of the external viewer, /dicomweb/<album_id>/{qido,wado}/..., behind its JWT. Orthanc is stubbed."""

import json
import re
import time
from unittest.mock import AsyncMock, patch

import jwt
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import Resolver404, resolve, reverse
from pydicom import Dataset

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.core.models import Series, Study
from apps.core.services.ingestion import IngestResult
from apps.core.services.orthanc import OrthancUnavailable
from apps.core.tests.orthanc_stubs import studies_asked, studies_found
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON, EXTERNAL_VIEWER_ORIGIN, PUBLIC_URL
from apps.external_viewer.tokens import SCOPE_READ, SCOPE_WRITE, mint_viewer_jwt

STUDY_UID = '1.2.840.222222.1'
SERIES_UID_IN = '1.2.840.222222.1.1'  # in the album
SERIES_UID_OUT = '1.2.840.222222.1.2'  # same study, outside the album
OTHER_STUDY_UID = '1.2.840.222222.2'
OTHER_SERIES_UID = '1.2.840.222222.2.1'

FAKE_STUDY = {
    'MainDicomTags': {'StudyInstanceUID': STUDY_UID, 'StudyDate': '20260101'},
    'PatientMainDicomTags': {'PatientID': 'P001', 'PatientName': 'DOE^JANE'},
}
FAKE_INSTANCES = [{'ID': 'instance-1'}]
FAKE_TAGS = {'SOPInstanceUID': '1.2.840.222222.1.1.1', 'Modality': 'CT', 'SeriesInstanceUID': SERIES_UID_IN}


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class DicomwebJwtTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='JWT DICOMweb project')
        cls.album = Album.objects.create(name='JWT DICOMweb album', project=project)
        cls.other_album = Album.objects.create(name='Other album', project=project)
        cls.user = User.objects.create_user(username='reader', password='x')
        ProjectMembership.objects.create(project=project, user=cls.user)
        for album in (cls.album, cls.other_album):
            AlbumMembership.objects.create(album=album, user=cls.user)

        study = Study.objects.create(orthanc_id='orthanc-study', uid=STUDY_UID)
        series_in = Series.objects.create(orthanc_id='orthanc-series-in', uid=SERIES_UID_IN, study=study, modality='CT')
        series_out = Series.objects.create(orthanc_id='orthanc-series-out', uid=SERIES_UID_OUT, study=study, modality='MR')
        cls.album.series.add(series_in)
        cls.other_album.series.add(series_out)

    def setUp(self):
        self.token = mint_viewer_jwt(self.user, self.album, [SCOPE_READ])

    def get(self, path: str, token: str | None = None, album: Album | None = None, method: str = 'get', **headers):
        url = f'/dicomweb/{(album or self.album).album_id}/{path}'
        if token is not False:
            headers.setdefault('HTTP_AUTHORIZATION', f'Bearer {token or self.token}')
        headers.setdefault('HTTP_ACCEPT', 'application/dicom+json')
        return getattr(self.client, method)(url, **headers)

    def forged(self, **changes) -> str:
        now = int(time.time())
        claims = {
            'iss': PUBLIC_URL,
            'aud': f'{PUBLIC_URL}/dicomweb',
            'sub': str(self.user.pk),
            'iat': now,
            'exp': now + 3600,
            'jti': 'forged',
            'context': {'collection_id': self.album.album_id},
            'scope': 'dicomweb.read',
            **changes,
        }
        return jwt.encode(claims, EXTERNAL_VIEWER_ON['JWT_SECRET'], algorithm='HS256')

    # ------------------------------------------------------------------ served

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: FAKE_STUDY))
    def test_qido_studies_are_scoped_to_the_album(self, _):
        response = self.get('qido/studies')

        self.assertEqual(response.status_code, 200)
        (study,) = [Dataset.from_json(json.dumps(item)) for item in response.json()]
        self.assertEqual(study.StudyInstanceUID, STUDY_UID)
        self.assertEqual(study.NumberOfStudyRelatedSeries, 1)
        self.assertEqual(study.ModalitiesInStudy, 'CT')

    @patch('apps.core.services.orthanc.instance_tags', new_callable=AsyncMock, return_value=FAKE_TAGS)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock, return_value=FAKE_INSTANCES)
    def test_wado_series_metadata_is_served(self, *_):
        response = self.get(f'wado/studies/{STUDY_UID}/series/{SERIES_UID_IN}/metadata')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Dataset.from_json(json.dumps(response.json()[0])).Modality, 'CT')

    @patch('apps.core.services.orthanc.instance_tags', new_callable=AsyncMock, return_value=FAKE_TAGS)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock, return_value=FAKE_INSTANCES)
    def test_wado_study_metadata_leaves_out_the_series_of_another_album(self, series_instances, _):
        response = self.get(f'wado/studies/{STUDY_UID}/metadata')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([Dataset.from_json(json.dumps(item)).SeriesInstanceUID for item in response.json()], [SERIES_UID_IN])
        series_instances.assert_awaited_once_with('orthanc-series-in')

    def test_series_outside_the_album_is_not_served(self):
        response = self.get(f'wado/studies/{STUDY_UID}/series/{SERIES_UID_OUT}/metadata')

        self.assertEqual(response.status_code, 404)

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: FAKE_STUDY))
    def test_token_of_one_study_reads_that_study_only(self, studies_tags):
        other_study = Study.objects.create(orthanc_id='orthanc-other-study', uid=OTHER_STUDY_UID)
        self.album.series.add(Series.objects.create(orthanc_id='orthanc-other-series', uid=OTHER_SERIES_UID, study=other_study, modality='MR'))
        token = mint_viewer_jwt(self.user, self.album, [SCOPE_READ], [STUDY_UID])

        response = self.get('qido/studies', token)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([Dataset.from_json(json.dumps(item)).StudyInstanceUID for item in response.json()], [STUDY_UID])
        self.assertEqual(studies_asked(studies_tags), ['orthanc-study'])
        self.assertEqual(self.get(f'wado/studies/{OTHER_STUDY_UID}/series/{OTHER_SERIES_UID}/metadata', token).status_code, 404)
        self.assertEqual(self.get(f'qido/studies/{OTHER_STUDY_UID}/series', token).status_code, 404)

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: FAKE_STUDY))
    def test_token_of_several_studies_reads_them_only(self, studies_tags):
        second_study = Study.objects.create(orthanc_id='orthanc-second-study', uid='1.2.840.222222.3', patient_id='P001')
        self.album.series.add(Series.objects.create(orthanc_id='orthanc-second-series', uid='1.2.840.222222.3.1', study=second_study, modality='CT'))
        # Another study of the album, of the same patient, that the launch did not open.
        other_study = Study.objects.create(orthanc_id='orthanc-other-study', uid=OTHER_STUDY_UID, patient_id='P001')
        self.album.series.add(Series.objects.create(orthanc_id='orthanc-other-series', uid=OTHER_SERIES_UID, study=other_study, modality='MR'))
        token = mint_viewer_jwt(self.user, self.album, [SCOPE_READ], [STUDY_UID, second_study.uid])

        response = self.get('qido/studies', token)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(studies_asked(studies_tags)), ['orthanc-second-study', 'orthanc-study'])
        self.assertEqual(self.get(f'wado/studies/{OTHER_STUDY_UID}/series/{OTHER_SERIES_UID}/metadata', token).status_code, 404)
        self.assertEqual(self.get(f'qido/studies/{OTHER_STUDY_UID}/series', token).status_code, 404)

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: FAKE_STUDY))
    def test_head_is_a_read(self, _):
        self.assertEqual(self.get('qido/studies', method='head').status_code, 200)

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=OrthancUnavailable('down'))
    def test_orthanc_failure_is_a_dicom_json_error(self, _):
        response = self.get('qido/studies')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response['Content-Type'], 'application/dicom+json')

    # ------------------------------------------------------------------ 401

    def test_missing_or_malformed_authorization_is_401(self):
        for header in (None, '', 'Bearer', 'Bearer   ', f'Token {self.token}', f'bearer {self.token}'):
            with self.subTest(header=header):
                headers = {} if header is None else {'HTTP_AUTHORIZATION': header}
                response = self.get('qido/studies', token=False, **headers)

                self.assertEqual(response.status_code, 401)
                self.assertIn('Bearer', response['WWW-Authenticate'])

    def test_expired_token_is_401(self):
        token = self.forged(iat=int(time.time()) - 7200, exp=int(time.time()) - 3600)

        response = self.get('qido/studies', token=token)

        self.assertEqual(response.status_code, 401)
        self.assertIn('expired', response.json()['reason'])

    def test_invalid_tokens_are_401(self):
        tokens = {
            'garbage': 'not.a.jwt',
            'other key': jwt.encode(jwt.decode(self.token, options={'verify_signature': False}), 'another-secret-of-at-least-32-chars!', algorithm='HS256'),
            'alg none': jwt.encode(jwt.decode(self.token, options={'verify_signature': False}), None, algorithm='none'),
            'other audience': self.forged(aud='https://isengard.example.org/api/v1'),
            'other issuer': self.forged(iss='https://evil.example.org'),
            'no context': self.forged(context=None),
        }
        for name, token in tokens.items():
            with self.subTest(name):
                self.assertEqual(self.get('qido/studies', token=token).status_code, 401)

    # ------------------------------------------------------------------ 403

    def test_token_of_another_album_is_403_even_when_its_user_sees_it(self):
        response = self.get('qido/studies', album=self.other_album)

        self.assertEqual(response.status_code, 403)

    def test_user_removed_from_the_album_after_the_launch_is_403(self):
        AlbumMembership.objects.filter(album=self.album, user=self.user).delete()

        self.assertEqual(self.get('qido/studies').status_code, 403)

    def test_deactivated_or_deleted_user_is_403(self):
        for change in ('deactivate', 'unknown user'):
            with self.subTest(change):
                token = self.token if change == 'deactivate' else self.forged(sub='999999')
                if change == 'deactivate':
                    User.objects.filter(pk=self.user.pk).update(is_active=False)

                self.assertEqual(self.get('qido/studies', token=token).status_code, 403)

    def test_token_for_an_album_that_no_longer_exists_is_403(self):
        token = mint_viewer_jwt(self.user, self.other_album, [SCOPE_READ])
        other_album_id = self.other_album.album_id
        self.other_album.delete()

        response = self.client.get(f'/dicomweb/{other_album_id}/qido/studies', HTTP_AUTHORIZATION=f'Bearer {token}')

        self.assertEqual(response.status_code, 403)

    # ------------------------------------------------------------------ methods, routing, CORS

    def test_other_methods_are_405(self):
        cases = {
            'qido/studies': ('put', 'GET, HEAD, POST, OPTIONS'),
            'qido/series': ('post', 'GET, HEAD, OPTIONS'),
            f'qido/studies/{STUDY_UID}': ('get', 'POST, OPTIONS'),
            'wado/studies': ('get', 'POST, OPTIONS'),
            f'wado/studies/{STUDY_UID}': ('delete', 'GET, HEAD, POST, OPTIONS'),
            f'wado/studies/{STUDY_UID}/series/{SERIES_UID_IN}/metadata': ('patch', 'GET, HEAD, OPTIONS'),
        }
        for path, (method, allowed) in cases.items():
            with self.subTest(path=path, method=method):
                response = self.get(path, method=method)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(response['Allow'], allowed)

    def test_preflight_is_answered_without_a_token(self):
        response = self.get(f'wado/studies/{STUDY_UID}/series/{SERIES_UID_IN}/metadata', token=False, method='options', HTTP_ORIGIN=EXTERNAL_VIEWER_ORIGIN)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['Access-Control-Allow-Origin'], EXTERNAL_VIEWER_ORIGIN)
        self.assertIn('Authorization', response['Access-Control-Allow-Headers'])
        self.assertIn('Accept', response['Access-Control-Allow-Headers'])
        self.assertIn('Content-Type', response['Access-Control-Allow-Headers'])
        self.assertIn('POST', response['Access-Control-Allow-Methods'])

    def test_errors_are_readable_by_external_viewer(self):
        response = self.get('qido/studies', token='not.a.jwt', HTTP_ORIGIN=EXTERNAL_VIEWER_ORIGIN)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response['Access-Control-Allow-Origin'], EXTERNAL_VIEWER_ORIGIN)

    def test_external_viewer_may_read_the_timing_of_its_requests(self):
        # Resource Timing hides a cross-origin request's timing without Timing-Allow-Origin: the viewer could not measure it.
        preflight = self.get('qido/studies', token=False, method='options', HTTP_ORIGIN=EXTERNAL_VIEWER_ORIGIN)
        refused = self.get('qido/studies', token='not.a.jwt', HTTP_ORIGIN=EXTERNAL_VIEWER_ORIGIN)

        for response in (preflight, refused):
            with self.subTest(status=response.status_code):
                self.assertEqual(response['Timing-Allow-Origin'], EXTERNAL_VIEWER_ORIGIN)

    def test_searches_are_under_qido_retrievals_under_wado_and_stores_under_both(self):
        root = f'/dicomweb/{self.album.album_id}'
        self.assertEqual(resolve(f'{root}/qido/studies').url_name, 'external-viewer-qido-studies')
        self.assertEqual(resolve(f'{root}/qido/series').url_name, 'external-viewer-qido-all-series')
        self.assertEqual(resolve(f'{root}/qido/studies/{STUDY_UID}').url_name, 'external-viewer-qido-study')
        self.assertEqual(resolve(f'{root}/wado/studies').url_name, 'external-viewer-wado-studies')
        self.assertEqual(resolve(f'{root}/wado/studies/{STUDY_UID}').url_name, 'external-viewer-wado-study')
        self.assertEqual(resolve(f'{root}/wado/studies/{STUDY_UID}/series/{SERIES_UID_IN}/instances/1.2/frames/1,2').url_name, 'external-viewer-wado-frames')
        for path in (f'qido/studies/{STUDY_UID}/series/{SERIES_UID_IN}/metadata', f'wado/studies/{STUDY_UID}/series'):
            with self.subTest(path=path), self.assertRaises(Resolver404):
                resolve(f'{root}/{path}')

    def test_every_route_requires_the_jwt(self):
        from django.urls import URLResolver, get_resolver

        (resolver,) = [p for p in get_resolver().url_patterns if isinstance(p, URLResolver) and str(p.pattern) == 'dicomweb/<str:album_id>/']
        samples = {'study_uid': STUDY_UID, 'series_uid': SERIES_UID_IN, 'instance_uid': '1.2.3', 'frames': '1'}
        routes = [
            (str(pattern.pattern), route) if isinstance(pattern, URLResolver) else ('', route)
            for pattern in resolver.url_patterns
            for route in (pattern.url_patterns if isinstance(pattern, URLResolver) else [pattern])
        ]
        self.assertEqual(len(routes), 17)
        for prefix, route in routes:
            path = route.pattern.regex.pattern.strip('^$')
            for name, value in samples.items():
                path = re.sub(rf'\(\?P<{name}>[^)]*\)', value, path)
            for method in ('GET', 'POST'):
                if method in route.callback.allowed_methods:
                    with self.subTest(route=f'{method} {prefix}{path}'):
                        self.assertEqual(self.get(f'{prefix}{path}', token=False, method=method.lower()).status_code, 401)

    def test_session_does_not_replace_the_token(self):
        self.client.force_login(self.user)

        self.assertEqual(self.get('qido/studies', token=False).status_code, 401)

    def test_existing_dicomweb_api_ignores_the_jwt(self):
        response = self.client.get(reverse('dicomweb-studies'), HTTP_AUTHORIZATION=f'Bearer {self.token}')

        self.assertEqual(response.status_code, 401)


STORED = IngestResult('1.2.840.10008.5.1.4.1.1.2', '1.2.840.222222.1.1.9', ok=True)


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
@patch('apps.dicomweb.api.stow.ingest_instance', new_callable=AsyncMock, return_value=STORED)
class DicomwebJwtStoreTests(TestCase):
    """STOW-RS with the external viewer JWT, on both roots. The ingestion itself is stubbed: it has its own tests."""

    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='JWT STOW project')
        cls.album = Album.objects.create(name='JWT STOW album', project=project)
        cls.uploader = User.objects.create_user(username='uploader', password='x')
        ProjectMembership.objects.create(project=project, user=cls.uploader)
        cls.membership = AlbumMembership.objects.create(album=cls.album, user=cls.uploader, can_upload=True)
        study = Study.objects.create(orthanc_id='orthanc-stow-study', uid=STUDY_UID)
        cls.album.series.add(Series.objects.create(orthanc_id='orthanc-stow-series', uid=SERIES_UID_IN, study=study, modality='CT'))

    def post(self, path: str, scopes=(SCOPE_READ, SCOPE_WRITE), client: Client | None = None):
        token = mint_viewer_jwt(self.uploader, self.album, scopes)
        return (client or self.client).post(
            f'/dicomweb/{self.album.album_id}/{path}', b'DICM-bytes', content_type='application/dicom', HTTP_AUTHORIZATION=f'Bearer {token}', HTTP_ACCEPT='application/dicom+json'
        )

    def test_push_is_accepted_on_both_roots(self, ingest):
        for path in ('qido/studies', 'wado/studies', f'qido/studies/{STUDY_UID}', f'wado/studies/{STUDY_UID}'):
            with self.subTest(path=path):
                ingest.reset_mock()

                response = self.post(path)

                self.assertEqual(response.status_code, 200)
                ingest.assert_awaited_once()
                self.assertEqual(ingest.await_args.kwargs['album'], self.album)

    def test_push_ingests_as_a_web_upload_of_the_user(self, ingest):
        self.post('wado/studies')

        self.assertEqual(ingest.await_args.kwargs['actor'], self.uploader)

    def test_push_into_a_study_passes_it_on(self, ingest):
        self.post(f'wado/studies/{STUDY_UID}')

        self.assertEqual(ingest.await_args.kwargs['study_uid'], STUDY_UID)

    def test_read_only_token_cannot_push(self, ingest):
        response = self.post('wado/studies', scopes=[SCOPE_READ])

        self.assertEqual(response.status_code, 403)
        self.assertIn('dicomweb.write', response.json()['reason'])
        ingest.assert_not_awaited()

    def test_user_who_lost_can_upload_cannot_push_with_an_older_token(self, ingest):
        AlbumMembership.objects.filter(pk=self.membership.pk).update(can_upload=False)

        response = self.post('qido/studies')

        self.assertEqual(response.status_code, 403)
        ingest.assert_not_awaited()

    def test_write_scope_alone_does_not_read(self, ingest):
        token = mint_viewer_jwt(self.uploader, self.album, [SCOPE_WRITE])

        response = self.client.get(f'/dicomweb/{self.album.album_id}/qido/studies', HTTP_AUTHORIZATION=f'Bearer {token}')

        self.assertEqual(response.status_code, 403)

    def test_push_needs_no_csrf_token(self, ingest):
        self.assertEqual(self.post('wado/studies', client=Client(enforce_csrf_checks=True)).status_code, 200)

    def test_push_into_a_study_outside_the_album_is_404(self, ingest):
        response = self.post('wado/studies/1.2.840.999')

        self.assertEqual(response.status_code, 404)
        ingest.assert_not_awaited()
