"""An HTMX request without a session is sent to the sign-in page as a whole page (apps/core/htmx_login.py)."""

from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

User = get_user_model()


class TestHtmxLoginRequired(TestCase):
    def setUp(self):
        self.url = reverse('search_studies')
        self.login = reverse('account_login')

    def htmx_get(self, url: str, current_url: str | None = None, **params):
        headers = {'HX-Request': 'true'}
        if current_url is not None:
            headers['HX-Current-URL'] = current_url
        return self.client.get(url, params, headers=headers)

    def test_an_htmx_request_gets_hx_redirect_back_to_the_current_page(self):
        response = self.htmx_get(self.url, 'http://testserver/search/?q=doe', q='doe john')

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b'')
        self.assertEqual(response['HX-Redirect'], f'{self.login}?next={quote("/search/?q=doe", safe="/")}')

    def test_the_current_page_of_another_site_is_ignored(self):
        response = self.htmx_get(self.url, 'https://evil.example/phish', q='doe')

        self.assertEqual(response['HX-Redirect'], f'{self.login}?next={quote("/search/?q=doe", safe="/")}')

    def test_without_the_current_page_the_requested_url_is_used(self):
        response = self.htmx_get(self.url)

        self.assertEqual(response['HX-Redirect'], f'{self.login}?next=/search/')

    def test_a_plain_request_is_still_redirected(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f'{self.login}?next=/search/')
        self.assertNotIn('HX-Redirect', response)

    def test_a_signed_in_htmx_request_is_served(self):
        self.client.force_login(User.objects.create_user(username='reader', password='x'))

        response = self.htmx_get(self.url, 'http://testserver/search/', q='doe')

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('HX-Redirect', response)

    def test_public_endpoints_stay_public_for_htmx(self):
        response = self.htmx_get(self.login)

        self.assertEqual(response.status_code, 200)
