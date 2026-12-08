"""nginx asks Django whether a token may read the frames of a series, then fetches them straight from Orthanc (apps/dicomweb/nginx.py).

A yes (204) is kept by nginx for that token and series as long as X-Accel-Expires says; any other answer sends the frame
request to Django, which answers it the usual way.
"""

import hashlib
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, Project, Token
from apps.core.models import Series, Study
from apps.core.services import orthanc
from apps.dicomweb.api.wado import FRAMES_AUTHORIZATION_TTL

ALBUM_TOKEN = 'frames-album-token'
STUDY_TOKEN = 'frames-study-token'
WRITE_TOKEN = 'frames-write-token'
REVOKED_TOKEN = 'frames-revoked-token'

STUDY_UID = '1.2.840.555555.1'
SERIES_UID = '1.2.840.555555.1.1'
SERIES_OUT_UID = '1.2.840.555555.1.2'
OTHER_STUDY_UID = '1.2.840.555555.2'
OTHER_SERIES_UID = '1.2.840.555555.2.1'


def _token(raw: str, **fields) -> dict:
    return {'hash_token': hashlib.sha256(raw.encode()).hexdigest(), 'description': raw, **fields}


@patch('apps.core.services.orthanc.is_only_series_with_uid', new_callable=AsyncMock, return_value=True)
class FramesAuthorizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='frames-user', password='x')
        cls.album = Album.objects.create(name='Frames album', project=Project.objects.create(name='Frames'))
        cls.album.stewards.add(user)  # a token only works while its creator keeps access to its album

        study = Study.objects.create(orthanc_id='orthanc-study-frames', uid=STUDY_UID)
        other_study = Study.objects.create(orthanc_id='orthanc-study-frames-other', uid=OTHER_STUDY_UID)
        cls.album.series.add(
            Series.objects.create(orthanc_id='orthanc-series-frames', uid=SERIES_UID, study=study, modality='CT'),
            Series.objects.create(orthanc_id='orthanc-series-frames-other', uid=OTHER_SERIES_UID, study=other_study, modality='CT'),
        )
        # Same study, deliberately left out of the album.
        Series.objects.create(orthanc_id='orthanc-series-frames-out', uid=SERIES_OUT_UID, study=study, modality='MR')

        common = {'album': cls.album, 'created_by': user}
        cls.album_token = Token.objects.create(**_token(ALBUM_TOKEN, can_read=True), **common)
        Token.objects.create(**_token(STUDY_TOKEN, can_read=True, study=study), **common)
        Token.objects.create(**_token(WRITE_TOKEN, can_read=False, can_write=True), **common)
        Token.objects.create(**_token(REVOKED_TOKEN, can_read=True, status=Token.Status.REVOKED), **common)

    def _ask(self, study_uid=STUDY_UID, series_uid=SERIES_UID, token=ALBUM_TOKEN):
        url = reverse('dicomweb-frames-authorization', kwargs={'study_uid': study_uid, 'series_uid': series_uid})
        headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'} if token else {}
        return self.client.get(url, **headers)

    def test_a_series_of_the_album_is_authorized_for_five_minutes(self, mock_unique):
        response = self._ask()

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['X-Accel-Expires'], str(FRAMES_AUTHORIZATION_TTL))
        self.assertEqual(FRAMES_AUTHORIZATION_TTL, 300)
        mock_unique.assert_awaited_once_with('orthanc-series-frames', SERIES_UID)

    def test_the_authorization_never_outlives_the_token(self, mock_unique):
        Token.objects.filter(pk=self.album_token.pk).update(expiration_date=timezone.now() + timedelta(seconds=90))

        response = self._ask()

        self.assertEqual(response.status_code, 204)
        self.assertIn(int(response['X-Accel-Expires']), range(85, 91))

    def test_an_expired_token_is_refused(self, mock_unique):
        Token.objects.filter(pk=self.album_token.pk).update(expiration_date=timezone.now() - timedelta(seconds=1))

        response = self._ask()

        self.assertEqual(response.status_code, 401)
        self.assertNotIn('X-Accel-Expires', response)

    def test_refusals_are_never_kept_by_nginx(self, mock_unique):
        """Only a yes carries X-Accel-Expires: anything else goes to Django, frame by frame."""
        refusals = {
            'no token': ({'token': None}, 401),
            'unknown token': ({'token': 'nope'}, 401),
            'revoked token': ({'token': REVOKED_TOKEN}, 401),
            'token without read permission': ({'token': WRITE_TOKEN}, 403),
            'series left out of the album': ({'series_uid': SERIES_OUT_UID}, 404),
            'series of another study than the URL one': ({'study_uid': OTHER_STUDY_UID}, 404),
            'unknown series': ({'series_uid': '1.2.3'}, 404),
            'series outside of a study-scoped token': ({'token': STUDY_TOKEN, 'study_uid': OTHER_STUDY_UID, 'series_uid': OTHER_SERIES_UID}, 404),
        }
        for name, (request, status) in refusals.items():
            with self.subTest(name):
                response = self._ask(**request)

                self.assertEqual(response.status_code, status)
                self.assertNotIn('X-Accel-Expires', response)
        mock_unique.assert_not_awaited()

    def test_a_study_scoped_token_is_authorized_on_its_study(self, mock_unique):
        self.assertEqual(self._ask(token=STUDY_TOKEN).status_code, 204)

    def test_a_series_whose_uid_orthanc_holds_twice_is_left_to_django(self, mock_unique):
        """The plugin could reach an instance of the other series: Django serves those frames, by Orthanc ID."""
        mock_unique.return_value = False

        response = self._ask()

        self.assertEqual(response.status_code, 403)
        self.assertNotIn('X-Accel-Expires', response)

    def test_an_orthanc_outage_is_not_a_yes(self, mock_unique):
        mock_unique.side_effect = orthanc.OrthancUnavailable('down')

        response = self._ask()

        self.assertEqual(response.status_code, 503)
        self.assertNotIn('X-Accel-Expires', response)
