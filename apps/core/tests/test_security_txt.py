"""/.well-known/security.txt (apps.core.security_txt, RFC 9116): the security contacts of the deployment, public; 404 without any."""

from datetime import UTC, datetime
from http import HTTPStatus
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

URL = '/.well-known/security.txt'


class TestSecurityTxt(TestCase):
    def test_the_route_is_where_the_rfc_puts_it(self):
        self.assertEqual(reverse('security-txt'), URL)

    @override_settings(SECURITY_CONTACTS=[])
    def test_without_a_contact_there_is_no_file(self):
        self.assertEqual(self.client.get(URL).status_code, HTTPStatus.NOT_FOUND)

    @override_settings(SECURITY_CONTACTS=['mailto:security@example.org', 'https://example.org/security'])
    def test_the_contacts_are_served_without_a_session(self):
        response = self.client.get(URL)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.headers['Content-Type'], 'text/plain; charset=utf-8')
        lines = response.content.decode().splitlines()
        self.assertEqual(lines[:2], ['Contact: mailto:security@example.org', 'Contact: https://example.org/security'])
        self.assertEqual(len(lines), 3)

    @override_settings(SECURITY_CONTACTS=['mailto:security@example.org'])
    def test_the_file_expires_a_month_after_it_is_written(self):
        """The RFC requires Expires: the file is written at each request, and a copy kept elsewhere is good for a month."""
        with patch('apps.core.security_txt.timezone.now', return_value=datetime(2026, 12, 10, 14, 30, 5, 123456, tzinfo=UTC)):
            response = self.client.get(URL)

        self.assertEqual(response.content.decode().splitlines()[-1], 'Expires: 2027-01-09T14:30:05Z')

    @override_settings(SECURITY_CONTACTS=['security@example.org', 'tel:+1-418-555-0100'])
    def test_an_address_without_a_scheme_is_a_mailto(self):
        lines = self.client.get(URL).content.decode().splitlines()

        self.assertEqual(lines[:2], ['Contact: mailto:security@example.org', 'Contact: tel:+1-418-555-0100'])

    @override_settings(SECURITY_CONTACTS=['mailto:security@example.org'])
    def test_it_is_only_read(self):
        self.assertEqual(self.client.head(URL).status_code, HTTPStatus.OK)
        self.assertEqual(self.client.post(URL).status_code, HTTPStatus.METHOD_NOT_ALLOWED)
