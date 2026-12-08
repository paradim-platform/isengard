from django.test import SimpleTestCase, override_settings

from apps.external_viewer.checks import check_external_viewer_settings
from apps.external_viewer.tests.settings_data import EXTERNAL_VIEWER_ON


def check_ids(**changes) -> list[str]:
    with override_settings(EXTERNAL_VIEWER={**EXTERNAL_VIEWER_ON, **changes}):
        return [message.id for message in check_external_viewer_settings(None)]


class ExternalViewerChecksTests(SimpleTestCase):
    def test_complete_configuration_raises_nothing(self):
        self.assertEqual(check_ids(), [])

    def test_viewer_url_without_public_url_is_a_warning(self):
        self.assertEqual(check_ids(PUBLIC_URL=''), ['external_viewer.W001'])

    def test_public_url_alone_raises_nothing(self):
        # The deployment always sets ISENGARD_PUBLIC_URL: the viewer is simply off.
        self.assertEqual(check_ids(URL=''), [])

    def test_short_jwt_secret_is_an_error(self):
        self.assertEqual(check_ids(JWT_SECRET='too-short'), ['external_viewer.E001'])

    def test_max_studies_below_one_or_not_a_whole_number_is_an_error(self):
        for value in (0, -1, 2.5, '4', True, None):
            with self.subTest(value=value):
                self.assertEqual(check_ids(MAX_STUDIES=value), ['external_viewer.E002'])

    def test_empty_jwt_secret_falls_back_to_the_derived_key(self):
        self.assertEqual(check_ids(JWT_SECRET=''), [])
