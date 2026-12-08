"""Rules every template of the project keeps."""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class TestTemplateComments(SimpleTestCase):
    def test_no_comment_spans_lines(self):
        """``{# … #}`` holds on one line: Django prints a comment spread over several lines on the page. Use ``{% comment %}``."""
        base = Path(settings.BASE_DIR)
        templates = [path for root in ('apps', 'theme/templates') for path in (base / root).rglob('*.html')]
        offenders = [
            f'{path.relative_to(base)}:{number}' for path in templates for number, line in enumerate(path.read_text().splitlines(), start=1) if re.search(r'\{#(?!.*#\})', line)
        ]

        self.assertGreater(len(templates), 50)
        self.assertEqual(offenders, [])
