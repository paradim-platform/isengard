"""Permissions-Policy and Cache-Control: no-store on the HTML pages (apps.core.page_headers), none on the answers of the APIs."""

from http import HTTPStatus

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.core.page_headers import PAGE_CACHE_CONTROL

User = get_user_model()


class TestPageHeaders(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='alice', password='pw')

    def test_a_page_is_not_stored_and_carries_the_permissions_policy(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('list_projects'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
        self.assertEqual(response.headers['Permissions-Policy'], settings.PERMISSIONS_POLICY)

    def test_redirects_and_error_pages_too(self):
        """What a scanner without an account gets: the redirect to the login page, and the 404 page."""
        for url, status in ((reverse('index'), HTTPStatus.FOUND), ('/no-such-page/', HTTPStatus.NOT_FOUND)):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers['Cache-Control'], PAGE_CACHE_CONTROL)
                self.assertEqual(response.headers['Permissions-Policy'], settings.PERMISSIONS_POLICY)

    def test_a_view_keeps_the_cache_control_it_sets(self):
        """The login page is marked never_cache by allauth: its header stays, whole."""
        response = self.client.get(reverse('account_login'))

        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn('must-revalidate', response.headers['Cache-Control'])
        self.assertEqual(response.headers['Permissions-Policy'], settings.PERMISSIONS_POLICY)

    def test_the_answers_of_the_apis_are_left_alone(self):
        for url in ('/api/v1/openapi.json', reverse('dicomweb-capabilities')):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, HTTPStatus.OK)
                self.assertNotIn('Permissions-Policy', response.headers)
                self.assertNotIn('Cache-Control', response.headers)

    def test_the_policy_turns_off_the_features_no_page_uses(self):
        features = dict(directive.strip().split('=') for directive in settings.PERMISSIONS_POLICY.split(','))

        for feature in ('camera', 'microphone', 'geolocation', 'payment', 'usb'):
            with self.subTest(feature=feature):
                self.assertEqual(features[feature], '()')
        # The Copy buttons of the tokens and of the API URLs write to the clipboard.
        self.assertNotIn('clipboard-write', features)

    @override_settings(PERMISSIONS_POLICY='camera=()')
    def test_the_policy_comes_from_the_settings(self):
        response = self.client.get(reverse('account_login'))

        self.assertEqual(response.headers['Permissions-Policy'], 'camera=()')
