"""nginx asks Django whether an external viewer JWT may read the frames of a series, then fetches them straight from Orthanc
(apps/external_viewer/nginx.py). Orthanc is stubbed."""

import time
from unittest.mock import AsyncMock, patch

import jwt
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.core.models import Series, Study
from apps.dicomweb.api.wado import FRAMES_AUTHORIZATION_TTL
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON, PUBLIC_URL
from apps.external_viewer.tokens import SCOPE_READ, mint_viewer_jwt

STUDY_UID = '1.2.840.444444.1'
SERIES_UID = '1.2.840.444444.1.1'
SERIES_OUT_UID = '1.2.840.444444.1.2'
OTHER_STUDY_UID = '1.2.840.444444.2'
OTHER_SERIES_UID = '1.2.840.444444.2.1'


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
@patch('apps.core.services.orthanc.is_only_series_with_uid', new_callable=AsyncMock, return_value=True)
class ViewerFramesAuthorizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Viewer frames')
        cls.album = Album.objects.create(name='Viewer frames album', project=project)
        cls.other_album = Album.objects.create(name='Other album', project=project)
        cls.user = User.objects.create_user(username='viewer-frames', password='x')
        ProjectMembership.objects.create(project=project, user=cls.user)
        for album in (cls.album, cls.other_album):
            AlbumMembership.objects.create(album=album, user=cls.user)

        cls.study = Study.objects.create(orthanc_id='orthanc-study-viewer-frames', uid=STUDY_UID)
        other_study = Study.objects.create(orthanc_id='orthanc-study-viewer-frames-other', uid=OTHER_STUDY_UID)
        cls.album.series.add(
            Series.objects.create(orthanc_id='orthanc-series-viewer-frames', uid=SERIES_UID, study=cls.study, modality='CT'),
            Series.objects.create(orthanc_id='orthanc-series-viewer-frames-other', uid=OTHER_SERIES_UID, study=other_study, modality='CT'),
        )
        cls.other_album.series.add(Series.objects.create(orthanc_id='orthanc-series-viewer-frames-out', uid=SERIES_OUT_UID, study=cls.study, modality='MR'))

    def ask(self, token: str | None = None, album: Album | None = None, study_uid: str = STUDY_UID, series_uid: str = SERIES_UID):
        url = reverse('external-viewer-frames-authorization', kwargs={'album_id': (album or self.album).album_id, 'study_uid': study_uid, 'series_uid': series_uid})
        headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'} if token is not False else {}
        if token is None:
            headers['HTTP_AUTHORIZATION'] = f'Bearer {mint_viewer_jwt(self.user, self.album, [SCOPE_READ])}'
        return self.client.get(url, **headers)

    def test_a_series_of_the_album_is_authorized_for_five_minutes(self, _):
        response = self.ask()

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['X-Accel-Expires'], str(FRAMES_AUTHORIZATION_TTL))

    def test_the_authorization_never_outlives_the_jwt(self, _):
        now = int(time.time())
        claims = {
            'iss': PUBLIC_URL,
            'aud': f'{PUBLIC_URL}/dicomweb',
            'sub': str(self.user.pk),
            'iat': now,
            'exp': now + 100,
            'jti': 'short',
            'context': {'collection_id': self.album.album_id},
            'scope': SCOPE_READ,
        }

        response = self.ask(jwt.encode(claims, EXTERNAL_VIEWER_ON['JWT_SECRET'], algorithm='HS256'))

        self.assertEqual(response.status_code, 204)
        self.assertLessEqual(int(response['X-Accel-Expires']), 100)

    def test_refusals_are_never_a_yes(self, _):
        cases = {
            'no token': ({'token': False}, 401),
            'invalid token': ({'token': 'not.a.jwt'}, 401),
            'token of another album': ({'token': mint_viewer_jwt(self.user, self.other_album, [SCOPE_READ]), 'series_uid': SERIES_OUT_UID}, 403),
            'series outside the album': ({'series_uid': SERIES_OUT_UID}, 404),
        }
        for name, (kwargs, status) in cases.items():
            with self.subTest(name):
                response = self.ask(**kwargs)

                self.assertEqual(response.status_code, status)
                self.assertNotIn('X-Accel-Expires', response)

    def test_a_jwt_of_one_study_is_authorized_on_that_study_only(self, _):
        token = mint_viewer_jwt(self.user, self.album, [SCOPE_READ], [self.study.uid])

        self.assertEqual(self.ask(token).status_code, 204)
        self.assertEqual(self.ask(token, study_uid=OTHER_STUDY_UID, series_uid=OTHER_SERIES_UID).status_code, 404)

    def test_a_user_removed_from_the_album_is_refused(self, _):
        token = mint_viewer_jwt(self.user, self.album, [SCOPE_READ])
        AlbumMembership.objects.filter(album=self.album, user=self.user).delete()

        self.assertEqual(self.ask(token).status_code, 403)

    def test_a_series_whose_uid_orthanc_holds_twice_is_left_to_django(self, is_only_series):
        is_only_series.return_value = False

        self.assertEqual(self.ask().status_code, 403)
