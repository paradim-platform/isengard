"""Content-Security-Policy on the HTML pages (apps.core.csp): enforced, report-only with CSP_REPORT_ONLY, none on the APIs."""

from http import HTTPStatus

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.core.csp import ENFORCING_HEADER, REPORT_ONLY_HEADER

User = get_user_model()


class TestContentSecurityPolicy(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='alice', password='pw')

    def setUp(self):
        self.client.force_login(self.user)

    def test_the_policy_is_enforced(self):
        self.assertFalse(settings.CSP_REPORT_ONLY)
        with self.settings(CSP_POLICY="default-src 'self'"):
            response = self.client.get(reverse('list_projects'))

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.headers[ENFORCING_HEADER], "default-src 'self'")
        self.assertNotIn(REPORT_ONLY_HEADER, response.headers)

    @override_settings(CSP_REPORT_ONLY=True, CSP_POLICY="default-src 'self'")
    def test_report_only_is_the_way_back(self):
        """The browser then logs the violations and blocks nothing."""
        response = self.client.get(reverse('list_projects'))

        self.assertEqual(response.headers[REPORT_ONLY_HEADER], "default-src 'self'")
        self.assertNotIn(ENFORCING_HEADER, response.headers)

    def test_the_login_page_carries_the_policy(self):
        self.client.logout()

        response = self.client.get(reverse('account_login'))

        self.assertIn('default-src', response.headers[ENFORCING_HEADER])

    def test_the_policy_forbids_third_party_scripts_and_framing(self):
        response = self.client.get(reverse('list_projects'))

        policy = response.headers[ENFORCING_HEADER]
        self.assertIn("default-src 'self'", policy)
        self.assertIn("script-src 'self'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertIn("object-src 'none'", policy)

    def test_the_apis_carry_no_policy(self):
        # The REST API itself answers 401 without a token: its public OpenAPI document stands for the /api/ prefix.
        for url in ('/api/v1/openapi.json', reverse('dicomweb-capabilities'), reverse('dicomweb-docs')):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, HTTPStatus.OK)
                self.assertNotIn(REPORT_ONLY_HEADER, response.headers)
                self.assertNotIn(ENFORCING_HEADER, response.headers)

    def test_non_html_answers_carry_no_policy(self):
        response = self.client.get(reverse('health-live'), {'format': 'json'})

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.headers['Content-Type'], 'application/json')
        self.assertNotIn(REPORT_ONLY_HEADER, response.headers)
