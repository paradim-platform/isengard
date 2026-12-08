"""The color theme of the pages: dark (the default) or light, chosen with the header's switcher (partials/theme_switcher.html).

The choice is the ``theme`` cookie, set by the switcher's script in the browser, for a year: it stays for the next visits,
signed in or not (the sign-in page has the switcher too), and is the same for every account of that browser. The server only
reads it, to render ``<html data-theme="…">`` (the ``ui_theme`` of ``apps.core.context_processors.theme``): the page is drawn
in its theme from the first paint, without a flash of the other one. The light colors are in theme/static_src/src/styles.css.
"""

from django.http import HttpRequest

COOKIE_NAME = 'theme'
COOKIE_AGE = 365 * 24 * 3600
DARK, LIGHT = 'dark', 'light'
THEMES = (DARK, LIGHT)
DEFAULT = DARK


def theme_of(request: HttpRequest) -> str:
    """The theme of ``request``: its cookie's, when it names one of ``THEMES``; ``DEFAULT`` otherwise."""
    value = request.COOKIES.get(COOKIE_NAME)
    return value if value in THEMES else DEFAULT
