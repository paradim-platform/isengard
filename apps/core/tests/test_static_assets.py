"""No page loads a script or a stylesheet from a CDN: htmx and Tom Select are served from apps/core/static/vendor/ (apps.core.vendor),
Swagger UI from django-ninja's own static files. Each vendored file still matches the hash recorded in the manifest."""

import base64
import hashlib
from http import HTTPStatus
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.core.vendor import MANIFEST

User = get_user_model()

THIRD_PARTY_HOSTS = ('unpkg.com', 'cdn.jsdelivr.net', 'cdnjs.cloudflare.com')


class TestNoThirdPartyOrigins(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='alice', password='pw')

    def _assert_self_hosted(self, response):
        self.assertEqual(response.status_code, HTTPStatus.OK)
        for host in THIRD_PARTY_HOSTS:
            self.assertNotIn(host.encode(), response.content)

    def test_rendered_pages_load_no_third_party_script(self):
        self._assert_self_hosted(self.client.get(reverse('account_login')))
        self.client.force_login(self.user)
        self._assert_self_hosted(self.client.get(reverse('list_projects')))
        self._assert_self_hosted(self.client.get(reverse('create_project')))  # user picker (tom-select)
        self._assert_self_hosted(self.client.get('/api/v1/docs/'))
        self._assert_self_hosted(self.client.get(reverse('dicomweb-docs')))

    def test_the_pages_load_the_vendored_files(self):
        self.assertContains(self.client.get(reverse('account_login')), 'vendor/htmx-2.0.4.min.js')
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('list_projects')), 'vendor/htmx-2.0.4.min.js')
        self.assertContains(self.client.get(reverse('create_project')), 'vendor/tom-select-2.4.3.complete.min.js')
        self.assertContains(self.client.get(reverse('create_project')), 'vendor/tom-select-2.4.3.min.css')
        self.assertContains(self.client.get('/api/v1/docs/'), 'ninja/swagger-ui-bundle.js')
        self.assertContains(self.client.get(reverse('dicomweb-docs')), 'ninja/swagger-ui-bundle.js')


class TestVendoredFiles(SimpleTestCase):
    def test_vendored_files_match_the_manifest(self):
        for name, (_source, integrity) in MANIFEST.items():
            with self.subTest(name=name):
                path = finders.find(f'vendor/{name}')
                self.assertIsNotNone(path, name)
                digest = base64.b64encode(hashlib.sha384(Path(path).read_bytes()).digest()).decode()
                self.assertEqual(f'sha384-{digest}', integrity)

    def test_every_vendored_file_is_in_the_manifest(self):
        vendor_dir = Path(finders.find('vendor/htmx-2.0.4.min.js')).parent

        self.assertEqual({path.name for path in vendor_dir.iterdir()}, set(MANIFEST))

    def test_swagger_ui_is_shipped_by_django_ninja(self):
        for name in ('ninja/swagger-ui-bundle.js', 'ninja/swagger-ui-init.js', 'ninja/swagger-ui.css'):
            with self.subTest(name=name):
                self.assertIsNotNone(finders.find(name))
