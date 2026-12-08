"""Content-Security-Policy on every HTML page of the application.

The policy (settings.CSP_POLICY) only lets a page load scripts, styles, images and fonts from Isengard itself: the libraries are
vendored (apps/core/vendor.py), so a CDN or a DNS hijack can no longer put foreign code on a signed-in page, and an injected
``<script src>`` would be blocked. ``frame-ancestors 'none'`` doubles X-Frame-Options.

Report-only (settings.CSP_REPORT_ONLY) at first: the browser logs the violations in its console and blocks nothing. Once the main
workflows have run a week in staging and production without a violation, the policy is enforced by setting CSP_REPORT_ONLY to
False. No reporting endpoint: the console is the signal.

The APIs (settings.CSP_EXEMPT_PREFIXES) are left alone: their JSON and DICOM answers are not pages, and the Swagger pages under
/api/ run django-ninja's own inline bootstrap. A view that sets the header itself keeps its own value.
"""

from django.conf import settings
from django.http import HttpRequest, HttpResponseBase
from django.utils.deprecation import MiddlewareMixin

ENFORCING_HEADER = 'Content-Security-Policy'
REPORT_ONLY_HEADER = 'Content-Security-Policy-Report-Only'


class ContentSecurityPolicyMiddleware(MiddlewareMixin):
    """Content-Security-Policy on every HTML answer (report-only while settings.CSP_REPORT_ONLY), none on the APIs."""

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        if request.path.startswith(settings.CSP_EXEMPT_PREFIXES) or not response.get('Content-Type', '').startswith('text/html'):
            return response
        header = REPORT_ONLY_HEADER if settings.CSP_REPORT_ONLY else ENFORCING_HEADER
        response.headers.setdefault(header, settings.CSP_POLICY)
        return response
