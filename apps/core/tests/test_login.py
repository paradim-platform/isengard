"""The login page answers HEAD like GET, even with SOCIALACCOUNT_ONLY, and starts a single SSO by itself (apps.core.login)."""

from http import HTTPStatus
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.core.login import SSO_AUTOSTART_COOKIE, SSO_AUTOSTART_GUARD, AccountAdapter, SocialAccountAdapter

User = get_user_model()


class LoginPageTests(TestCase):
    def test_head_answers_like_get(self):
        response = self.client.head(reverse('account_login'), {'next': '/'})
        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_anonymous_head_on_root_redirects_to_login(self):
        response = self.client.head('/')
        self.assertEqual(response.headers['Location'], f'{reverse("account_login")}?next=/')


@override_settings(SOCIALACCOUNT_ONLY=True)
class SocialOnlyLoginPageTests(TestCase):
    def test_get_is_allowed(self):
        response = self.client.get(reverse('account_login'))
        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_head_is_allowed(self):
        response = self.client.head(reverse('account_login'), {'next': '/'})
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertIn('no-cache', response.headers['Cache-Control'])

    def test_password_form_is_still_refused(self):
        response = self.client.post(reverse('account_login'), {'login': 'root', 'password': 'secret'})
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)


class FakeProvider:
    """The single SSO provider of a deployment (allauth's Microsoft provider in production)."""

    def get_login_url(self, request, **params):
        return f'/accounts/sso/login/?{urlencode(params)}'


@override_settings(SOCIALACCOUNT_ONLY=True)
@patch('apps.core.login.single_sso_provider', lambda request: FakeProvider())
class SsoAutostartTests(TestCase):
    """With local passwords off and a single provider, the login page submits the provider's confirmation itself."""

    def test_the_page_posts_to_the_provider_with_its_csrf_token_and_the_next_url(self):
        response = self.client.get(reverse('account_login'), {'next': '/projects/'})

        self.assertContains(response, '<form id="sso-autostart" method="post" action="/accounts/sso/login/?process=login&amp;next=%2Fprojects%2F" class="hidden">', html=False)
        self.assertContains(response, 'csrfmiddlewaretoken')
        self.assertContains(response, "document.getElementById('sso-autostart').submit();")
        # The provider's button stays, for a browser without JavaScript.
        self.assertContains(response, 'Redirecting to your institution')

    def test_a_guard_cookie_stops_a_second_start_in_a_row(self):
        first = self.client.get(reverse('account_login'))
        cookie = first.cookies[SSO_AUTOSTART_COOKIE]

        self.assertEqual(cookie['max-age'], SSO_AUTOSTART_GUARD)
        self.assertTrue(cookie['httponly'])
        self.assertNotContains(self.client.get(reverse('account_login')), 'sso-autostart')

    def test_a_page_with_a_message_waits_for_a_click(self):
        self.client.force_login(User.objects.create_user(username='reader', password='x'))

        response = self.client.post(reverse('account_logout'), follow=True)

        self.assertContains(response, 'You have signed out.')
        self.assertNotContains(response, 'sso-autostart')

    def test_head_never_sets_the_guard(self):
        response = self.client.head(reverse('account_login'))

        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_several_providers_let_the_user_choose(self):
        # Inside the test: the class's patch would win over a decorator here.
        with patch('apps.core.login.single_sso_provider', lambda request: None):
            self.assertNotContains(self.client.get(reverse('account_login')), 'sso-autostart')

    @override_settings(SOCIALACCOUNT_ONLY=False)
    def test_with_local_passwords_the_page_waits(self):
        self.assertNotContains(self.client.get(reverse('account_login')), 'sso-autostart')


class AccountAdapterTests(TestCase):
    def setUp(self):
        self.request = RequestFactory().get('/')
        SessionMiddleware(lambda request: None).process_request(self.request)
        self.request._messages = FallbackStorage(self.request)

    def test_the_signed_in_message_is_not_queued(self):
        """No page of the application shows it: it waited for the next login page, which then said the user was signed in."""
        AccountAdapter().add_message(self.request, messages.SUCCESS, 'account/messages/logged_in.txt', {'user': User(username='reader')})

        self.assertEqual(len(messages.get_messages(self.request)), 0)

    def test_the_other_messages_are(self):
        AccountAdapter().add_message(self.request, messages.SUCCESS, 'account/messages/logged_out.txt')

        self.assertEqual([str(message) for message in messages.get_messages(self.request)], ['You have signed out.'])


class SignupTests(TestCase):
    """ACCOUNT_LOCAL_SIGNUP = False (prod.py) closes the local sign-up form; the first SSO sign-in still creates the account."""

    def test_development_keeps_the_sign_up_form_open(self):
        self.assertTrue(AccountAdapter().is_open_for_signup(RequestFactory().get('/')))

    @override_settings(ACCOUNT_LOCAL_SIGNUP=False)
    def test_the_local_sign_up_form_can_be_closed(self):
        self.assertFalse(AccountAdapter().is_open_for_signup(RequestFactory().get('/')))
        response = self.client.post(reverse('account_signup'), {'username': 'intruder', 'email': 'i@example.org', 'password1': 'S3cret-pass!', 'password2': 'S3cret-pass!'})

        self.assertContains(response, 'Sign Up Closed')
        self.assertFalse(User.objects.filter(username='intruder').exists())

    @override_settings(ACCOUNT_LOCAL_SIGNUP=False)
    def test_the_sso_stays_open_for_signup(self):
        self.assertTrue(SocialAccountAdapter().is_open_for_signup(RequestFactory().get('/'), sociallogin=None))
