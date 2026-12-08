"""OpenID Connect provider (/o/): an application signs its users in through Isengard (authorization code + PKCE)."""

import base64
import hashlib
import json
import secrets
from http import HTTPStatus
from urllib.parse import parse_qs, urlencode, urlparse

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from jwcrypto import jwk, jwt
from oauth2_provider.models import AccessToken

from apps.api.tests.oauth import CLIENT_SECRET, JOB_MANAGER_SCOPE, REDIRECT_URI, register_application

User = get_user_model()


class OidcTestCase(TestCase):
    """Helpers to go through the authorization code flow with the test client, as the application's backend does."""

    scope = JOB_MANAGER_SCOPE

    @classmethod
    def setUpTestData(cls):
        cls.application = register_application()
        cls.alice = User.objects.create_user(username='alice', password='x', email='alice@example.org', first_name='Alice', last_name='Liddell')
        SocialAccount.objects.create(user=cls.alice, provider='microsoft', uid='alice-oid')

    def authorize(self, scope: str | None = None, **params):
        self.code_verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.code_verifier.encode()).digest()).rstrip(b'=').decode()
        query = {
            'response_type': 'code',
            'client_id': self.application.client_id,
            'redirect_uri': REDIRECT_URI,
            'scope': scope or self.scope,
            'state': 'state-1',
            'nonce': 'nonce-1',
            'code_challenge': challenge,
            'code_challenge_method': 'S256',
        } | params
        return self.client.get(f'{reverse("oauth2_provider:authorize")}?{urlencode(query)}')

    def sign_in(self, user=None, scope: str | None = None) -> dict:
        """Authorize as ``user`` (alice by default) and exchange the code: the token endpoint's answer."""
        self.client.force_login(user or self.alice)
        response = self.authorize(scope)
        self.assertEqual(response.status_code, HTTPStatus.FOUND, response.content)
        callback = urlparse(response.url)
        self.assertEqual(f'{callback.scheme}://{callback.netloc}{callback.path}', REDIRECT_URI)
        params = parse_qs(callback.query)
        self.assertEqual(params['state'], ['state-1'])
        self.client.logout()
        token_response = self.client.post(
            reverse('oauth2_provider:token'),
            {
                'grant_type': 'authorization_code',
                'code': params['code'][0],
                'redirect_uri': REDIRECT_URI,
                'client_id': self.application.client_id,
                'client_secret': CLIENT_SECRET,
                'code_verifier': self.code_verifier,
            },
        )
        self.assertEqual(token_response.status_code, HTTPStatus.OK, token_response.content)
        return token_response.json()

    def id_token_claims(self, id_token: str) -> dict:
        keys = jwk.JWKSet.from_json(self.client.get(reverse('oauth2_provider:jwks-info')).content)
        return json.loads(jwt.JWT(jwt=id_token, key=keys).claims)


class TestSignInWithIsengard(OidcTestCase):
    def test_the_application_gets_an_access_token_and_an_id_token_with_the_azure_object_id(self):
        tokens = self.sign_in()

        claims = self.id_token_claims(tokens['id_token'])
        self.assertEqual(claims['sub'], str(self.alice.pk))
        self.assertEqual(claims['aud'], self.application.client_id)
        self.assertEqual(claims['nonce'], 'nonce-1')
        self.assertEqual(claims['azure_oid'], 'alice-oid')
        self.assertEqual((claims['email'], claims['name'], claims['given_name'], claims['family_name']), ('alice@example.org', 'Alice Liddell', 'Alice', 'Liddell'))
        self.assertEqual(set(tokens['scope'].split()), set(self.scope.split()))
        access_token = AccessToken.objects.get(user=self.alice)
        self.assertEqual(access_token.application, self.application)
        self.assertEqual(access_token.token, '', 'Only the checksum of an access token is stored')

    def test_the_access_token_calls_the_rest_api_as_the_user(self):
        tokens = self.sign_in()

        response = self.client.get('/api/v1/albums/', HTTP_AUTHORIZATION=f'Bearer {tokens["access_token"]}')

        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_userinfo_gives_the_same_claims(self):
        tokens = self.sign_in()

        response = self.client.get(reverse('oauth2_provider:user-info'), HTTP_AUTHORIZATION=f'Bearer {tokens["access_token"]}')

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()['azure_oid'], 'alice-oid')

    def test_a_user_who_never_signed_in_with_microsoft_has_no_azure_object_id(self):
        local = User.objects.create_user(username='local', password='x')

        claims = self.id_token_claims(self.sign_in(local)['id_token'])

        self.assertEqual(claims['sub'], str(local.pk))
        self.assertNotIn('azure_oid', claims)

    def test_without_the_profile_scope_neither_name_nor_azure_object_id(self):
        claims = self.id_token_claims(self.sign_in(scope='openid email')['id_token'])

        self.assertNotIn('azure_oid', claims)
        self.assertNotIn('name', claims)
        self.assertEqual(claims['email'], 'alice@example.org')

    def test_an_anonymous_user_goes_through_the_login_page_and_comes_back(self):
        response = self.authorize()

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        login = urlparse(response.url)
        self.assertEqual(login.path, reverse('account_login'))
        next_url = parse_qs(login.query)['next'][0]
        self.assertTrue(next_url.startswith(reverse('oauth2_provider:authorize')))
        self.assertEqual(parse_qs(urlparse(next_url).query)['client_id'], [self.application.client_id])

    def test_pkce_is_required(self):
        self.client.force_login(self.alice)

        response = self.authorize(code_challenge='', code_challenge_method='')

        self.assertNotIn('code=', response.get('Location', ''))

    def test_an_unregistered_redirect_uri_is_refused(self):
        self.client.force_login(self.alice)

        response = self.authorize(redirect_uri='https://attacker.example.org/callback/')

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)

    def test_the_discovery_document_is_public(self):
        response = self.client.get(reverse('oauth2_provider:oidc-connect-discovery-info'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        configuration = response.json()
        self.assertTrue(configuration['authorization_endpoint'].endswith('/o/authorize/'))
        self.assertTrue(configuration['jwks_uri'].endswith('/o/.well-known/jwks.json'))
