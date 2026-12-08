"""The DICOMweb API reference: the OpenAPI document must describe the routes of urls.py, and both pages are public."""

import re

from django.test import TestCase
from django.urls import resolve, reverse

from apps.dicomweb import urls as dicomweb_urls
from apps.dicomweb.api.openapi import openapi_schema

# Routes of urls.py that are not DICOMweb endpoints, so not in the document.
UNDOCUMENTED = {'dicomweb-frames-authorization', 'dicomweb-openapi', 'dicomweb-docs'}

UID = '1.2.3'


def _sample_url(path: str) -> str:
    """The OpenAPI path with sample values in its parameters, under the DICOMweb prefix."""
    return reverse('dicomweb-capabilities') + re.sub(r'\{(\w+)\}', lambda m: '1,2' if m.group(1) == 'frames' else UID, path).lstrip('/')


class OpenapiDocumentTests(TestCase):
    def test_is_served_without_a_session_or_a_token(self):
        response = self.client.get(reverse('dicomweb-openapi'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['openapi'], '3.1.0')

    def test_every_documented_path_is_a_route_with_that_name(self):
        for path in openapi_schema()['paths']:
            with self.subTest(path=path):
                self.assertNotIn(resolve(_sample_url(path)).url_name, UNDOCUMENTED)

    def test_every_dicomweb_route_is_documented(self):
        documented = {resolve(_sample_url(path)).url_name for path in openapi_schema()['paths']}
        routes = {pattern.name for pattern in dicomweb_urls.urlpatterns}

        self.assertEqual(routes - UNDOCUMENTED, documented)

    def test_every_endpoint_but_capabilities_needs_a_token(self):
        for path, item in openapi_schema()['paths'].items():
            for method, operation in item.items():
                if method != 'parameters':
                    with self.subTest(method=method, path=path):
                        self.assertEqual('security' in operation, path == '/')


class DocsPageTests(TestCase):
    def test_is_served_without_a_session_and_loads_the_openapi_document(self):
        response = self.client.get(reverse('dicomweb-docs'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('dicomweb-openapi'))
        self.assertContains(response, 'swagger-ui')
