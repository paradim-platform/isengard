from django.http import HttpRequest

from apps.core import theme as color_theme
from apps.core.services import announcements


def site_announcements(request: HttpRequest) -> dict:
    """``announcements``: the banners of the page (partials/announcements.html). A callable, which the template calls only
    when it renders the banners: an HTMX fragment, which does not, reads nothing."""
    return {'announcements': lambda: announcements.shown_on(request)}


def theme(request: HttpRequest) -> dict:
    """``ui_theme``: the color theme of the page (``dark`` or ``light``, apps/core/theme.py), the ``data-theme`` of its
    ``<html>``; ``ui_theme_cookie`` and ``ui_theme_cookie_age``: where the header's switcher stores the choice."""
    return {'ui_theme': color_theme.theme_of(request), 'ui_theme_cookie': color_theme.COOKIE_NAME, 'ui_theme_cookie_age': color_theme.COOKIE_AGE}
