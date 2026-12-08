"""Repeated slashes in a path redirect to the same path with single slashes (apps.core.slashes)."""

from django.test import TestCase


class MergeSlashesTests(TestCase):
    def test_trailing_double_slash_redirects_to_single_slash(self):
        response = self.client.get('/health//')
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers['Location'], '/health/')

    def test_missing_trailing_slash_is_still_appended(self):
        response = self.client.get('/health')
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers['Location'], '/health/')

    def test_slashes_inside_the_path_are_merged(self):
        response = self.client.get('/api/v1///docs//')
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers['Location'], '/api/v1/docs/')

    # The test client reads a leading // as a host: PATH_INFO passes the path as nginx would.
    def test_merged_path_without_trailing_slash_then_gets_one(self):
        response = self.client.get('/', PATH_INFO='//health')
        self.assertEqual(response.headers['Location'], '/health')
        response = self.client.get(response.headers['Location'])
        self.assertEqual(response.headers['Location'], '/health/')

    def test_leading_slashes_never_redirect_to_another_host(self):
        response = self.client.get('/', PATH_INFO='//evil.example/')
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers['Location'], '/evil.example/')

    def test_query_string_is_kept(self):
        response = self.client.get('/accounts//login/?next=/albums/')
        self.assertEqual(response.headers['Location'], '/accounts/login/?next=/albums/')

    def test_path_is_escaped_again(self):
        response = self.client.get('/albums//a%20b/')
        self.assertEqual(response.headers['Location'], '/albums/a%20b/')

    def test_other_methods_keep_their_body_with_a_308(self):
        response = self.client.post('/api/dicomweb//studies', data=b'x', content_type='application/dicom')
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers['Location'], '/api/dicomweb/studies')

    def test_single_slashes_are_left_alone(self):
        response = self.client.get('/accounts/login/')
        self.assertEqual(response.status_code, 200)
