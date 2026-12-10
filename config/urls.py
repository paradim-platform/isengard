from django.conf import settings
from django.conf.urls import i18n
from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.urls import URLResolver, include, path
from health_check.views import HealthCheckView
from oauth2_provider import urls as oauth2_urls

from apps.albums.views.series.list import series_thumbnail
from apps.api.ninja import api as rest_api_v1
from apps.core.login import LoginView
from apps.core.security_txt import security_txt
from apps.dicomweb import urls as dicomweb_urls
from apps.external_viewer import dicomweb_urls as external_viewer_dicomweb_urls
from apps.external_viewer.views import launch_discovery, viewer_config


def login_not_required_urls(patterns: list) -> list:
    """Exempts every view of ``patterns`` from LoginRequiredMiddleware."""
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            login_not_required_urls(pattern.url_patterns)
        else:
            login_not_required(pattern.callback)
    return patterns


rest_api_v1_urls, rest_api_v1_app_name, rest_api_v1_namespace = rest_api_v1.urls

# 404.html with one of several texts drawn at random. Only with DEBUG off: Django shows its technical 404 otherwise.
handler404 = 'apps.core.errors.page_not_found'

# OpenID Connect provider (django-oauth-toolkit), whose views are marked @login_not_required. The authorization page sends
# an anonymous user to the login page (and its SSO) itself, with a ``next`` back to it (or answers ``login_required`` to
# ``prompt=none``). The others are called by the applications and authenticate them on their own (client secret, access
# token). No management pages (applications are registered in the admin), no device flow, no dynamic registration.
OAUTH2_ROUTES = ('authorize', 'token', 'revoke-token', 'oidc-connect-discovery-info', 'jwks-info', 'user-info')
oauth2_urlpatterns = [pattern for pattern in oauth2_urls.base_urlpatterns + oauth2_urls.oidc_urlpatterns if pattern.name in OAUTH2_ROUTES]

# LoginRequiredMiddleware requires a session for every view; these are the only public endpoints. The allauth pages
# (/accounts/), the admin login and django_browser_reload mark their own views with @login_not_required.
urlpatterns = [
    # Before allauth's own: HEAD on the login page answers like GET, even with SOCIALACCOUNT_ONLY.
    path('accounts/login/', LoginView.as_view(), name='account_login'),
    path('accounts/', include('allauth.urls')),
    # Language picker of the header (set_language), also shown on the sign-in page.
    path('i18n/', include(login_not_required_urls(i18n.urlpatterns))),
    # OpenID Connect provider: "Sign in with Isengard" for the PARADIM applications.
    path('o/', include((oauth2_urlpatterns, oauth2_urls.app_name), namespace='oauth2_provider')),
    # REST API v1 — user-token authenticated, OpenAPI docs at /api/v1/docs/.
    path('api/v1/', (login_not_required_urls(rest_api_v1_urls), rest_api_v1_app_name, rest_api_v1_namespace)),
    # DICOMweb API — token-authenticated, album-scoped (Bearer token).
    path('api/dicomweb/', include(login_not_required_urls(dicomweb_urls.urlpatterns))),
    # The external viewer (apps/external_viewer): its configuration, fetched once with the launchToken, then the DICOMweb endpoints of one
    # album, read with the JWT of that configuration. Both are called from the external viewer's own origin (CORS).
    path('api/viewer-config', login_not_required(viewer_config), name='external-viewer-config'),
    # Where a viewer launched with ?iss=<this Isengard> finds the endpoint above (apps.external_viewer.launch).
    path('.well-known/dicomweb-launch', login_not_required(launch_discovery), name='external-viewer-discovery'),
    path('dicomweb/<str:album_id>/', include(login_not_required_urls(external_viewer_dicomweb_urls.urlpatterns))),
    # Where to report a vulnerability (RFC 9116): read by researchers and scanners, without an account. 404 without SECURITY_CONTACT.
    path('.well-known/security.txt', login_not_required(security_txt), name='security-txt'),
    # A series thumbnail, by the signed URL the series list of a study issued to the session of this browser (apps/albums/services/
    # thumbnails.py): the signature, checked from the session cookie without any query, stands for the access checked then.
    path('thumbnails/<str:series_id>/<int:version>.jpg', login_not_required(series_thumbnail), name='series_thumbnail'),
    # REST statistics API — instance-wide snapshot, login required.
    # Health checks — probed by the orchestrator, without a session.
    path('health/live/', login_not_required(HealthCheckView.as_view(checks=['apps.core.health_checks.Uptime'])), name='health-live'),
    path(
        'health/',
        login_not_required(
            HealthCheckView.as_view(
                checks=[
                    'apps.core.health_checks.Uptime',
                    'health_check.checks.Database',
                    'apps.core.health_checks.Orthanc',
                ]
            )
        ),
        name='health',
    ),
    path('', include('apps.external_viewer.urls')),
    path('', include('apps.albums.urls')),
    path('admin/', admin.site.urls),
]

if settings.DEBUG:
    # Include django_browser_reload URLs only in DEBUG mode
    urlpatterns += [
        path('__reload__/', include('django_browser_reload.urls')),
    ]
