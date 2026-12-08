"""Tests for SEC-16 (#113): local passwords follow the deployment's choice, sessions are short.

Coverage:
- Local accounts (default backends): the Django admin form accepts a staff user's password.
- SSO only (SocialOnlyBackend, what prod.py sets when SOCIALACCOUNT_ONLY is on): no local password authenticates,
  the admin and allauth forms included, but allauth's social login still opens a session that grants admin access.
- Session settings: 8-hour lifetime that requests don't push back, cookie ends with the browser.
"""

from http import HTTPStatus

from allauth.account.adapter import get_adapter
from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, SESSION_KEY, aauthenticate, authenticate
from django.contrib.auth.models import User
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

PASSWORD = 'correct horse battery staple'
SOCIAL_ONLY_BACKEND = 'apps.core.auth_backends.SocialOnlyBackend'


class TestLocalAccounts(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(username='root', password=PASSWORD)

    def test_admin_form_accepts_local_password(self):
        response = self.client.post(reverse('admin:login'), {'username': 'root', 'password': PASSWORD, 'next': reverse('admin:index')})

        self.assertRedirects(response, reverse('admin:index'))
        self.assertEqual(self.client.session[SESSION_KEY], str(self.superuser.pk))

    def test_session_cookie_ends_with_the_browser(self):
        response = self.client.post(reverse('admin:login'), {'username': 'root', 'password': PASSWORD})

        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertEqual(cookie['max-age'], '')
        self.assertEqual(cookie['expires'], '')


@override_settings(AUTHENTICATION_BACKENDS=[SOCIAL_ONLY_BACKEND])
class TestSocialOnly(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(username='root', password=PASSWORD)

    def test_local_password_does_not_authenticate(self):
        self.assertIsNone(authenticate(username='root', password=PASSWORD))

    def test_local_password_does_not_authenticate_async(self):
        """ModelBackend's aauthenticate checks the password itself, without authenticate(): it must refuse too."""
        self.assertIsNone(async_to_sync(aauthenticate)(username='root', password=PASSWORD))

    def test_admin_form_rejects_superuser_password(self):
        response = self.client.post(reverse('admin:login'), {'username': 'root', 'password': PASSWORD})

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_allauth_form_rejects_superuser_password(self):
        self.client.post(reverse('account_login'), {'login': 'root', 'password': PASSWORD})

        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_social_login_opens_a_session_that_grants_admin(self):
        # allauth's social login ends in DefaultAccountAdapter.login(), which picks a backend from AUTHENTICATION_BACKENDS.
        request = RequestFactory().get('/')
        SessionMiddleware(lambda request: None).process_request(request)
        get_adapter(request).login(request, self.superuser)
        request.session.save()
        self.assertEqual(request.session[BACKEND_SESSION_KEY], SOCIAL_ONLY_BACKEND)

        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        response = self.client.get(reverse('admin:index'))
        self.assertEqual(response.status_code, HTTPStatus.OK)


class TestSessionLifetime(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='user', password=PASSWORD)

    def test_settings(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 8 * 3600)
        self.assertFalse(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)

    def test_requests_do_not_write_the_session(self):
        # A request that carries the session cookie must not write the session row each time.
        self.client.force_login(self.user)

        with CaptureQueriesContext(connection) as captured:
            response = self.client.get('/api/dicomweb/studies', HTTP_AUTHORIZATION='Bearer not-a-token')

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        session_writes = [query['sql'] for query in captured.captured_queries if 'django_session' in query['sql'] and not query['sql'].startswith('SELECT')]
        self.assertEqual(session_writes, [])
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
