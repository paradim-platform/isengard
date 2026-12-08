import time

import jwt
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from apps.albums.models import Album, Project
from apps.core.models import Study
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON, PUBLIC_URL
from apps.external_viewer.tokens import SCOPE_READ, SCOPE_WRITE, decode_viewer_jwt, mint_viewer_jwt, scopes_of, study_uids_of

SECRET = EXTERNAL_VIEWER_ON['JWT_SECRET']


@override_settings(EXTERNAL_VIEWER=EXTERNAL_VIEWER_ON)
class ViewerJwtTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='viewer', password='x')
        cls.album = Album.objects.create(name='JWT album', project=Project.objects.create(name='JWT project'))

    def _claims(self, **changes) -> dict:
        now = int(time.time())
        claims = {
            'iss': PUBLIC_URL,
            'aud': f'{PUBLIC_URL}/dicomweb',
            'sub': str(self.user.pk),
            'iat': now,
            'exp': now + 3600,
            'jti': 'abc',
            'context': {'collection_id': self.album.album_id},
            'scope': 'dicomweb.read',
        }
        claims.update(changes)
        return {key: value for key, value in claims.items() if value is not None}

    def test_payload_holds_the_claims_of_the_specification(self):
        claims = jwt.decode(mint_viewer_jwt(self.user, self.album, [SCOPE_READ]), SECRET, algorithms=['HS256'], audience=f'{PUBLIC_URL}/dicomweb')

        self.assertEqual(claims['iss'], 'https://isengard.example.org')
        self.assertEqual(claims['aud'], 'https://isengard.example.org/dicomweb')
        self.assertEqual(claims['exp'] - claims['iat'], 3600)
        self.assertAlmostEqual(claims['exp'], time.time() + 3600, delta=5)
        self.assertEqual(claims['context'], {'collection_id': self.album.album_id})
        self.assertEqual(claims['sub'], str(self.user.pk))
        self.assertEqual(claims['scope'], 'dicomweb.read')

    def test_scopes_are_space_separated(self):
        claims = decode_viewer_jwt(mint_viewer_jwt(self.user, self.album, [SCOPE_READ, SCOPE_WRITE]))

        self.assertEqual(claims['scope'], 'dicomweb.read dicomweb.write')
        self.assertEqual(scopes_of(claims), {'dicomweb.read', 'dicomweb.write'})

    def test_scope_that_is_not_a_string_is_refused(self):
        raw = jwt.encode(self._claims(scope=['dicomweb.read']), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.InvalidTokenError):
            decode_viewer_jwt(raw)

    def test_each_token_has_its_own_jti(self):
        first, second = (decode_viewer_jwt(mint_viewer_jwt(self.user, self.album, [SCOPE_READ])) for _ in range(2))

        self.assertNotEqual(first['jti'], second['jti'])

    def test_minted_token_round_trips(self):
        claims = decode_viewer_jwt(mint_viewer_jwt(self.user, self.album, [SCOPE_READ]))

        self.assertEqual(claims['context']['collection_id'], self.album.album_id)

    def test_expired_token_is_refused(self):
        raw = jwt.encode(self._claims(iat=int(time.time()) - 7200, exp=int(time.time()) - 3600), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.ExpiredSignatureError):
            decode_viewer_jwt(raw)

    def test_token_for_another_audience_is_refused(self):
        raw = jwt.encode(self._claims(aud='https://other.example.org/api'), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.InvalidAudienceError):
            decode_viewer_jwt(raw)

    def test_token_of_another_issuer_is_refused(self):
        raw = jwt.encode(self._claims(iss='https://evil.example.org'), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.InvalidIssuerError):
            decode_viewer_jwt(raw)

    def test_token_signed_with_another_key_is_refused(self):
        raw = jwt.encode(self._claims(), 'another-secret-of-at-least-32-characters', algorithm='HS256')

        with self.assertRaises(jwt.InvalidSignatureError):
            decode_viewer_jwt(raw)

    def test_unsigned_token_is_refused(self):
        raw = jwt.encode(self._claims(), None, algorithm='none')

        with self.assertRaises(jwt.InvalidTokenError):
            decode_viewer_jwt(raw)

    def test_token_without_a_required_claim_is_refused(self):
        for claim in ('sub', 'jti', 'context', 'exp', 'scope'):
            with self.subTest(claim=claim), self.assertRaises(jwt.MissingRequiredClaimError):
                decode_viewer_jwt(jwt.encode(self._claims(**{claim: None}), SECRET, algorithm='HS256'))

    def test_context_without_a_collection_is_refused(self):
        raw = jwt.encode(self._claims(context={'study': '1.2.3'}), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.InvalidTokenError):
            decode_viewer_jwt(raw)

    def test_token_of_one_study_names_it_in_its_context(self):
        study = Study(orthanc_id='orthanc-study', uid='1.2.840.333333.1')

        claims = decode_viewer_jwt(mint_viewer_jwt(self.user, self.album, [SCOPE_READ], [study.uid]))

        self.assertEqual(claims['context'], {'collection_id': self.album.album_id, 'study_uid': '1.2.840.333333.1'})

    def test_token_of_several_studies_lists_them_in_their_order(self):
        claims = decode_viewer_jwt(mint_viewer_jwt(self.user, self.album, [SCOPE_READ], ['1.2.3', '1.2.1']))

        self.assertEqual(claims['context'], {'collection_id': self.album.album_id, 'study_uids': ['1.2.3', '1.2.1']})
        self.assertEqual(study_uids_of(claims), ('1.2.3', '1.2.1'))

    def test_token_names_the_user_as_openid_connect_does(self):
        user = User.objects.create_user(username='alovelace', first_name='Ada', last_name='Lovelace', email='ada@example.org')

        claims = decode_viewer_jwt(mint_viewer_jwt(user, self.album, [SCOPE_READ]))

        self.assertEqual(claims['name'], 'Ada Lovelace')
        self.assertEqual(claims['given_name'], 'Ada')
        self.assertEqual(claims['family_name'], 'Lovelace')
        self.assertEqual(claims['email'], 'ada@example.org')

    def test_user_without_names_nor_email_is_named_by_their_username(self):
        claims = decode_viewer_jwt(mint_viewer_jwt(self.user, self.album, [SCOPE_READ]))

        self.assertEqual(claims['name'], 'viewer')
        for claim in ('given_name', 'family_name', 'email'):
            with self.subTest(claim=claim):
                self.assertNotIn(claim, claims)

    def test_token_without_identity_claims_is_accepted(self):
        # As the tokens minted before them: they are for the viewer to show, never checked.
        raw = jwt.encode(self._claims(), SECRET, algorithm='HS256')

        self.assertNotIn('name', decode_viewer_jwt(raw))

    def test_study_that_is_not_a_string_is_refused(self):
        raw = jwt.encode(self._claims(context={'collection_id': self.album.album_id, 'study_uid': ['1.2.3']}), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.InvalidTokenError):
            decode_viewer_jwt(raw)

    def test_empty_study_is_refused_rather_than_opening_the_whole_album(self):
        for context in ({'study_uid': ''}, {'study_uids': []}, {'study_uids': ['1.2.3', '']}):
            with self.subTest(context=context):
                raw = jwt.encode(self._claims(context={'collection_id': self.album.album_id, **context}), SECRET, algorithm='HS256')
                with self.assertRaises(jwt.InvalidTokenError):
                    decode_viewer_jwt(raw)

    def test_study_uids_that_are_not_a_list_of_strings_are_refused(self):
        for study_uids in ('1.2.3', [1, 2], {'uid': '1.2.3'}):
            with self.subTest(study_uids=study_uids):
                raw = jwt.encode(self._claims(context={'collection_id': self.album.album_id, 'study_uids': study_uids}), SECRET, algorithm='HS256')
                with self.assertRaises(jwt.InvalidTokenError):
                    decode_viewer_jwt(raw)

    def test_study_uid_and_study_uids_together_are_refused(self):
        raw = jwt.encode(self._claims(context={'collection_id': self.album.album_id, 'study_uid': '1.2.3', 'study_uids': ['1.2.4']}), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.InvalidTokenError):
            decode_viewer_jwt(raw)

    @override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, 'JWT_SECRET': ''})
    def test_default_key_is_derived_from_the_secret_key_not_equal_to_it(self):
        from django.conf import settings

        raw = mint_viewer_jwt(self.user, self.album, [SCOPE_READ])

        self.assertEqual(decode_viewer_jwt(raw)['sub'], str(self.user.pk))
        with self.assertRaises(jwt.InvalidSignatureError):
            jwt.decode(raw, settings.SECRET_KEY, algorithms=['HS256'], audience=f'{PUBLIC_URL}/dicomweb')

    def test_clock_difference_between_pods_is_tolerated(self):
        # Minted by a pod whose clock is 5 s ahead.
        raw = jwt.encode(self._claims(iat=int(time.time()) + 5), SECRET, algorithm='HS256')

        self.assertEqual(decode_viewer_jwt(raw)['sub'], str(self.user.pk))

    def test_token_issued_in_the_future_is_refused(self):
        raw = jwt.encode(self._claims(iat=int(time.time()) + 600), SECRET, algorithm='HS256')

        with self.assertRaises(jwt.ImmatureSignatureError):
            decode_viewer_jwt(raw)
